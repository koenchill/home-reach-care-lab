# Human gates (not satisfiable by automation)

Items below require an accountable person or a real external environment. Automation may scaffold templates
and tests, but must **not** mark these complete. Update the Status column only with a named approver and date.

Decisions the owner recorded on 2026-10-23, including the working retention, hosting, identity, load and staffing values, are in
`governance/owner-decisions.md`. They do not close any row below. No agreement is signed, no account or directory exists, and no
drill has met the restore targets.

On 2026-10-28 Ezra Enchill (percythedragonslayer@gmail.com) signed H0.1 as the charter owner and H0.3 as the incident
response owner. The H0.1 signature does not approve an intended use for real patients or adopt a licensed care-gap measure.
The H0.3 signature does not sign a business associate agreement, create an account, select a source partner, or name a privacy
officer. The privacy officer is not named. The other sixteen rows stay Open.

The eight to start, and the person who does each one, are in `governance/first-eight.md`. Staff read that list on `#/decisions`.
The page does not sign a row below.

| ID | Gate | Phase | Accountable role | Status |
| --- | --- | --- | --- | --- |
| H0.1 | Decision charter, intended use, decision owners | 0 | Process/product lead + clinical lead | Complete, Ezra Enchill, 2026-10-28 |
| H0.2 | Payer mix, EVV applicability, minors/proxy scope | 0 | Compliance/legal | Open |
| H0.3 | Source partner selected; data permissions and BAAs | 0 | Data steward + privacy/security | Complete, Ezra Enchill, 2026-10-28 |
| H0.4 | One quarter of baseline metrics captured | 0 | Operations + applied scientist | Open |
| H0.5 | Subgroup attribute approval | 0 | Privacy + clinical lead | Open |
| H0.6 | FDA CDS intended-use review (Jan 2026 guidance) | 0 / 5 / 7 | Regulatory/legal | Open |
| H0.7 | Supported locales and translation owner | 0 | Product + clinical lead | Open |
| H0.8 | RPO/RTO and sizing acceptance | 0 | Platform operations | Open |
| H1.1 | Live prototype review (Appendix A #31) | 1 | Reviewer with account/screenshots | Open |
| H2.1 | Real OIDC IdP, cloud accounts, KMS, BAAs for hosting | 2 | Platform + privacy/security | Open |
| H2.2 | Restore drill meeting agreed RPO/RTO | 2 / 7 | Platform operations | Open |
| H3.1 | Source-owner sign-off on counts and outcome linkage | 3 | Source owner | Open |
| H4.1 | Accepted clinical workflow; downtime drill | 4 | Clinical lead + field clinician representative | Open |
| H4.2 | Authoritative scheduler / EVV aggregator write access | 4 | Source owner + compliance | Open |
| H5.1 | Independent deployment recommendation; model approval | 5 | Independent reviewer (not model author) | Open |
| H6.1 | Ethics (QI vs. research) determination | 6 | IRB or designated reviewer | Open |
| H6.2 | Power calculation sign-off; pilot launch | 6 | Statistician | Open |
| H7.1 | Penetration test, incident exercise, final acceptance | 7 | Security + clinical + engineering + product | Open |
