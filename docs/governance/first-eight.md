# First eight decisions

These are the eight to start. Each one is done by the person in the Who column, outside this repository. This file does not
sign a gate. `docs/human-gates.md` stays the status record, and every gate there stays Open until that person writes a name and a
date there.

Reading this file, or the staff page that repeats it (`#/decisions`), is not that signature. The page does not create an account,
name a person, connect a source, raise the approval count, attach a drill result, or record a capacity figure.

| Order | Gates | Who | What the person does | Already written | Stays refused | Status |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | H0.3, H2.1 | Platform + privacy/security | Sign the Microsoft business associate agreement. Create the Azure subscription in East US with the recovery copy in West US. Connect an Entra tenant and keep its tenant id outside this repository. | Azure East US, West US, and Entra ID are the selected names. | No agreement is signed. No subscription exists. No tenant id exists. This list does not create an account. | Open |
| 2 | H0.3 | Privacy/security | Name the incident owner and a real privacy officer. Write those names in the status record with a date. priv-1 and tadm-1 are synthetic subject ids, not those people. | The federal breach clocks are written. The synthetic subjects are priv-1 and tadm-1. | The incident owner is unnamed. A privacy officer has not reviewed the clocks. This list does not name a person. | Open |
| 3 | H0.1 | Process/product lead + clinical lead | Fill the decision charter with an owner for each task, including care-gap measures and monitoring thresholds, and record the intended use. | The charter template lists each task and the only action a prediction may trigger. | Owners stay TBD. Care-gap measures stay draft_needs_owner. This list does not approve an intended use. | Open |
| 4 | H0.2 | Compliance/legal | Decide the payer mix, whether EVV applies, the scope for minors and proxies, and whether any state needs retention longer than 2192 days. | EVV rule code exists and stays off until a state confirmation. Unset retention uses 2192 days for a closed referral. | Payer mix, minors, and proxy scope are not decided. This list does not lengthen retention. | Open |
| 5 | INT-1, H3.1 | Data steward + source owner | Choose the source partner, approve the permitted field list, and sign the agreement. Then sign the daily counts. | This service's daily counts are on the reconciliation page. The adapter in tests is a fake. | No partner and no field list. This list does not connect a source. | Open |
| 6 | OPS-11 | Repository owner | Add a second reviewer on the repository. Then raise required approvals above zero. Cut a release tag only as a separate decision. | Branch protection requires the six checks and includes administrators. Required approvals are 0. | This list does not add a person and does not raise the approval count. No release tag is cut. | Open |
| 7 | H4.1 | Clinical lead + field clinician representative | Accept the clinical workflow that is already on the screens. Run the downtime drill and the lone-worker drill and attach the results to the runbooks. | Referral, visit, safety, reconciliation, and outcome screens run on synthetic data. | The workflow is not accepted. No drill result is attached. This list is not that acceptance. | Open |
| 8 | H0.8 | Platform operations | Accept 1 hour, 4 hours, and 10 requests per second as the pass or fail line for a later drill and a later load run. Write the acceptance in the status record. | Those three numbers are the working targets. The restore rehearsal in CI does not measure them. | The hours are not accepted. No drill has met them. This list does not record a capacity result. | Open |
