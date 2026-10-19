from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from homereach.domain.errors import DomainError, ProblemCode
from homereach.domain.notifications import NoticeBook
from homereach.domain.outreach import ChannelConsent, Suppression, check_outreach
from homereach.domain.safety import CheckEvent, check_missed_checkout

NY = "America/New_York"


def utc(*a):
    return datetime(*a, tzinfo=UTC)


def decide(channel="sms", now=utc(2026, 10, 20, 16), tz=NY, consents=None, supp=(), attempts=(), ml="en", pl="en"):
    consents = [ChannelConsent("sms", True), ChannelConsent("call", True), ChannelConsent("email", True)] if consents is None else consents
    return check_outreach(channel=channel, now=now, patient_tz=tz, consents=consents, suppressions=supp,
                          prior_attempts=attempts, message_language=ml, patient_language=pl)


def test_allowed_in_daytime():
    assert decide().allowed  # 12:00 in New York


def test_quiet_hours_use_patient_timezone():
    # 02:00 UTC is 22:00 in New York (quiet) but 19:00 in Los Angeles (allowed)
    now = utc(2026, 10, 21, 2)
    d = decide(now=now, tz=NY)
    assert not d.allowed and d.code is ProblemCode.QUIET_HOURS and d.next_allowed_at.hour == 8
    assert decide(now=now, tz="America/Los_Angeles").allowed


def test_opt_out_blocks_every_channel_and_consent_required_for_sms():
    assert decide(supp=[Suppression("all", "do_not_contact", utc(2026, 1, 1))]).code is ProblemCode.CONTACT_SUPPRESSED
    assert decide(channel="email", supp=[Suppression("all", "x", utc(2026, 1, 1))]).code is ProblemCode.CONTACT_SUPPRESSED
    assert decide(consents=[]).code is ProblemCode.CONSENT_MISSING
    out = [ChannelConsent("sms", True, opted_out_at=utc(2026, 5, 1))]
    assert decide(consents=out).code is ProblemCode.CONTACT_SUPPRESSED
    assert decide(channel="call", consents=out + [ChannelConsent("call", True)]).allowed


def test_max_attempts_and_language():
    attempts = [utc(2026, 10, 18), utc(2026, 10, 19), utc(2026, 10, 19, 5)]
    assert decide(attempts=attempts).code is ProblemCode.MAX_ATTEMPTS
    assert decide(attempts=[utc(2026, 9, 1)] * 5).allowed  # outside attempt window
    assert not decide(ml="en", pl="es").allowed


def test_blocked_decision_raises_with_code():
    with pytest.raises(DomainError) as e:
        decide(consents=[]).raise_if_blocked()
    assert e.value.code is ProblemCode.CONSENT_MISSING


# ---- notifications -------------------------------------------------------------------------------
def test_delivery_is_not_acknowledgement_and_failure_creates_manual_task():
    book = NoticeBook()
    n = book.open_notice("A1", 1, "confirmation", utc(2026, 10, 20))
    assert book.open_notice("A1", 1, "confirmation", utc(2026, 10, 20)) is n  # idempotent
    NoticeBook.record_delivery(n, "delivered", utc(2026, 10, 20, 1))
    assert n.patient_notified_at and not n.acknowledged
    with pytest.raises(DomainError):
        NoticeBook.acknowledge(book.open_notice("A2", 1, "confirmation", utc(2026, 10, 20)), utc(2026, 10, 20), "reply")
    NoticeBook.acknowledge(n, utc(2026, 10, 20, 2), "reply")
    assert n.acknowledged

    failed = book.open_notice("A3", 1, "confirmation", utc(2026, 10, 20))
    NoticeBook.record_delivery(failed, "failed", utc(2026, 10, 20))
    assert failed.manual_task and failed.patient_notified_at is None


def test_reschedule_creates_new_notice_and_supersedes_old():
    book = NoticeBook()
    first = book.open_notice("A1", 1, "confirmation", utc(2026, 10, 20))
    second = book.open_notice("A1", 2, "reschedule", utc(2026, 10, 21))
    assert second is not first and first.superseded_by == 2
    assert second.idempotency_key != first.idempotency_key


# ---- lone worker -----------------------------------------------------------------------------------
PLANNED_END = utc(2026, 10, 20, 15)


def _alert(events, now):
    return check_missed_checkout("A1", "C1", PLANNED_END, events, now, "sup1", "sup2")


def test_missed_checkout_alerts_after_grace():
    ci = CheckEvent("A1", "check_in", utc(2026, 10, 20, 14), True)
    assert _alert([ci], PLANNED_END + timedelta(minutes=10)) is None
    a = _alert([ci], PLANNED_END + timedelta(minutes=16))
    assert a is not None and a.primary == "sup1"


def test_offline_checkout_does_not_suppress_alert_until_server_verified():
    ci = CheckEvent("A1", "check_in", utc(2026, 10, 20, 14), True)
    queued = CheckEvent("A1", "check_out", utc(2026, 10, 20, 14, 50), False, "offline_queue")
    now = PLANNED_END + timedelta(minutes=30)
    assert _alert([ci, queued], now) is not None
    verified = CheckEvent("A1", "check_out", utc(2026, 10, 20, 14, 50), True, "offline_queue")
    assert _alert([ci, verified], now) is None


def test_escalation_ack_and_immutable_disposition():
    ci = CheckEvent("A1", "check_in", utc(2026, 10, 20, 14), True)
    a = _alert([ci], PLANNED_END + timedelta(hours=1))
    t0 = a.raised_at
    assert a.level(t0 + timedelta(minutes=5)) == "primary"
    assert a.level(t0 + timedelta(minutes=15)) == "backup"
    assert a.level(t0 + timedelta(minutes=30)) == "welfare_check"
    a.acknowledge("sup1", t0 + timedelta(minutes=3))
    assert a.level(t0 + timedelta(minutes=30)) == "acknowledged"
    a.close("clinician safe, phone died", "sup1", t0 + timedelta(minutes=40))
    with pytest.raises(DomainError):
        a.close("changed", "sup1", t0 + timedelta(minutes=50))
    with pytest.raises(DomainError):
        a.acknowledge("sup2", t0)


def test_no_alert_if_never_checked_in():
    assert _alert([], PLANNED_END + timedelta(hours=2)) is None
