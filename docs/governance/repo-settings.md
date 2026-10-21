# Repository settings (OPS-11)

Settings that live in GitHub, not in the code. They are applied by `scripts/apply-repo-settings.ps1` so they can be reviewed
and re-applied. The script needs the GitHub CLI signed in as a repository administrator.

## Branch protection on `main` and `dev`

| Setting | Value | Why |
| --- | --- | --- |
| Changes only through a pull request | on | No direct pushes; every change has a diff, a description and CI |
| Required checks | `detect`, `repo-hygiene`, `backend`, `frontend`, `science`, `container` | A merge needs the whole pipeline green. `detect` is included because the others are skipped if it fails |
| Branch must be up to date before merging | off | Avoids rebase churn on the long-lived `dev` to `main` release PR. The OpenAPI check already catches a stale contract |
| Required approvals | 0 | One maintainer: GitHub does not let an author approve their own pull request, so a higher number blocks every merge. **Raise it when a second reviewer exists** |
| Code owner review | off | Same reason. Turn on when `.github/CODEOWNERS` names more than one person |
| Include administrators | on | The rule holds for the owner too. To make an emergency change, open a pull request; to relax the rule, change it here and say so in the PR |
| Force pushes | blocked | History is the audit trail for what was approved |
| Branch deletion | blocked | `main` and `dev` are long-lived |

When a job is added to or renamed in `.github/workflows/ci.yml`, update `$RequiredChecks` in the script and re-run it.
A required check that no longer exists blocks every merge.

## Private vulnerability reporting

GitHub does not offer this for a private personal repository (the API returns 404). Until the repository is public,
`SECURITY.md` tells reporters to contact the owner directly. When it is made public, re-run the script: it enables the feature and
`SECURITY.md` should then drop its "while private" paragraph.

## Checking the settings

```powershell
gh api repos/<owner>/<repo>/branches/main/protection --jq '{checks: .required_status_checks.contexts, admins: .enforce_admins.enabled, prs: .required_pull_request_reviews.required_approving_review_count, force: .allow_force_pushes.enabled}'
```
