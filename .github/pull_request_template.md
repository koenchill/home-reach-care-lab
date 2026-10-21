## What and why

<!-- One or two sentences. Link the traceability row or gap this closes. -->

## Checks

- [ ] Synthetic data only; no secrets, no real identifiers or PHI
- [ ] Tests added or updated; CI is green
- [ ] If the API changed: `docs/openapi.json` and `frontend/src/api/schema.d.ts` regenerated, and no breaking change (or a versioning note)
- [ ] If dependencies changed: lockfile regenerated (see CONTRIBUTING.md, Dependencies)
- [ ] If a human gate is touched: `docs/human-gates.md` is NOT marked complete by this PR
- [ ] `docs/traceability.md` updated if a status changed
