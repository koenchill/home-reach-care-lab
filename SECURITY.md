# Security policy

This repository contains a concept prototype that uses **synthetic data only**. It is not approved for real patient data
(see `docs/human-gates.md`; every gate is Open).

## Reporting a vulnerability

Do not open a public issue, and do not include real personal or health information in any report.

- **While this repository is private:** contact the repository owner (@koenchill) directly and privately. GitHub's "Report a
  vulnerability" form is not available for private personal repositories.
- **Once the repository is public:** use "Report a vulnerability" on the Security tab. Run `scripts/apply-repo-settings.ps1`
  as a repository administrator to switch it on, then delete the paragraph above.

Include the affected path or endpoint, the steps to reproduce on synthetic data, and the impact you expect.

## What is in scope

- Authorization, tenant isolation (row-level security), audit-chain, idempotency and job-claim logic in `backend/`.
- The request guards (body limits, forbidden identifier keys, origin checks).
- Supply-chain issues in the locked dependencies (`backend/requirements.lock`, `app/science/requirements.lock`, `frontend/package-lock.json`).

## What is out of scope

- Findings that need real credentials or real data: none are stored here.
- The development identity port and development signing keys. They are labelled `dev-only`, and production refuses them at startup.

## Handling

Fixes go through a normal pull request into `dev` with the full CI run, then a release PR to `main`. Breach handling for any
future real deployment is in `docs/runbooks/breach-response.md` (draft, owner and legal deadlines still to be set).
