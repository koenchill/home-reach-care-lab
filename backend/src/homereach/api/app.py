"""Application factory. Synthetic data only: see docs/safety-and-scope.md."""

from __future__ import annotations

import hmac
import logging
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException as StarletteHTTPException

from homereach import __version__
from homereach.domain.errors import HTTP_STATUS, DomainError, ProblemCode
from homereach.observability.logs import configure_logging
from homereach.observability.measure import Measurements
from homereach.observability.metrics import CONTENT_TYPE, AppMetrics
from homereach.observability.redaction import redact
from homereach.persistence import epoch
from homereach.persistence.audit_sink import SqlAuditSink
from homereach.persistence.db import create_all, make_engine, session_factory
from homereach.persistence.ratelimit import database_limiter
from homereach.persistence.schema_version import schema_status
from homereach.scoring.artifact import load_model

from . import readiness
from .access_routes import router as access_router
from .admission import AdmissionMiddleware
from .auth import HmacIdentity, IdentityProvider
from .guards import GuardMiddleware, RateLimiter, envelope
from .oidc import OidcIdentity, identity_from_settings
from .oidc_routes import router as oidc_router
from .routes import router
from .safety_routes import router as safety_router
from .scoring_routes import internal_router
from .scoring_routes import router as scoring_router
from .settings import Settings
from .telemetry import TelemetryMiddleware

log = logging.getLogger("homereach")


