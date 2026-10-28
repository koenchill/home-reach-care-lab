"""The booking model's input features: one definition, used by training and by serving (INT-4).

Training (`science`) and serving (`backend`) both import this module, so the feature names, their order, their bounds, how a
lead time is counted and how a vector is checked cannot drift apart. Five declared INTEGER features, each frozen as of the
prediction time (the cutoff). Language and region are audit-only fields and are never model inputs. Bounds are a simple input
guard, not an out-of-distribution detector.

Standard library only. A change here changes `FEATURE_VERSION`, which changes the model artifact contract: a model trained
against another version is refused at load (`check_artifact_contract`).
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

FEATURE_VERSION = "booking-features-v1"
FEATURES: tuple[str, ...] = ("lead_days", "prior_missed", "contacts_before", "travel_minutes", "reminder_optin")
BOUNDS: dict[str, tuple[int, int]] = {
    "lead_days": (0, 30),
    "prior_missed": (0, 6),
    "contacts_before": (0, 8),
    "travel_minutes": (3, 90),
    "reminder_optin": (0, 1),
}
AUDIT_ONLY = ("language", "region")
# Proposed for a fairness review. None is approved (H0.5) and none may become a model input or an audit field
# until that review. Language and region stay the only attributes the synthetic report shows.
PROPOSED_EQUITY_ATTRIBUTES = ("age_band", "sex", "race_ethnicity", "payer", "rurality")
# Columns that exist only AFTER the prediction time and must never be features (leakage guard).
FORBIDDEN_AS_FEATURE = (
    "outcome_cause", "patient_noncompletion", "operational_noncompletion", "label_known", "cancellation_status",
    "completed", "encounter", "claim", "revised_note", "downstream_outreach",
)
SUSPECTED_PROXIES = ("travel_minutes", "contacts_before")  # may stand in for neighbourhood, income or race


class FeatureError(ValueError):
    """A feature value or vector is not acceptable. `code` is one of contract, integer, range, time."""

    def __init__(self, message: str, *, code: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


# ---- deriving values ---------------------------------------------------------------------------------------------
def local_date(moment: datetime, tz: str) -> date:
    """The calendar date of a moment in the given IANA time zone. Naive datetimes are refused: which clock they use is unknown."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise FeatureError("a time used for a feature must be timezone-aware", code="time")
    return moment.astimezone(ZoneInfo(tz)).date()


def lead_days(start: date, booked: date) -> int:
    """Whole CALENDAR days from the day the prediction is made (the cutoff) to the day of the visit.

    This is how the training data counts it (`booked_date` + `lead_days` = `booked_start`, both dates). Counting elapsed 24-hour
    periods instead would call a cutoff at 23:00 the night before a 09:00 visit 0 days and training would call it 1. Callers
    holding datetimes must convert to dates in the visit's time zone first (`local_date`), never in UTC."""
    delta = (start - booked).days
    if delta < 0:
        raise FeatureError("the cutoff must not be after the visit", code="time")
    return delta


def build_vector(*, start: datetime, cutoff: datetime, tz: str, prior_missed: int, contacts_before: int, travel_minutes: int,
                 reminder_optin: int) -> dict[str, int]:
    """The serving path from raw booking facts to a checked feature vector. Training rows already hold these values."""
    return validate_vector({
        "lead_days": lead_days(local_date(start, tz), local_date(cutoff, tz)),
        "prior_missed": prior_missed, "contacts_before": contacts_before, "travel_minutes": travel_minutes,
        "reminder_optin": reminder_optin,
    })


# ---- checking ----------------------------------------------------------------------------------------------------
def equity_attributes() -> dict[str, list[str]]:
    """Language and region are reported. Everything else on the proposed list is unapproved and unused."""
    leaked = [name for name in PROPOSED_EQUITY_ATTRIBUTES if name in FEATURES or name in AUDIT_ONLY]
    if leaked:
        raise FeatureError(f"an unapproved equity attribute is in the feature contract: {leaked}", code="contract")
    return {"reported": list(AUDIT_ONLY), "proposed": list(PROPOSED_EQUITY_ATTRIBUTES), "approved": []}


