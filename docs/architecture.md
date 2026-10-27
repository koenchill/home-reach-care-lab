# Logical architecture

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
