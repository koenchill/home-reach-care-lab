# ADR-0002: Model selection rule

Status: accepted for the synthetic pipeline; to be re-ratified by the independent reviewer at Phase 5 (H5.1).

Context: the original rule selected the lowest validation Brier score, but the intended use is ranking patients for a capacity-limited
support offer. On the synthetic test cohort the calibrated logistic model's Brier skill versus prevalence was only about 0.04.

Decision: select on **average precision on the validation cohort**, preferring the simpler calibrated logistic model when it is within
0.01 AP of the best. Brier score, calibration slope/intercept and net benefit are reported as secondary evidence. The test cohort is never used
for selection. The operating point is chosen from support capacity and cost ratio, not from the test set, and is recorded in the model card.
