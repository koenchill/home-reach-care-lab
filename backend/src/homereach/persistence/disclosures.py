"""The access/disclosure log: patient-linked data that left the service, or was opened under emergency access.

It is not a list of every read. Staff reading a referral in the course of their work is in the audit chain only. `RECORDED` and
`NOT_RECORDED` are returned with every lookup, so an empty list is not mistaken for proof that nothing was disclosed. Which events belong
here is a working choice that a privacy officer has not reviewed (H0.3).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from sqlalchemy.orm import Session

from .models import AccessDisclosureLog, Appointment, Referral
from .services import new_id

SCHEDULER = "source scheduler"
NOTICE_SERVICE = "notice delivery service"
DOWNTIME_EXPORT = "downtime schedule, printed or saved by staff"
EMERGENCY = "staff member under emergency access"

RECORDED = (
    "Each booking and cancellation sent to the source scheduler. It is recorded just before it is sent, so an entry can exist for one that "
    "then failed.",
    "Each patient notice handed to the delivery service, recorded the same way.",
    "Each download of the downtime schedule, once for every patient on it.",
    "Each referral or visit opened under emergency access.",
)
NOT_RECORDED = (
    "Staff opening a record as part of their usual work. That is in the audit chain.",
    "Lists opened under emergency access. They are in the audit chain, not linked to a patient.",
    "Anything disclosed outside this service, such as by phone, on paper or by the source system.",
    "Anything from before the release that started writing to this log.",
)


def record(session: Session, *, tenant_id: str, patient_ref: str, disclosed_to: str, purpose: str, by: str, at: datetime,
           entry_id: str | None = None) -> None:
    session.add(AccessDisclosureLog(id=entry_id or new_id("dl"), tenant_id=tenant_id, patient_ref=patient_ref, disclosed_to=disclosed_to,
                                    purpose=purpose, at=at, by=by))


def record_once(session: Session, entry_id: str, **entry) -> None:
    """For work that is retried: the same event is one entry, however many attempts it takes."""
    if session.get(AccessDisclosureLog, entry_id) is None:
        record(session, entry_id=entry_id, **entry)


def record_patients(session: Session, patient_refs: Iterable[str], **entry) -> None:
    for ref in sorted(set(patient_refs)):
        record(session, patient_ref=ref, **entry)


def patient_of(session: Session, tenant_id: str, kind: str, entity_id: str) -> str | None:
    """The patient a referral or an appointment belongs to."""
    if kind == "appointment":
        appt = session.get(Appointment, entity_id)
        entity_id = appt.referral_id if appt is not None and appt.tenant_id == tenant_id else ""
    elif kind != "referral":
        return None
    ref = session.get(Referral, entity_id) if entity_id else None
    return ref.patient_ref if ref is not None and ref.tenant_id == tenant_id else None
