# Success metrics (fixed in Phase 0, doc section 1)

| Metric | Numerator | Denominator | Window |
| --- | --- | --- | --- |
| Referral-to-visit conversion (primary) | Referrals with a completed, documented visit | Referrals confirmed eligible and not withdrawn | Agreed horizon from referral receipt (default 30 days) |
| Time to first completed visit | Median and p90 days, eligible referral to completed visit | Completed referrals; censored reported separately | Same horizon |
| Access equity gap | Conversion difference between each subgroup and overall | Eligible referrals per subgroup, with a minimum sample size | Same horizon |
| Coordinator effort | Touches per completed visit | Completed visits | Monthly |

Rules: censored referrals (horizon not yet elapsed) are excluded from conversion and reported separately; subgroups below the
minimum count are suppressed; every displayed metric names its window and denominator. Executable definitions: `homereach.metrics`.
