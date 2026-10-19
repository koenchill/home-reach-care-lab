# Contributing

## Hard rules

1. **Synthetic data only.** Never commit, paste, or upload real patient information (names, MRNs, DOBs,
   addresses, notes). Test fixtures use obviously fictional IDs such as `S-101`.
2. **No secrets in git.** Use environment variables; `.env.example` documents names only.
3. **A model never sets medical urgency, eligibility, priority or slot access.** Scores are support signals
   shown only through the domain API, only to approved roles, only on referral detail.
4. **Every state change has a rationale and an audit event.** No silent overwrites of history; use amendment events.

## Workflow

- Branch from `dev`: `feat/<phase>-<topic>`, `fix/...`, `docs/...`, `chore/...`.
- Open a PR into `dev`. CI must pass. Describe the plan phase and the doc gap numbers (Appendix A) addressed.
- PR checklist: tests added, no PHI, authorization-matrix entries updated if endpoints changed, OpenAPI
  schema diff reviewed, traceability updated.
- `dev -> main` happens through a release PR after phase exit evidence is attached.

## Human gates

Some plan items need accountable humans (clinical lead, privacy/security reviewer, statistician, legal,
operations). Code can scaffold them but cannot satisfy them. Such items are tracked in
[docs/human-gates.md](docs/human-gates.md) and must not be marked complete by automation.