def _rid(request: Request) -> str:
    return getattr(request.state, "request_id", "req-unknown")


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    identity: IdentityProvider | None = None,
    clock: Callable[[], datetime] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    init_schema: bool = True,
    check_schema: bool | None = None,
) -> FastAPI:
    """`check_schema` defaults to True in production: the API refuses to start unless the database is at the Alembic head."""
    settings = settings or Settings()
    settings.validate_for_production()
    app = FastAPI(
        title="Apt Referral Platform API",
        version=__version__,
        description="SYNTHETIC DATA ONLY. Versioned domain API for referral readiness, feasible scheduling and visit reconciliation. "
                    "Scores are never returned by list endpoints or used for queue order.",
        docs_url="/api/docs" if settings.env != "production" else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.env != "production" else None,
    )
    engine = engine or make_engine(settings.database_url, pool_size=settings.db_pool_size, max_overflow=settings.db_max_overflow,
                                   pool_timeout=settings.db_pool_timeout_seconds)
    if init_schema and engine.dialect.name == "sqlite":
        create_all(engine)
    if check_schema is None:
        check_schema = settings.env == "production"
    if check_schema:
        status = schema_status(engine)
        if not status.ok:
            raise RuntimeError(f"database schema is not at the expected version: {status.describe()}; run `alembic upgrade head` first")
    st = app.state
    st.settings = settings
    st.engine = engine
    st.session_factory = session_factory(engine)
    st.keys = settings.key_store()  # validate_for_production already proved they load; rotation is picked up while running
    st.audit_sink = SqlAuditSink(st.keys["audit"])
    st.identity = identity or (identity_from_settings(settings) if settings.identity == "oidc" else HmacIdentity(settings.auth_key))
    st.clock = clock or (lambda: datetime.now(UTC))
    st.limiter = database_limiter(engine, st.clock) if settings.effective_rate_limit_store == "database" else RateLimiter(monotonic)
    st.epoch_seen = 0
    try:  # at startup, compare the database's recovery epoch with the floor from deployment records; say so loudly if it is lower
        with st.session_factory() as s:
            if epoch.check(st, epoch.stored_epoch(s)).behind:
                log.error("startup: the database recovery epoch is below the configured floor or the recorded high-water mark; "
                          "if it was restored, advance the epoch before starting workers (docs/runbooks/backup-restore.md)")
    except Exception as exc:  # an unreachable database is reported by /readyz; startup is not the place to fail on it here
        log.warning("startup: recovery epoch not read (%s)", type(exc).__name__)
    st.model = None
    if settings.enable_pilot_prediction:
        # Fail closed: a model that fails verification or environment policy stops startup; nothing else is served in its place.
        st.model = load_model(settings.registry_dir, st.clock(), settings.env, st.keys["artifact"])

    st.metrics = AppMetrics()
    if isinstance(st.identity, OidcIdentity):
        st.identity.on_rejection = lambda reason: st.metrics.identity_rejections.inc(reason=reason)

    def _chain_lock_wait(seconds: float, timed_out: bool) -> None:
        st.metrics.chain_lock_wait.observe(seconds)
        if timed_out:
            st.metrics.chain_lock_timeouts.inc()

    st.audit_sink.watch_lock_waits(_chain_lock_wait)  # this process only; a job uses its own sink and is not counted here
    st.measurements = Measurements(st)
    configure_logging(settings.effective_log_format)
    # Innermost, so a refusal still gets the guards' headers and request id. Waiting requests hold nothing: no connection, no thread.
    app.add_middleware(AdmissionMiddleware, limit=settings.effective_max_inflight, wait_seconds=float(settings.admission_wait_seconds))
    app.add_middleware(GuardMiddleware, settings=settings)
    app.add_middleware(TelemetryMiddleware, metrics=st.metrics)  # added last, so outermost: it sees what the guards reject
    app.include_router(router)
    app.include_router(oidc_router)
    app.include_router(access_router)
    app.include_router(safety_router)
    app.include_router(scoring_router)
    app.include_router(internal_router)

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        # Liveness only: never touches a dependency, so a database outage does not get a healthy process restarted.
        return {"status": "ok", "version": __version__, "synthetic_data_only": True}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        checks = readiness.run_checks(app.state)
        ready = readiness.is_ready(checks)
        return JSONResponse({"status": "ready" if ready else "not_ready", "checks": checks}, status_code=200 if ready else 503)

    @app.get("/metrics", include_in_schema=False)
    def metrics(request: Request) -> Response:
        # Operator-facing and off unless a token is configured. Aggregate numbers only (see observability/metrics.py).
        token = settings.metrics_token
        if not token:
            return JSONResponse(envelope(ProblemCode.NOT_FOUND, "resource not found", _rid(request)), status_code=404)
        presented = request.headers.get("authorization", "")
        if not (presented.startswith("Bearer ") and hmac.compare_digest(presented[7:].encode(), token.encode())):
            return JSONResponse(envelope(ProblemCode.AUTHENTICATION_REQUIRED, "authentication required", _rid(request)),
                                status_code=401, headers={"WWW-Authenticate": "Bearer"})
        return Response(app.state.measurements.scrape(), media_type=CONTENT_TYPE)

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        headers = {}
        if exc.code is ProblemCode.RATE_LIMITED:
            headers["Retry-After"] = str(exc.details.get("retry_after", 60))
        if exc.code is ProblemCode.AUTHENTICATION_REQUIRED:
            headers["WWW-Authenticate"] = "Bearer"
        details = {k: v for k, v in exc.details.items() if k != "audit"}
        return JSONResponse(envelope(exc.code, exc.message, _rid(request), details), status_code=exc.http_status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [{"loc": [str(p) for p in e["loc"]], "type": e["type"]} for e in exc.errors()]  # no input echoing
        return JSONResponse(envelope(ProblemCode.VALIDATION_ERROR, "request validation failed", _rid(request), {"fields": fields}),
                            status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: ProblemCode.NOT_FOUND, 405: ProblemCode.VALIDATION_ERROR, 401: ProblemCode.AUTHENTICATION_REQUIRED}.get(
            exc.status_code, ProblemCode.VALIDATION_ERROR)
        return JSONResponse(envelope(code, "resource not found" if exc.status_code == 404 else "request not allowed", _rid(request)),
                            status_code=exc.status_code)

    @app.exception_handler(OperationalError)
    async def storage_error(request: Request, exc: OperationalError) -> JSONResponse:
        log.error("storage error", extra={"request_id": _rid(request)})
        return JSONResponse(envelope(ProblemCode.STORAGE_UNAVAILABLE, "storage temporarily unavailable", _rid(request)), status_code=503)

    @app.exception_handler(IntegrityError)
    async def db_error(request: Request, exc: IntegrityError) -> JSONResponse:
        log.error("database error", extra={"request_id": _rid(request)})
        return JSONResponse(envelope(ProblemCode.VERSION_CONFLICT, "concurrent change; refresh and retry", _rid(request)), status_code=409)

    @app.exception_handler(StaleDataError)
    async def stale_write(request: Request, exc: StaleDataError) -> JSONResponse:
        # Someone else changed the record between our read and our write (the version check on Referral and Appointment).
        return JSONResponse(envelope(ProblemCode.VERSION_CONFLICT, "concurrent change; refresh and retry", _rid(request)), status_code=409)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Never leak payloads or stack traces; log only a redacted summary.
        frames = [f"{f.filename.rsplit('homereach', 1)[-1]}:{f.lineno}:{f.name}" for f in traceback.extract_tb(exc.__traceback__)][-6:]
        log.error("unhandled error %s frames=%s", redact({"type": type(exc).__name__, "request_id": _rid(request)}), frames)
        return JSONResponse({"error": {"code": "internal_error", "message": "unexpected error", "details": {},
                                       "requestId": _rid(request)}}, status_code=500)

    _ = HTTP_STATUS  # contract: every ProblemCode has a status
    return app
