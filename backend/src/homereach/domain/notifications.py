"""Closed-loop appointment communication (doc section 7, gap #39).

source_confirmed_at, patient_notified_at, delivery status and acknowledgement are DISTINCT facts. A sent or
delivered message is not acknowledgement. Failed/suppressed delivery creates an owned manual task; a reschedule or
cancellation creates a NEW notice event (idempotent per appointment change).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from .errors import DomainError, ProblemCode

DELIVERY_STATES = ("not_sent", "sent", "delivered", "failed", "suppressed")


@dataclass
class NoticeEvent:
    appointment_id: str
    change_seq: int  # increments on confirm / reschedule / cancel
    kind: str  # confirmation | reschedule | cancellation
    source_confirmed_at: datetime | None = None
    patient_notified_at: datetime | None = None
    delivery_status: str = "not_sent"
    acknowledged_at: datetime | None = None
    acknowledged_via: str | None = None
    manual_task: str | None = None
    superseded_by: int | None = None

    @property
    def idempotency_key(self) -> str:
        return f"notice:{self.appointment_id}:{self.change_seq}"

    @property
    def acknowledged(self) -> bool:
        return self.acknowledged_at is not None


@dataclass
class NoticeBook:
    notices: dict[tuple[str, int], NoticeEvent] = field(default_factory=dict)

    def open_notice(
        self, appointment_id: str, change_seq: int, kind: str, source_confirmed_at: datetime
    ) -> NoticeEvent:
        key = (appointment_id, change_seq)
        if key in self.notices:  # idempotent outbox: same change -> same notice
            return self.notices[key]
        if kind in ("reschedule", "cancellation"):
            for (aid, seq), n in self.notices.items():
                if aid == appointment_id and seq < change_seq and n.superseded_by is None:
                    n.superseded_by = change_seq
        n = NoticeEvent(appointment_id, change_seq, kind, source_confirmed_at=source_confirmed_at)
        self.notices[key] = n
        return n

    @staticmethod
    def record_delivery(n: NoticeEvent, status: str, at: datetime, owner: str = "scheduler_queue") -> NoticeEvent:
        if status not in DELIVERY_STATES:
            raise DomainError(ProblemCode.VALIDATION_ERROR, "unknown delivery status")
        n.delivery_status = status
        if status in ("sent", "delivered") and n.patient_notified_at is None:
            n.patient_notified_at = at
        if status in ("failed", "suppressed") and n.manual_task is None:
            n.manual_task = f"manual_contact:{owner}"
        return n

    @staticmethod
    def acknowledge(n: NoticeEvent, at: datetime, via: str) -> NoticeEvent:
        if n.delivery_status not in ("sent", "delivered") and via != "manual_contact":
            raise DomainError(ProblemCode.ILLEGAL_TRANSITION, "cannot acknowledge an undelivered notice")
        n.acknowledged_at, n.acknowledged_via = at, via
        return n
