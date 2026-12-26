# Logical architecture

```mermaid
flowchart TB
    subgraph PEOPLE["1 · People and sign-in"]
        Staff["Care staff"]
        Identity["Sign-in and permissions<br/>who may see or do what"]
    end

    subgraph DESK["2 · The daily work"]
        UI["Staff workspace<br/>the screens people use"]
        API["Front desk of the system<br/>checks every request"]
        Rules["Booking rules<br/>is the referral ready, who is free"]
    end

    subgraph RECORDS["3 · Records and follow-up"]
        DB[("Main records")]
        Outbox["To-do list<br/>work waiting to be done"]
        Worker["Background helpers<br/>send, retry and double-check"]
        Store[("Proof of what happened")]
    end

    subgraph PARTNER["4 · Outside partner"]
        EHR["Referral source<br/>hospital or clinic system"]
        Adapter["Translator<br/>reads only what is allowed"]
    end

    subgraph LEARNING["5 · Learning from past visits"]
        CDC["Copy of each change"]
        Warehouse[("Reporting records")]
        Science["Study data"]
        Evaluation["Test results<br/>and clinical review"]
        Registry["Approved prediction models"]
        Scoring["Prediction helper<br/>advice only"]
    end

    Telemetry["6 · Health checks and activity log<br/>private details removed"]

    Staff --> Identity
    Identity --> UI
    UI --> API
    Identity --> API
    API --> Rules
    Rules --> DB
    DB --> Outbox
    EHR --> Adapter
    Adapter --> Outbox
    Outbox --> Worker
    Worker --> EHR
    Worker --> Store
    DB --> CDC
    CDC --> Warehouse
    Store --> Warehouse
    Warehouse --> Science
    Science --> Evaluation
    Evaluation --> Registry
    Registry --> Scoring
    API --> Scoring
    Scoring --> API
    API --> Telemetry
    Worker --> Telemetry

    classDef people fill:#e8f1fb,stroke:#1e6fb8,color:#1b2a3a
    classDef desk fill:#e6f6f1,stroke:#1f8a70,color:#1b2a3a
    classDef records fill:#fff4e0,stroke:#d98200,color:#1b2a3a
    classDef partner fill:#f4f4f4,stroke:#777777,color:#1b2a3a,stroke-dasharray:5 5
    classDef learning fill:#f1ebfb,stroke:#6a3fb5,color:#1b2a3a
    classDef watch fill:#fdeaf0,stroke:#c2185b,color:#1b2a3a
    class Staff,Identity people
    class UI,API,Rules desk
    class DB,Outbox,Worker,Store records
    class EHR,Adapter partner
    class CDC,Warehouse,Science,Evaluation,Registry,Scoring learning
    class Telemetry watch

    style PEOPLE fill:#f6faff,stroke:#1e6fb8,color:#1e6fb8
    style DESK fill:#f4fbf8,stroke:#1f8a70,color:#1f8a70
    style RECORDS fill:#fffaf0,stroke:#d98200,color:#9a5b00
    style PARTNER fill:#fbfbfb,stroke:#777777,color:#555555
    style LEARNING fill:#f9f6fe,stroke:#6a3fb5,color:#6a3fb5
```

The labels are in plain words, because the README shows the same diagram to people who are not engineers. The technical names:

| Plain label | What it is |
| --- | --- |
| Sign-in and permissions | Corporate identity provider and the role policy (`homereach.policy`, `homereach.api.auth`) |
| Staff workspace | React application (`frontend/`) |
| Front desk of the system | Versioned domain API (`homereach.api`) |
| Booking rules | Readiness and scheduling rules (`homereach.domain`) |
| Main records | PostgreSQL transactions (`homereach.persistence`) |
| To-do list | Outbox and durable jobs |
| Background helpers | Reconciliation and action workers (`homereach.integration.jobs`) |
| Proof of what happened | Versioned evidence storage |
| Referral source, Translator | Approved EHR or referral source, and the scoped source adapter |
| Copy of each change | Change data capture |
| Reporting records | Governed analytical store |
| Study data, Test results, Approved prediction models | Point-in-time ML datasets, evaluation and clinical review, approved model registry |
| Prediction helper | Bounded scoring service |
| Health checks and activity log | Redacted telemetry, audit and SIEM |

## AWS deployment and AI application (target mapping, not provisioned)

How the logical nodes above would land on AWS, laid out to the [AWS Well-Architected Framework](https://aws.amazon.com/architecture/well-architected/)
and using the services named in [ADR-0001](adr/0001-stack-and-boundaries.md) plus the standard landing-zone controls around them.
**Documentation only: no AWS environment exists, no BAA is signed, and no real patient data may ever enter it.** Dashed grey boxes are
external parties or decisions that are still open ([human gates](human-gates.md)). The README shows a
plain picture of the first diagram: [aws-architecture.png](aws-architecture.png), drawn from [aws-architecture.drawio](aws-architecture.drawio),
which opens in draw.io. Change the diagram below and that file together.

### 1. AWS infrastructure (multi-account, multi-AZ, tiered subnets)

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

### 2. AI application lifecycle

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

**Open conflict to resolve at H2.1:** [governance/subprocessors.md](governance/subprocessors.md) records the owner's 2026-10-23 choice of
Azure East US and Entra ID. This AWS mapping is the alternative in ADR-0001. Pick one before any environment is provisioned and
update the other document.

## Rules that apply to every edge
- Scores reach users **only** through the domain API (role check, intended-use label, abstention, display log).
- Identity gates the API and every worker, not only the UI.
- ML datasets come from the analytical store, never the scheduling database.
- Evaluation -> Registry is a governed release (independent approval), never automatic promotion.
- Every component performs its own permission check; tenant scope is enforced again in the database.

## Edges the source document requires but the flowchart does not draw (implemented here)
| Missing edge | Implementation |
| --- | --- |
| Warehouse -> Scoring feature snapshots (server-side, point-in-time) | `homereach.scoring.features` |
| Adapter, Scoring -> Telemetry | `homereach.observability` used by adapter and scoring |
| Identity -> Audit | `homereach.audit` records auth decisions |
| External systems (IdP, eligibility, routing, EVV aggregator, SMS/voice, OCR/LLM, MDM) | Ports in `homereach.integration.ports`, fakes for tests |

## Module map
| Package | Responsibility |
| --- | --- |
| `homereach.domain` | Pure rules: state machines, readiness, scheduling, outreach, safety, clinical review, representatives |
| `homereach.policy` | Authorization matrix (deny by default) and purpose checks |
| `homereach.persistence` | SQLAlchemy models, repositories, outbox/inbox, migrations |
| `homereach.integration` | Adapter, event precedence, quarantine, cursors, identity matching, worker, versioned evidence, change feed and analytical store |
| `homereach.audit` / `homereach.observability` | Tamper-evident audit, correlation IDs, redaction |
| `homereach.scoring` | Registry loader (signature verified), bounded scorer, score lifecycle |
| `homereach.api` | FastAPI v1 routes, problem codes, idempotency, rate limits |
