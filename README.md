# Apt Referral Platform

Fragmented referrals, slow verification, and scheduling conflicts delay home care and leave visits incomplete.
Apt Referral Platform gives care teams one workspace to verify referrals, match patients with available clinicians, and
track visits through completion, reducing coordination work and helping patients receive care sooner.

> **SYNTHETIC DATA ONLY. NEVER enter real patient data into this repository, its CI, or any deployment of it.**
> No business associate agreement (BAA) is in place for any hosting used by this project. The API rejects
> file uploads and raw clinical-note fields. See [docs/safety-and-scope.md](docs/safety-and-scope.md).

This is an independent concept. It is not a reconstruction of any employer's proprietary systems, and it is not
a production healthcare system or a certified medical device.

## Repository layout

| Path | Purpose |
| --- | --- |
| `backend/` | Python domain core, versioned FastAPI, authorization matrix, integration, scoring (`homereach` package) |
| `science/` | Synthetic data generator, baseline experiment, evaluation report, model card, registry artifact export |
| `libs/features/` | The one definition of the model's input features, imported by both `science` and `backend` (see [ADR-0006](docs/adr/0006-shared-feature-library.md)) |
| `frontend/` | React + TypeScript coordination workspace (generated from the OpenAPI contract) |
| `docs/` | Implementation plan, traceability, [roadmap to production](docs/roadmap.md), governance, runbooks, ADRs |
| `.github/workflows/` | CI: backend, science, frontend, security checks |

## Source of truth

The design is in [`home-reach-care-lab.docx`](home-reach-care-lab.docx). The phased build is in
[docs/implementation-plan.md](docs/implementation-plan.md) and every flowchart node and gap (Appendix A) is
mapped in [docs/traceability.md](docs/traceability.md).

## Topology

The target logical architecture. The copy below must match the diagram in [docs/architecture.md](docs/architecture.md); CI fails
if they differ, so edit it there first and paste it here.

```mermaid
flowchart TD
    Staff["Authorized care staff"] --> Identity["Corporate identity and role policy"]
    Identity --> UI["Coordination workspace"]
    UI --> API["Versioned domain API"]
    Identity --> API
    API --> Rules["Readiness and scheduling rules"]
    Rules --> DB["PostgreSQL transactions"]
    DB --> Outbox["Outbox and durable jobs"]
    EHR["Approved EHR or referral source"] --> Adapter["Scoped source adapter"]
    Adapter --> Outbox
    Outbox --> Worker["Reconciliation and action workers"]
    Worker --> EHR
    Worker --> Store["Versioned evidence storage"]
    DB --> CDC["Change data capture"]
    CDC --> Warehouse["Governed analytical store"]
    Store --> Warehouse
    Warehouse --> Science["Point-in-time ML datasets"]
    Science --> Evaluation["Evaluation and clinical review"]
    Evaluation --> Registry["Approved model registry"]
    Registry --> Scoring["Bounded scoring service"]
    API --> Scoring
    Scoring --> API
    API --> Telemetry["Redacted telemetry, audit and SIEM"]
    Worker --> Telemetry
```

This is the design, not a description of what is running. The nodes are built and tested against synthetic data and fake
external systems. The analytical store is the `analytical_fact` table, filled from the change feed; `science/` reads that export
and still generates the frozen training set itself. A hosted warehouse is not deployed. The real identity provider, EHR/referral
source, remote evidence store and hosting are placeholders pending human gates. Status per node is in
[docs/traceability.md](docs/traceability.md).

## Quick start (synthetic only)

```powershell
# backend
cd backend
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -e ../libs/features -e ".[dev]"
pytest
uvicorn homereach.api.app:create_app --factory --reload

# science (reproduce the baseline experiment and registry artifact)
cd ../science
pip install -e ../libs/features -e ".[dev]"
pytest
python -m homereach_science.run --out artifacts

# frontend
cd ../frontend
npm install
npm run dev
```

## Branching

`feature branch -> PR -> dev -> (release PR) -> main`. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

See [LICENSE](LICENSE).
