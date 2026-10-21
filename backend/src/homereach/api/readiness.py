"""Readiness checks behind `/readyz` (OPS-3).

`/healthz` answers "is the process alive" and never touches a dependency, so an orchestrator restarts a hung process but does not
restart a healthy one because the database is down. `/readyz` answers "should this instance receive traffic": it checks the
dependencies a request needs. Responses carry check names and ok/fail only. Reasons are logged server-side without payloads.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text

from homereach.persistence import epoch
from homereach.persistence.schema_version import schema_status

log = logging.getLogger("homereach")

OK, FAIL, SKIPPED = "ok", "fail", "skipped"


def run_checks(state: Any) -> dict[str, str]:
    """`state` is `app.state`. Dependent checks fail when the database does, so a down database is never reported as ready."""
    settings = state.settings
    checks: dict[str, str] = {}

    try:
        with state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = OK
    except Exception as exc:  # any failure means not ready
        log.error("readiness: database check failed (%s)", type(exc).__name__)
        checks["database"] = FAIL

    if checks["database"] == FAIL:
        checks["schema"] = checks["recovery_epoch"] = FAIL
    else:
        if state.engine.dialect.name == "sqlite":
            checks["schema"] = SKIPPED  # development and tests create the schema directly; there is no Alembic history
        else:
            status = schema_status(state.engine)
            if not status.ok:
                log.error("readiness: schema %s", status.describe())
            checks["schema"] = OK if status.ok else FAIL
        try:
            with state.session_factory() as session:
                epoch.effective_epoch(session, settings.recovery_epoch)
            checks["recovery_epoch"] = OK
        except Exception as exc:
            log.error("readiness: recovery epoch unreadable (%s)", type(exc).__name__)
            checks["recovery_epoch"] = FAIL

    if settings.enable_pilot_prediction:
        checks["model"] = OK if state.model is not None else FAIL
    else:
        checks["model"] = SKIPPED
    return checks


def is_ready(checks: dict[str, str]) -> bool:
    return all(v in (OK, SKIPPED) for v in checks.values())
