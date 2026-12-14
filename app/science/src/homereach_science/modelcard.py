"""Model card (doc gap fill): intended and prohibited use, training population and dates, label, features and excluded proxies,
operating point and rationale, overall and subgroup results with intervals, failure modes, monitoring plan, owner, approval and
retirement criteria. Generated from the report so it can never drift from the numbers."""

from __future__ import annotations

from typing import Any

from .experiment import INTENDED_USE, PROHIBITED_USES


def _f(x: Any, nd: int = 3) -> str:
    return f"{x:.{nd}f}" if isinstance(x, (int, float)) else str(x)


def render(report: dict[str, Any], artifact: dict[str, Any]) -> str:
    t = report["test"]
    ds = report["dataset"]
    op = report["operating_point"]
    lines = [
        "# Model card: booking-outcome prediction (SYNTHETIC)",
        "",
        f"Model version: `{artifact['model_version']}`  |  Dataset digest: `{ds['digest_sha256']}`  |  Artifact digest: `{artifact['digest_sha256']}`",
        "",
        "> Fictional data from a disclosed generator. Nothing here is evidence about real patients or real-world performance.",
        "",
        "## Intended use",
        INTENDED_USE,
        "",
        "## Prohibited uses",
        *[f"- {u}" for u in PROHIBITED_USES],
        "",
        "## Training population and dates",
        *[f"- {k}: {v['rows']} rows ({v['labelled']} with known labels), {v['first']} to {v['last']}" for k, v in ds["cohorts"].items()],
        f"- Patients are artificial and each appears once; patient overlap between cohorts is {report['readiness']['checks']['patient_overlap_between_cohorts']}.",
        f"- {report['readiness']['test_patients_with_prior_history']['count']} of {report['readiness']['test_patients_with_prior_history']['of']} test patients have prior history (counted strictly before prediction time).",
        f"- Only booked appointments are represented. {report['readiness']['selection_bias_note']}",
        "",
        "## Label",
        f"- Positive: {report['label_definition']['positive']}.",
        f"- {report['label_definition']['unknown']}.",
        f"- {report['label_definition']['separate_operations_label']}.",
        "",
        "## Features and excluded proxies",
        f"- Model inputs ({report['features']['version']}): {', '.join(report['features']['model_inputs'])}.",
        f"- Audit-only (never inputs): {', '.join(report['features']['audit_only'])}.",
        *[f"- Suspected proxy `{k}`: {v['recommendation']} (validation AP cost {_f(v['validation_ap_cost_of_dropping'])}). Decision: {v['decision']}."
          for k, v in report["proxy_analysis"]["decisions"].items()],
        "",
        "## Operating point",
        f"- Threshold {_f(op['threshold'])} (capacity cutoff {_f(op['threshold_from_capacity'])}, cost-ratio cutoff {_f(op['threshold_from_cost_ratio'])}), chosen on validation.",
        f"- Validation: flags {_f(op['validation']['flagged_fraction'])} of visits, precision {_f(op['validation']['precision'])}, recall {_f(op['validation']['recall'])}.",
        f"- Test at the same threshold: flags {_f(t['at_operating_point']['flagged_fraction'])}, precision {_f(t['at_operating_point']['precision'])}, recall {_f(t['at_operating_point']['recall'])}.",
        f"- {op['rationale']}",
        "",
        "## Results on the untouched test cohort",
        f"- n={t['n']}, positives={t['positives']}, prevalence={_f(t['prevalence'], 4)}.",
        f"- Average precision {_f(t['average_precision'], 4)} (95% interval {_f(t['average_precision_ci95'][0], 4)} to {_f(t['average_precision_ci95'][1], 4)}); {_f(t['ap_vs_prevalence_ratio'], 2)}x the prevalence baseline.",
        f"- ROC AUC {_f(t['roc_auc'], 4)} (secondary). Brier {_f(t['brier'], 4)}; Brier skill vs the training-prevalence forecast {_f(t['brier_skill_vs_reference'])}.",
        f"- Calibration slope {_f(t['calibration']['slope'])}, intercept (slope fixed at 1) {_f(t['calibration']['intercept_in_the_large'])}.",
        f"- Top 20%: precision {_f(t['top_20_percent']['precision'])}, recall {_f(t['top_20_percent']['recall'])}.",
        f"- {report['plain_language']}",
        "",
        "## Selection",
        f"- {report['selection']['rule']}. Chosen: `{report['selection']['chosen']}`. The superseded Brier rule would have chosen `{report['selection']['superseded_rule_would_choose']}`.",
        "- The generator draws outcomes from a logistic-shaped function, so a logistic model is expected to do well; see the disclosure in the report.",
        "",
        "## Subgroup results (audit only)",
    ]
    for attr in ("language", "region"):
        for k, v in report["subgroups"][attr].items():
            if "suppressed" in v:
                lines.append(f"- {attr}={k}: n={v['n']} ({v['suppressed']})")
            else:
                ap = v["average_precision"]
                lines.append(f"- {attr}={k}: n={v['n']}, prevalence {_f(v['prevalence'])}, mean predicted {_f(v['mean_predicted'])}, "
                             f"flagged {_f(v['flagged_fraction'])}, AP {_f(ap) if isinstance(ap, float) else ap}")
    lines += [
        "- Intersections are reported only at or above the predeclared minimum count. Synthetic subgroup numbers do not establish fairness.",
        "",
        "## Known failure modes",
        "- Probabilities are only modestly better than the base rate; ranking is the useful signal.",
        "- Not valid for unscheduled patients, new services, new regions or real data.",
        "- Contact attempts and travel minutes may encode neighbourhood, income or race; drift or policy changes can shift them.",
        "- Feedback loop: once support is triggered, future labels reflect it. Keep the randomized holdout.",
        "",
        "## Monitoring plan",
        "- Daily: input drift (population stability per feature), score distribution, abstention rate, data freshness.",
        "- Monthly: calibration and recall on mature labels. Thresholds that trigger review, retraining or rollback are predeclared in the monitoring configuration.",
        "- Owner responds: applied science lead (named by operations before any pilot).",
        "",
        "## Ownership, approval and retirement",
        "- Owner: applied science lead (role; person to be named). Decision owner for use: operations leader.",
        f"- Approval status: **{artifact['approval']['status']}**. Approved by: none. Approval date: none. Required: {', '.join(artifact['approval']['requires'])}.",
        f"- Expires {artifact['expires_after_days']} days after signing unless re-approved. Retire on: model replacement, feature or source change, failed monitoring thresholds, or loss of the intended use.",
        "",
    ]
    return "\n".join(lines)
