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
| `app/science/` | Synthetic data generator, baseline experiment, evaluation report, model card, registry artifact export |
| `app/features/` | The one definition of the model's input features, imported by both `science` and `backend` (see [ADR-0006](docs/adr/0006-shared-feature-library.md)) |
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
external systems. The analytical store is the `analytical_fact` table, filled from the change feed; `app/science/` reads that export
and still generates the frozen training set itself. A hosted warehouse is not deployed. The real identity provider, EHR/referral
source, remote evidence store and hosting are placeholders pending human gates. Status per node is in
[docs/traceability.md](docs/traceability.md).

### AWS deployment and AI application (target mapping, not provisioned)

How the logical nodes above would land on AWS, laid out to the [AWS Well-Architected Framework](https://aws.amazon.com/architecture/well-architected/)
and using the services named in [ADR-0001](docs/adr/0001-stack-and-boundaries.md) plus the standard landing-zone controls around them.
**Documentation only: no AWS environment exists, no BAA is signed, and no real patient data may ever enter it.** Dashed grey boxes are
external parties or decisions that are still open ([human gates](docs/human-gates.md)). The README carries a copy of both diagrams.

#### 1. AWS infrastructure (multi-account, multi-AZ, tiered subnets)

```mermaid
flowchart TB
    Staff["Authorized care staff<br/>(browser)"]
    IdP["OIDC identity provider<br/>H2.1: not chosen"]
    EHR["Approved EHR or referral source<br/>H0.3: not approved"]
    LLM["OCR or LLM provider<br/>INT-8: none chosen"]

    subgraph ORG["AWS Organizations: one account per concern, guardrails by SCP"]
        direction TB

        subgraph SEC["Security and log-archive accounts"]
            Trail["CloudTrail and AWS Config<br/>organization-wide, immutable S3"]
            Guard["GuardDuty and Security Hub"]
            SIEM["SIEM"]
        end

        subgraph PROD["Production workload account: one region, 2 or more AZs"]
            direction TB
            Edge["Route 53, CloudFront,<br/>AWS WAF and Shield, ACM TLS"]
            Static["S3: frontend build<br/>origin access control"]

            subgraph VPC["VPC: three subnet tiers across AZs"]
                direction TB
                subgraph PUB["Public subnets"]
                    ALB["Application Load Balancer<br/>HTTPS only"]
                    NAT["NAT gateways<br/>egress to approved sources only"]
                end
                subgraph APP["Private application subnets"]
                    API["ECS Fargate: domain API<br/>auto scaling, least-privilege task role"]
                    Worker["ECS Fargate: workers<br/>auto scaling, least-privilege task role"]
                end
                subgraph DATA["Isolated data subnets: no internet route"]
                    DB[("RDS PostgreSQL<br/>Multi-AZ, encrypted, point-in-time recovery")]
                end
                VPCE["VPC endpoints<br/>S3, ECR, SQS, KMS, Secrets Manager, Logs"]
            end

            subgraph REG["Regional managed services"]
                Queue["SQS queue and DLQ"]
                Evidence["S3: evidence storage"]
                Analytics[("S3: analytical store<br/>change feed export")]
                Registry["S3: model registry<br/>signed artifacts"]
                ECR["ECR: scanned images<br/>pinned by digest"]
                Secrets["Secrets Manager and KMS<br/>customer-managed keys"]
                Logs["CloudWatch<br/>redacted logs, alarms on SLIs"]
                Backup["AWS Backup<br/>encrypted, cross-region copy"]
            end
        end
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
    Worker --> NAT
    NAT <-.->|scoped adapter| EHR
    NAT -.->|optional, gated| LLM

    DB --> Analytics
    Evidence --> Analytics
    Registry --> API
    ECR -.-> APP
    APP -.->|AWS APIs stay on the AWS network| VPCE
    Secrets -.-> APP
    DB -.-> Backup

    APP --> Logs
    Logs --> SIEM
    PROD -.->|audit and config events| Trail
    Trail --> Guard

    classDef external stroke-dasharray: 5 5,fill:#f4f4f4,stroke:#777,color:#333
    classDef compute fill:#fff3e0,stroke:#e08a00,color:#222
    classDef data fill:#e3f2fd,stroke:#1e6fb8,color:#222
    classDef net fill:#fce4ec,stroke:#c2185b,color:#222
    classDef sec fill:#e8f5e9,stroke:#2e7d32,color:#222
    class IdP,EHR,LLM external
    class API,Worker,Queue,ECR compute
    class DB,Analytics,Evidence,Registry,Static,Backup data
    class Edge,ALB,NAT,VPCE net
    class Secrets,Logs,Trail,Guard,SIEM sec
```

- **Request path:** staff sign in with the identity provider, then reach the API through CloudFront, WAF and the load balancer. Only the
  load balancer and NAT gateways sit in public subnets. The API and workers are in private subnets and the database is in isolated subnets
  that accept connections only from the application tier.
- **Work path:** a domain write and its outbox row commit in one PostgreSQL transaction. Jobs fan out through SQS (with a dead-letter
  queue) to workers, which call the source system through the scoped adapter and store versioned evidence in S3. Calls to AWS services
  go through VPC endpoints, so that traffic does not cross the internet.
- **Security path:** KMS and Secrets Manager hold the key rings. Logs and audit events are redacted before they leave the services, then
  flow to a separate security account that the workload account cannot modify.

| Well-Architected pillar | Practice shown above |
| --- | --- |
| Security | Separate accounts with SCP guardrails; WAF and Shield at the edge; TLS everywhere; three subnet tiers with no internet route to data; VPC endpoints; customer-managed KMS keys; Secrets Manager; least-privilege task roles; org-wide CloudTrail, Config and GuardDuty; S3 public access blocked |
| Reliability | Two or more AZs; RDS Multi-AZ with point-in-time recovery; auto-scaled stateless tasks; SQS with a DLQ; AWS Backup with a cross-region copy (see the [restore runbook](runbooks)) |
| Operational excellence | Everything defined as code before it is applied; scanned, digest-pinned images from ECR; CI gates on lockfiles, vulnerabilities and the API contract; alarms on the SLIs in `homereach.observability.slo` |
| Performance efficiency | CloudFront in front of static assets; Fargate sized per task and scaled on load; the open-loop harness in `scripts/load_test.py` sets the targets |
| Cost optimization | VPC endpoints cut NAT data charges; S3 lifecycle rules on evidence and logs; right-size tasks from load-test results; one region until a recovery objective says otherwise |
| Sustainability | Managed, shared services over self-run servers; scale to the observed load rather than the peak |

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
pip install -e ../app/features -e ".[dev]"
pytest
uvicorn homereach.api.app:create_app --factory --reload

# science (reproduce the baseline experiment and registry artifact)
cd ../app/science
pip install -e ../features -e ".[dev]"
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
