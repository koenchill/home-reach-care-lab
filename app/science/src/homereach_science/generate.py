"""Fictional appointment generator (doc section 12). Fixed seed, actual synthetic booking dates, SHA-256 digest of the frozen CSV.

DISCLOSURE (doc gap fill): the patient-side label is drawn from a logistic function of the five declared features PLUS an
unobserved per-patient frailty term and one interaction (long lead time with a prior missed visit). Because the signal is
logistic-shaped by construction, a logistic model is EXPECTED to do well here; this comparison says nothing about which model
family wins on real data. Language and region are audit-only; they correlate with contact attempts and travel minutes on purpose
so the proxy analysis has something to find. All identifiers are artificial; each row is a separate patient."""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

SEED = 20261017
AS_OF = date(2026, 10, 17)  # the doc's "mature before" date
TARGET_PREVALENCE = 0.13
MISSING_LABEL_RATE = 0.015  # feed gaps: the label is UNKNOWN (never silently negative)

COHORTS = (  # name, rows, first day, last day
    ("train", 2500, date(2026, 1, 1), date(2026, 5, 31)),
    ("calibration", 600, date(2026, 6, 1), date(2026, 6, 30)),
    ("validation", 600, date(2026, 7, 1), date(2026, 7, 31)),
    ("test", 700, date(2026, 8, 1), date(2026, 8, 31)),
)
LANGUAGES = (("en", 0.78), ("es", 0.14), ("other", 0.08))
REGIONS = (("north", 0.30), ("south", 0.25), ("east", 0.25), ("west", 0.20))
COLUMNS = (
    "appointment_id", "patient_id", "cohort", "booked_date", "booked_start", "lead_days", "prior_missed", "contacts_before",
    "travel_minutes", "reminder_optin", "language", "region", "outcome_cause", "patient_noncompletion",
    "operational_noncompletion", "label_known", "outcome_matures_by",
)
# label = patient no-show or patient-initiated cancellation within 48h after the booked start (provider/ops causes are separate)
LOGIT = {"intercept_before_calibration": -2.6, "lead_days": 0.04, "prior_missed": 0.42, "contacts_before": 0.09,
         "reminder_optin": -0.55, "travel_minutes": 0.010, "long_lead_with_prior_miss": 0.45, "frailty_sd": 0.7}


def _sigmoid(x: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-x))


@dataclass(frozen=True)
class Dataset:
    csv_text: str
    digest: str
    rows: list[dict]


def disclosure() -> dict:
    return {
        "summary": "Outcomes are generated from a logistic function of the five features plus unobserved frailty and one interaction.",
        "implication": "A logistic model is expected to perform well by construction; this says nothing about real-data model choice.",
        "label": "patient no-show or patient-initiated cancellation within 48h after the booked start",
        "separate_operations_label": "provider/operational noncompletion is generated independently and reported as an operations metric only",
        "coefficients": LOGIT,
        "target_prevalence": TARGET_PREVALENCE,
        "audit_only_correlations": "contacts_before correlates with language; travel_minutes correlates with region (deliberate proxy structure)",
        "missing_labels": f"{MISSING_LABEL_RATE:.1%} of rows have an unknown label (feed gap); they are excluded, not treated as negative",
        "seed": SEED,
    }


