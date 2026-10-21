# Runbook: suspected exposure of protected data

Status: **draft, unapproved.** Owner: privacy/security lead (H0.3). Notification duties and deadlines depend on the
jurisdiction, contracts and BAAs and **must be set by compliance/legal**; this runbook does not assert any deadline.

## Detect

Signals available in this repo: audit chain verification failure, unexpected rows in `access_disclosure_log`
(`GET /api/v1/patients/{patient_ref}/disclosures`), repeated `authorization_denied` or `forbidden_field` problem codes,
redaction-test failures in CI, secrets scan failure in `repo-hygiene`.

## Contain (first hour)

1. Name an incident lead and open a private incident record. Do not paste protected data into tickets or chat.
2. Revoke the affected principal's sessions at the identity provider (H2.1). Rotate the `job` key if a machine claim may be exposed (`key-rotation.md`: for a suspected compromise, remove the old key at once).
3. Set `enable_pilot_prediction=false` if the scoring path is implicated (see `model-rollback.md`).
4. Preserve evidence: snapshot the audit chain and verify its hash links before any restore or cleanup.

## Assess

- Use the disclosure log and audit chain to list which patients' records were read, by whom, and when.
- Determine whether data was identifiable, encrypted, and actually acquired or viewed.
- Record the facts and the decision with the legal reviewer. Do not conclude "no breach" without that review.

## Notify

Compliance/legal decides whether, whom and when to notify (patients, partner/covered entity, regulators, subprocessors per
`../governance/subprocessors.md`). Information-blocking and patient-rights obligations are reviewed at the same time.

## Recover and learn

Fix the root cause with a PR that adds a failing test first. Re-run the full CI. Record the post-incident review, update the
authorization matrix or guards if a gap was found, and update this runbook.

## Never

Delete or edit audit entries; restore over the evidence before it is preserved; reuse a compromised key.
