# Safety and scope

## Synthetic-only
- This repository and any demo deployment must never receive real patient data. No BAA exists for the hosting used.
- The API enforces this: multipart/file uploads are rejected (415), request bodies are size-bounded (413), and
  fields that look like raw clinical notes or direct identifiers are rejected (422). Absence of an upload screen is not the control.

## In scope (first release)
One approved home-care service line, one source system, one region, verified staff, reconciled referral-to-visit outcome,
shadow mode first (no outbound messages, no source mutations).

## Out of scope
Autonomous diagnosis, treatment recommendations, emergency triage, automatic denial of care, billing adjudication,
unrestricted chart search, independent clinical priority assignment. A model never sets medical urgency.
Patient self-service is a later, separately authenticated surface. Blockchain is not used.

## Field safety and downtime
Approved home-safety flags are recorded from the source; the model never infers safety risk. A printable daily schedule
and a documented manual fallback exist for downtime (see `docs/runbooks/downtime.md`).

## Regulatory inputs (verify at Phase 0 and before release)
HIPAA Security Rule, breach notification, 42 CFR Part 2 and state laws, information blocking, Medicaid EVV (where applicable),
FDA CDS guidance (January 2026), WCAG 2.2 AA. These are review inputs, not certifications.