def generate() -> Dataset:
    rng = np.random.default_rng(SEED)
    n = sum(c[1] for c in COHORTS)
    cohort = np.concatenate([[c[0]] * c[1] for c in COHORTS])
    day_offsets = np.concatenate([rng.integers(0, (c[3] - c[2]).days + 1, size=c[1]) for c in COHORTS])
    starts = np.concatenate([[c[2].toordinal()] * c[1] for c in COHORTS])
    booked_ord = starts + day_offsets

    lang = rng.choice([x[0] for x in LANGUAGES], size=n, p=[x[1] for x in LANGUAGES])
    region = rng.choice([x[0] for x in REGIONS], size=n, p=[x[1] for x in REGIONS])
    lead = np.clip(np.round(rng.gamma(2.0, 3.5, size=n)), 0, 30).astype(int)
    prior = np.clip(rng.poisson(0.45 + 0.10 * (lang != "en"), size=n), 0, 6).astype(int)
    contacts = np.clip(rng.poisson(1.4 + 0.5 * (lang == "es") + 0.4 * (lang == "other"), size=n), 0, 8).astype(int)
    mu = math.log(20) + 0.35 * (region == "west") + 0.15 * (region == "south")
    travel = np.clip(np.round(rng.lognormal(mu, 0.45, size=n)), 3, 90).astype(int)
    reminder = (rng.random(n) < (0.62 - 0.08 * (lang == "other"))).astype(int)
    frailty = rng.normal(0.0, LOGIT["frailty_sd"], size=n)

    c = LOGIT
    base = (c["intercept_before_calibration"] + c["lead_days"] * lead + c["prior_missed"] * prior + c["contacts_before"] * contacts
            + c["reminder_optin"] * reminder + c["travel_minutes"] * travel
            + c["long_lead_with_prior_miss"] * ((lead > 14) & (prior >= 1)) + frailty)
    lo, hi = -6.0, 6.0  # bisection: shift the intercept so overall prevalence hits the target
    for _ in range(60):
        mid = (lo + hi) / 2
        if _sigmoid(base + mid).mean() < TARGET_PREVALENCE:
            lo = mid
        else:
            hi = mid
    p = _sigmoid(base + (lo + hi) / 2)
    y_patient = rng.random(n) < p
    p_op = 0.04 + 0.05 * (region == "west") + 0.02 * (region == "south")
    y_ops = (rng.random(n) < p_op) & ~y_patient
    known = rng.random(n) >= MISSING_LABEL_RATE
    patient_ids = rng.permutation(n) + 1

    order = np.lexsort((np.arange(n), booked_ord))  # chronological, stable
    lines = [",".join(COLUMNS)]
    rows: list[dict] = []
    for rank, i in enumerate(order, start=1):
        booked = date.fromordinal(int(booked_ord[i]))
        start = booked + timedelta(days=int(lead[i]))
        matures = start + timedelta(days=2 + 7)
        cause = "unknown" if not known[i] else ("patient" if y_patient[i] else "operational" if y_ops[i] else "completed")
        pn = "" if not known[i] else str(int(y_patient[i]))
        on = "" if not known[i] else str(int(y_ops[i]))
        rec = [f"SYN-A-{rank:06d}", f"SYN-P-{int(patient_ids[i]):06d}", str(cohort[i]), booked.isoformat(), start.isoformat(),
               str(int(lead[i])), str(int(prior[i])), str(int(contacts[i])), str(int(travel[i])), str(int(reminder[i])),
               str(lang[i]), str(region[i]), cause, pn, on, str(int(known[i])), matures.isoformat()]
        lines.append(",".join(rec))
        rows.append(parse_row(rec))
    text = "\n".join(lines) + "\n"
    return Dataset(text, hashlib.sha256(text.encode("utf-8")).hexdigest(), rows)


def parse_row(rec: list[str]) -> dict:
    d = dict(zip(COLUMNS, rec, strict=True))
    for k in ("lead_days", "prior_missed", "contacts_before", "travel_minutes", "reminder_optin", "label_known"):
        d[k] = int(d[k])
    for k in ("patient_noncompletion", "operational_noncompletion"):
        d[k] = None if d[k] == "" else int(d[k])
    return d


def load_csv(text: str) -> list[dict]:
    lines = text.strip("\n").split("\n")
    if tuple(lines[0].split(",")) != COLUMNS:
        raise ValueError("unexpected CSV columns")
    return [parse_row(line.split(",")) for line in lines[1:]]


def digest_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
