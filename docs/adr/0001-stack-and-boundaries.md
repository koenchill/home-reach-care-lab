# ADR-0001: Stack and boundaries

Status: accepted (proposed choices from doc section 4, not claims about any employer's stack).

- Backend: Python, FastAPI, Pydantic, SQLAlchemy, Alembic. PostgreSQL is the target; SQLite is used for fast local tests of portable logic.
  PostgreSQL-only controls (row-level security, `EXCLUDE USING gist`) are applied in migrations and tested in CI against a real PostgreSQL service.
- Modular monolith for the API. Source adapters, ML work and optimization are separate workers because their credentials and resource profiles differ.
- Frontend: React + TypeScript, API types generated from the committed OpenAPI artifact (`docs/openapi.json`).
- No Redis/Kafka/Kubernetes until measured need.
- No blockchain, no wallet.
- AWS mapping (ECS Fargate, RDS, S3, SQS+DLQ, Secrets Manager, KMS, WAF) is documentation only; no environment is provisioned or PHI-authorized by this repository.