def validate_vector(values: Mapping[str, object], features: tuple[str, ...] = FEATURES,
                    bounds: Mapping[str, tuple[int, int] | list[int]] = BOUNDS) -> dict[str, int]:
    """Refuse missing, extra, non-numeric, non-finite, fractional and out-of-range inputs; return plain integers.

    `features` and `bounds` default to this library's contract; serving passes the loaded artifact's (checked equal at load)."""
    missing = [f for f in features if f not in values]
    extra = [k for k in values if k not in features]
    if missing or extra:
        raise FeatureError("feature vector does not match the model contract", code="contract",
                           details={"missing": missing, "unexpected": extra})
    out: dict[str, int] = {}
    for f in features:
        v = values[f]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or float(v) != int(v):
            raise FeatureError(f"feature '{f}' must be a finite integer", code="integer", details={"feature": f})
        lo, hi = bounds[f]
        if not lo <= int(v) <= hi:
            raise FeatureError(f"feature '{f}' is outside the supported range [{lo}, {hi}]", code="range", details={"feature": f})
        out[f] = int(v)
    return out


# ---- the contract a model must match ------------------------------------------------------------------------------
def contract() -> dict[str, Any]:
    return {"version": FEATURE_VERSION, "features": list(FEATURES), "bounds": {f: list(BOUNDS[f]) for f in FEATURES}}


def contract_fingerprint() -> str:
    """Short digest of the contract, for logs and reports. Changes whenever the version, a name, an order or a bound changes."""
    text = json.dumps(contract(), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def check_artifact_contract(artifact: Mapping[str, Any]) -> None:
    """Refuse a model artifact whose feature contract differs from this library. Fails closed rather than scoring on skewed inputs."""
    want = contract()
    got = {
        "version": artifact.get("feature_version"),
        "features": artifact.get("features"),
        "bounds": {k: list(v) for k, v in dict(artifact.get("bounds") or {}).items()},
    }
    problems = [name for name in ("version", "features", "bounds") if got[name] != want[name]]
    if problems:
        raise FeatureError(
            f"model feature contract differs from the serving feature library ({', '.join(problems)}); retrain against "
            f"{FEATURE_VERSION} or deploy the matching service", code="contract", details={"differs": problems})


# ---- counts from analytical facts (the other four features, besides lead_days) ------------------------------------
# Misses, contacts and travel minutes are read from analytical facts at a cutoff. A fact at the cutoff is not included.
# Reminder opt-in is still a caller-supplied integer: no consent row stores it.
PATIENT_MISS_COMMANDS = frozenset({"mark_no_show", "cancel_patient"})
DELIVERED_NOTICE = frozenset({"sent", "delivered"})


def _fact_time(value: object) -> datetime:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        moment = datetime.fromisoformat(value)
    else:
        raise FeatureError("a fact time must be a timestamp", code="time")
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise FeatureError("a time used for a feature must be timezone-aware", code="time")
    return moment


def prior_missed_before(facts: Sequence[Mapping[str, object]], *, patient_ref: str, cutoff: datetime) -> int:
    """How many patient-side misses for this patient are strictly before the cutoff. One fact is one transition."""
    return sum(
        1 for fact in facts
        if fact.get("patient_ref") == patient_ref and fact.get("command") in PATIENT_MISS_COMMANDS
        and _fact_time(fact.get("occurred_at")) < cutoff
    )


def travel_minutes_before(facts: Sequence[Mapping[str, object]], *, patient_ref: str, cutoff: datetime) -> int | None:
    """Travel minutes on the latest fact for this patient strictly before the cutoff, or None when no fact carries them."""
    found: int | None = None
    latest: datetime | None = None
    for fact in facts:
        if fact.get("patient_ref") != patient_ref or "travel_minutes" not in fact:
            continue
        moment = _fact_time(fact.get("occurred_at"))
        if moment >= cutoff:
            continue
        value = fact["travel_minutes"]
        if isinstance(value, bool) or not isinstance(value, int):
            raise FeatureError("travel minutes on a fact must be an integer", code="integer", details={"feature": "travel_minutes"})
        if latest is None or moment >= latest:
            latest = moment
            found = value
    return found


def contacts_before_cutoff(facts: Sequence[Mapping[str, object]], *, patient_ref: str, cutoff: datetime) -> int:
    """Notices recorded as sent or delivered strictly before the cutoff. A failed or suppressed notice is not a contact."""
    return sum(
        1 for fact in facts
        if fact.get("origin") == "notice" and fact.get("patient_ref") == patient_ref
        and fact.get("delivery_status") in DELIVERED_NOTICE and _fact_time(fact.get("occurred_at")) < cutoff
    )
