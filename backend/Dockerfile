# syntax=docker/dockerfile:1
# Apt Referral Platform API. SYNTHETIC DATA ONLY; this image is not approved for real patient data (docs/human-gates.md).
#
# Build context is backend/, plus the shared feature library (INT-4) as a named context:
#   docker build --build-context features=libs/features -t homereach-api backend
# The base image is pinned by digest. Dependabot (docker ecosystem) proposes new digests; CI smoke-tests every one.

ARG PYTHON_IMAGE=python:3.12-slim-trixie@sha256:a6e34c598f2467ed0e9a8d349809fcd8b5c603269512df273a0bb1784edc11b1

# ---- build: hashed runtime dependencies and the package, in a virtualenv we copy across ----------------------------
FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /src
# Runtime lock only: no pytest, ruff, pip-audit or SBOM tooling in the image.
COPY requirements-runtime.lock ./
RUN pip install --require-hashes -r requirements-runtime.lock
# The shared feature library has no third-party dependencies, so it is installed on its own, before the service that imports it.
COPY --from=features . /features
RUN pip install --no-deps /features
COPY pyproject.toml ./
COPY src ./src
RUN pip install --no-deps .

# ---- runtime ----------------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="homereach-api" \
      org.opencontainers.image.description="Apt Referral Platform API (synthetic data only)" \
      org.opencontainers.image.source="https://github.com/koenchill/home-reach-care-lab"
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONFAULTHANDLER=1
RUN groupadd --system --gid 10001 homereach \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin homereach
COPY --from=build /opt/venv /opt/venv
WORKDIR /app
# Migrations travel with the image so the same artefact can run `alembic upgrade head` and check the schema at startup.
COPY alembic.ini ./
COPY migrations ./migrations
USER 10001:10001
EXPOSE 8000
# Liveness only (/healthz never touches the database). Orchestrators should use /readyz for readiness.
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=2).read()"]
# One process per container; scale with replicas. The rate limiter is per instance until OPS-4.
CMD ["uvicorn", "homereach.api.app:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
