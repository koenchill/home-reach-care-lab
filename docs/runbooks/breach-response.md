# Runbook: suspected exposure of protected data

Status: **draft, unapproved.** The incident response owner is Ezra Enchill, percythedragonslayer@gmail.com, recorded 2026-10-28.
The privacy officer is not named (H0.3). The federal notification floors are recorded as unreviewed working rules in
`../governance/owner-decisions.md`. A privacy officer has not reviewed them. A state or a contract can be shorter.
This runbook does not decide that any event is a breach, and the service does not send these notices.

## Detect

Signals available in this repo: audit chain verification failure, unexpected rows in `access_disclosure_log`
(`GET /api/v1/patients/{patient_ref}/disclosures`, or the staff page `#/disclosures`), repeated `authorization_denied` or `forbidden_field` problem codes,
redaction-test failures in CI, secrets scan failure in `repo-hygiene`.

## Contain (first hour)

1. The recorded incident response owner is Ezra Enchill (percythedragonslayer@gmail.com). Open a private incident record. Do not paste protected data into tickets or chat.
2. Revoke the affected principal's sessions at the identity provider (H2.1). Rotate the `job` key if a machine claim may be exposed (`key-rotation.md`: for a suspected compromise, remove the old key at once).
3. Set `enable_pilot_prediction=false` if the scoring path is implicated (see `model-rollback.md`).
4. Preserve evidence: snapshot the audit chain and verify its hash links before any restore or cleanup.

## Assess

- Use the disclosure log and audit chain to list which patients' records were read, by whom, and when.
- Determine whether data was identifiable, encrypted, and actually acquired or viewed.
- Record the facts and the decision with the legal reviewer. Do not conclude "no breach" without that review.

## Notify

The working rules, until a privacy officer reviews them (`../governance/owner-decisions.md`):

- Individuals: without unreasonable delay, and no later than 60 calendar days after discovery (45 CFR 164.404).
- Media: if more than 500 residents of one state or jurisdiction are affected, on that same clock (45 CFR 164.406). Five hundred
  exactly does not, by itself, require media notice.
- The Secretary of Health and Human Services: if 500 or more individuals, at the same time as the notice to individuals
  (45 CFR 164.408(b)); if fewer than 500, no later than 60 calendar days after the end of the calendar year (45 CFR 164.408(c)).
- A business associate tells the covered entity no later than 60 calendar days after discovery (45 CFR 164.410).
- Notice waits when a law-enforcement official says it would impede an investigation (45 CFR 164.412). The regulation does not set
  how long that delay lasts.

Compliance/legal still decides whether a particular event is a breach, whom to notify, and whether a shorter clock applies
(patients, partner or covered entity, regulators, subprocessors per `../governance/subprocessors.md`). This project is not a covered
entity or a business associate, holds no protected data, and has sent no notice. Information-blocking and patient-rights obligations
are reviewed at the same time.

## Recover and learn

Fix the root cause with a PR that adds a failing test first. Re-run the full CI. Record the post-incident review, update the
authorization matrix or guards if a gap was found, and update this runbook.

## Never

Delete or edit audit entries; restore over the evidence before it is preserved; reuse a compromised key.
