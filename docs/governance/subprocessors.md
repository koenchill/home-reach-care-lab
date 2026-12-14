# Subprocessor and hosting register (Appendix A #8, #21)

Status: **vendors selected; no agreement and no account.** Hosting and identity are the owner's working choice
(`owner-decisions.md`). Microsoft offers a HIPAA business associate agreement for in-scope Azure services and for Entra ID.
**None is signed, and no subscription or tenant exists** (H2.1 Open). H0.3 is complete for the incident response owner and does not sign these agreements. Protected health information must not be sent to any
service until that agreement is signed.

| Service | Purpose | Data classes it would touch | Agreement in place | Region | Approved by / date |
| --- | --- | --- | --- | --- | --- |
| Microsoft Azure (Database for PostgreSQL, containers for the API and workers) | Run API, workers, database | protected | **No** | East US (`eastus`); recovery copy in the paired region West US (`westus`) | selected 2026-10-23; agreement not signed |
| Microsoft Entra ID | Staff sign-in | staff identifiers | **No** | United States tenant, not created | selected 2026-10-23; agreement not signed |
| _Messaging provider_ | Patient reminders | contact details, appointment times | **No** | _tbd_ | _none_ |
| No separate store. The API rejects file uploads | Verification evidence | protected | **No** | would be the same Azure subscription | _none_ |
| _Model/LLM or OCR provider_ | Document extraction (if ever used) | protected | **No** | _tbd_ | _none_ |
| Azure Monitor, same subscription | Logs, metrics, traces | must be redacted | **No** | East US | selected 2026-10-23; agreement not signed |

## Rules

- Nothing is added to this register by automation. A privacy/security reviewer records the agreement and date.
- A service that could receive protected data and has no agreement stays disabled. The code has no such integration enabled:
  the extraction harness runs on synthetic documents only, and uploads of files are rejected by the API guards.
- Changing a vendor or region is a change request that re-runs `runbooks/breach-response.md` contacts and the data-flow review.
- Customer-facing hosting claims (for example "no PHI leaves your tenant") must match this register or not be made.
