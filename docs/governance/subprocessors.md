# Subprocessor and hosting register (Appendix A #8, #21)

Status: **template, intentionally empty of real vendors.** No hosting, identity, messaging, OCR/LLM or analytics vendor has been
chosen or contracted (H0.3, H2.1 Open). The owner recorded on 2026-10-23 that none will be invented (`owner-decisions.md`).
Protected health information must not be sent to any service without a signed agreement that covers it.

| Service | Purpose | Data classes it would touch | Agreement in place | Region | Approved by / date |
| --- | --- | --- | --- | --- | --- |
| _Cloud hosting_ | Run API, workers, database | protected | **No** | _tbd_ | _none_ |
| _Identity provider (OIDC)_ | Staff sign-in | staff identifiers | **No** | _tbd_ | _none_ |
| _Messaging provider_ | Patient reminders | contact details, appointment times | **No** | _tbd_ | _none_ |
| _Evidence/object store_ | Verification evidence | protected | **No** | _tbd_ | _none_ |
| _Model/LLM or OCR provider_ | Document extraction (if ever used) | protected | **No** | _tbd_ | _none_ |
| _Observability_ | Logs, metrics, traces | must be redacted | **No** | _tbd_ | _none_ |

## Rules

- Nothing is added to this register by automation. A privacy/security reviewer records the agreement and date.
- A service that could receive protected data and has no agreement stays disabled. The code has no such integration enabled:
  the extraction harness runs on synthetic documents only, and uploads of files are rejected by the API guards.
- Changing a vendor or region is a change request that re-runs `runbooks/breach-response.md` contacts and the data-flow review.
- Customer-facing hosting claims (for example "no PHI leaves your tenant") must match this register or not be made.
