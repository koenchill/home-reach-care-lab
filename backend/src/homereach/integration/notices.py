"""Persist closed-loop notices and record delivery (gap #39).

`domain.notifications.NoticeBook` is the rule. This module stores the same facts: source confirmation, notification,
delivery and acknowledgement are different columns. Delivering a notice does not acknowledge it. A failed or suppressed
delivery opens a manual task. A later reschedule or cancellation supersedes the earlier notice. It does not delete it.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from homereach.domain.notifications import NoticeBook, NoticeEvent
from homereach.persistence.models import NoticeRow

from .cdc import capture

KINDS = frozenset({"confirmation", "reschedule", "cancellation"})


def open_notice(session: Session, tenant_id: str, appointment_id: str, change_seq: int, kind: str,
                at: datetime) -> NoticeRow:
    row = session.get(NoticeRow, (tenant_id, appointment_id, change_seq))
    if row is not None:
        return row
    if kind in ("reschedule", "cancellation"):
        older = session.execute(select(NoticeRow).where(
            NoticeRow.tenant_id == tenant_id, NoticeRow.appointment_id == appointment_id,
            NoticeRow.change_seq < change_seq, NoticeRow.superseded_by.is_(None),
        )).scalars()
        for previous in older:
            previous.superseded_by = change_seq
    row = NoticeRow(
        tenant_id=tenant_id, appointment_id=appointment_id, change_seq=change_seq, kind=kind,
        source_confirmed_at=at if kind == "confirmation" else None, delivery_status="not_sent",
    )
    session.add(row)
    return row


def apply_delivery(row: NoticeRow, status: str, at: datetime) -> NoticeRow:
    """Apply the domain rule onto the stored row. Acknowledgement is left untouched."""
    event = NoticeEvent(
        row.appointment_id, row.change_seq, row.kind, source_confirmed_at=row.source_confirmed_at,
        patient_notified_at=row.patient_notified_at, delivery_status=row.delivery_status, manual_task=row.manual_task,
    )
    NoticeBook.record_delivery(event, status, at)
    row.delivery_status = event.delivery_status
    row.patient_notified_at = event.patient_notified_at
    row.manual_task = event.manual_task
    return row


def capture_delivery(session: Session, row: NoticeRow, at: datetime) -> None:
    capture(session, row.tenant_id, origin="notice", entity="appointment", entity_id=row.appointment_id, occurred_at=at,
            payload={
                "appointment_id": row.appointment_id, "kind": row.kind, "change_seq": row.change_seq,
                "delivery_status": row.delivery_status, "command": "notify",
            })
