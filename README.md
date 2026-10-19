# HomeReach Care Lab

Fragmented referrals, slow verification, and scheduling conflicts delay home care and leave visits incomplete.
HomeReach gives care teams one workspace to verify referrals, match patients with available clinicians, and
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
| `frontend/` | React + TypeScript coordination workspace (generated from the OpenAPI contract) |
| `docs/` | Implementation plan, traceability, governance, runbooks, ADRs |
| `.github/workflows/` | CI: backend, science, frontend, security checks |

## Source of truth

The design is in [`home-reach-care-lab.docx`](home-reach-care-lab.docx). The phased build is in
[docs/implementation-plan.md](docs/implementation-plan.md) and every flowchart node and gap (Appendix A) is
mapped in [docs/traceability.md](docs/traceability.md).

## Quick start (synthetic only)

```powershell
# backend
cd backend
python -m venv .venv ; .\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest
uvicorn homereach.api.app:create_app --factory --reload

# science (reproduce the baseline experiment and registry artifact)
cd ../science
pip install -e ".[dev]"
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
