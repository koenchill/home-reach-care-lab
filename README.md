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

### AWS deployment and AI application (target mapping, not provisioned)

How the logical nodes above would land on AWS, using the services named in [ADR-0001](docs/adr/0001-stack-and-boundaries.md).
**Documentation only: no AWS environment exists, no BAA is signed, and no real patient data may ever enter it.** Dashed grey boxes are
external parties or decisions that are still open ([human gates](docs/human-gates.md)). The README carries a copy of both diagrams.

#### 1. AWS infrastructure

```mermaid
flowchart TB
    Staff["Authorized care staff<br/>(browser)"]
    IdP["OIDC identity provider<br/>H2.1: not chosen"]
    EHR["Approved EHR or referral source<br/>H0.3: not approved"]
    LLM["OCR or LLM provider<br/>INT-8: none chosen"]

    subgraph AWS["AWS account (one region)"]
        Edge["CloudFront and AWS WAF<br/>TLS, rate rules"]
        Static["S3: frontend build<br/>(React workspace)"]
        ALB["Application Load Balancer"]

        subgraph VPC["Private VPC subnets"]
            API["ECS Fargate: domain API<br/>authz, readiness rules, scoring"]
            DB[("RDS PostgreSQL<br/>Multi-AZ, tenant scope, outbox")]
            Queue["SQS queue and DLQ<br/>durable jobs"]
            Worker["ECS Fargate: workers<br/>reconciliation and actions"]
        end

        subgraph Stores["Versioned storage, encrypted with KMS"]
            Evidence["S3: evidence storage"]
            Analytics[("Analytical store<br/>change feed export")]
            Registry["S3: model registry<br/>signed artifacts"]
        end

        Secrets["Secrets Manager and KMS<br/>key rings, signing keys"]
        Obs["CloudWatch redacted logs<br/>audit trail to SIEM"]
    end

    Staff --> Edge
    Edge --> Static
    Edge --> ALB
    ALB --> API
    Staff -.->|sign-in| IdP
    IdP -.->|claims| API

    API --> DB
    DB --> Queue
    Queue --> Worker
    Worker --> DB
    Worker --> Evidence
    Worker <-.->|scoped adapter| EHR
    Worker -.->|optional, gated| LLM

    DB --> Analytics
    Evidence --> Analytics
    Registry --> API

    Secrets -.-> API
    Secrets -.-> Worker
    API --> Obs
    Worker --> Obs

    classDef external stroke-dasharray: 5 5,fill:#f4f4f4,stroke:#777,color:#333
    classDef compute fill:#fff3e0,stroke:#e08a00,color:#222
    classDef data fill:#e3f2fd,stroke:#1e6fb8,color:#222
    classDef sec fill:#e8f5e9,stroke:#2e7d32,color:#222
    class IdP,EHR,LLM external
    class API,Worker,Queue,Edge,ALB compute
    class DB,Analytics,Evidence,Registry,Static data
    class Secrets,Obs sec
```

- **Request path:** staff sign in with the identity provider, then reach the API through CloudFront, WAF and the load balancer. The API
  and workers sit in private subnets and the database accepts connections only from them.
- **Work path:** a domain write and its outbox row commit in one PostgreSQL transaction. Jobs fan out through SQS (with a dead-letter
  queue) to workers, which call the source system through the scoped adapter and store versioned evidence in S3.
- **Security path:** KMS and Secrets Manager hold the key rings. Logs and audit events are redacted before they leave the services.

#### 2. AI application lifecycle

```mermaid
flowchart LR
    Analytics[("Analytical store<br/>never the scheduling database")]
    Train["Training job<br/>ECS scheduled task<br/>point-in-time datasets"]
    Eval["Evaluation report<br/>and model card"]
    Review{{"Independent clinical review<br/>human approval gate"}}
    Registry["Model registry<br/>S3, Ed25519-signed artifact"]
    Scoring["Bounded scoring<br/>inside the domain API"]
    Out["Score shown to staff<br/>role check, intended-use label,<br/>abstention, display log"]
    Monitor["Outcome and drift monitoring"]

    Analytics --> Train
    Train --> Eval
    Eval --> Review
    Review -->|"approve and release"| Registry
    Review -.->|"reject, rework"| Train
    Registry -->|"signature verified on load"| Scoring
    Scoring --> Out
    Out -.-> Monitor
    Monitor -.-> Analytics

    classDef data fill:#e3f2fd,stroke:#1e6fb8,color:#222
    classDef compute fill:#fff3e0,stroke:#e08a00,color:#222
    classDef ai fill:#ede7f6,stroke:#6a3fb5,color:#222
    class Analytics data
    class Train,Scoring compute
    class Eval,Review,Registry,Out,Monitor ai
```

- Training reads only the analytical store. A model reaches the registry only after independent review; promotion is never automatic.
- The API serves a score only from a signed, approved artifact that it verifies on load. Scores reach users only through the API.
- Outcomes and drift flow back into the analytical store, so the next training run starts from what actually happened.

**Open conflict to resolve at H2.1:** [docs/governance/subprocessors.md](docs/governance/subprocessors.md) records the owner's 2026-10-23 choice of
Azure East US and Entra ID. This AWS mapping is the alternative in ADR-0001. Pick one before any environment is provisioned and
update the other document.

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
