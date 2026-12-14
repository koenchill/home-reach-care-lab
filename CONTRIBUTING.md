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
- Add a line to `CHANGELOG.md` under **Unreleased** for anything a deployer would notice. A new migration also needs a row in the
  rollback table in `docs/governance/releases.md` (a test fails without it).

## Running the PostgreSQL tests locally

Row-level security, the no-double-booking exclusion constraint and the migrations are only exercised on PostgreSQL. By default
those tests are skipped; CI runs them. To run the whole backend suite against a real PostgreSQL 16 on your machine:

```powershell
.\scripts\test-postgres.ps1          # needs Docker Desktop running; starts its own container on port 55432, then stops it
.\scripts\test-postgres.ps1 -Keep    # leave the container up
.\scripts\test-postgres.ps1 -- -k rls   # extra arguments go to pytest
```

The tests drop and recreate the `public` schema of their database, so the script uses a dedicated throwaway container and never
your own database. If you run pytest yourself, set `HOMEREACH_TEST_PG_URL` to a **disposable** database only.

## Shared feature library

`app/features` holds the model's feature definitions (names, order, bounds, how lead time is counted, input checks). `science` trains on it and `backend` serves with it, and it has no third-party dependencies, so it is installed with `--no-deps` next to each. Changing it changes the feature contract: bump `FEATURE_VERSION`, retrain, and expect the service to refuse the old model (by design). Run `pytest ../app/features/tests` after a change.

## Dependencies

`backend/` and `app/science/` install from hashed lockfiles (`requirements.lock`), so every build uses the same versions. When you
change `dependencies` or the `dev` extra in a `pyproject.toml`, regenerate that package's lock (needs [uv](https://docs.astral.sh/uv/)):

```powershell
cd backend   # or science
uv pip compile pyproject.toml --extra dev --python-version 3.12 --universal --generate-hashes -o requirements.lock
# backend only: the smaller lock the container image installs (no test or lint tools)
uv pip compile pyproject.toml --python-version 3.12 --universal --generate-hashes -o requirements-runtime.lock
```

To pick up newer versions of everything, add `--upgrade`. CI fails if the lock does not match `pyproject.toml`, installs with
`--require-hashes`, runs `pip check` and `pip-audit`, and publishes an SBOM per component. Dependabot opens weekly update PRs
into `dev`. All workflow actions are pinned to commit SHAs (CI checks this).

Install locally the same way CI does:

```powershell
pip install --require-hashes -r requirements.lock
pip install --no-deps -e ../app/features -e .   # from backend/; from app/science use ../features
```

## Human gates

Some plan items need accountable humans (clinical lead, privacy/security reviewer, statistician, legal,
operations). Code can scaffold them but cannot satisfy them. Such items are tracked in
[docs/human-gates.md](docs/human-gates.md) and must not be marked complete by automation.
