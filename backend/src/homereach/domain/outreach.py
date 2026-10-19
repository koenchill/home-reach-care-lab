"""Outreach contact rules (doc section 7, gap #13): channel consent/opt-out (TCPA for calls/texts), quiet hours in the
patient's timezone, maximum attempts, preferred language, and suppressions across every channel and staff member."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .errors import DomainError, ProblemCode

CONSENT_REQUIRED_CHANNELS = {"sms", "call"}
ALL_CHANNELS = {"sms", "call", "email", "mail"}


@dataclass(frozen=True)
class ChannelConsent:
    channel: str
    consented: bool
    opted_out_at: datetime | None = None


@dataclass(frozen=True)
class Suppression:
    scope: str  # "all" or a channel name
    reason: str
    since: datetime


@dataclass(frozen=True)
class ContactPolicy:
    quiet_start: time = time(21, 0)
    quiet_end: time = time(8, 0)
    max_attempts: int = 3
    attempt_window: timedelta = timedelta(days=7)


@dataclass(frozen=True)
class OutreachDecision:
    allowed: bool
    code: ProblemCode | None = None
    reason: str = ""
    next_allowed_at: datetime | None = None

    def raise_if_blocked(self) -> None:
        if not self.allowed:
            assert self.code is not None
            raise DomainError(self.code, self.reason or self.code.value)


def _in_quiet_hours(local: datetime, policy: ContactPolicy) -> bool:
    t = local.time()
    if policy.quiet_start > policy.quiet_end:  # wraps midnight
        return t >= policy.quiet_start or t < policy.quiet_end
    return policy.quiet_start <= t < policy.quiet_end


def _next_open(local: datetime, policy: ContactPolicy) -> datetime:
    day = local.date()
    if local.time() >= policy.quiet_start and policy.quiet_start > policy.quiet_end:
        day = day + timedelta(days=1)
    return datetime.combine(day, policy.quiet_end, tzinfo=local.tzinfo)


def check_outreach(
    *,
    channel: str,
    now: datetime,
    patient_tz: str,
    consents: Iterable[ChannelConsent],
    suppressions: Iterable[Suppression],
    prior_attempts: Iterable[datetime],
    message_language: str,
    patient_language: str,
    policy: ContactPolicy = ContactPolicy(),
) -> OutreachDecision:
    if channel not in ALL_CHANNELS:
        return OutreachDecision(False, ProblemCode.VALIDATION_ERROR, f"unknown channel {channel}")
    for s in suppressions:
        if s.scope in ("all", channel):
            return OutreachDecision(False, ProblemCode.CONTACT_SUPPRESSED, f"suppressed ({s.scope})")
    consent = next((c for c in consents if c.channel == channel), None)
    if consent is not None and (consent.opted_out_at is not None or not consent.consented):
        if channel in CONSENT_REQUIRED_CHANNELS or consent.opted_out_at is not None:
            return OutreachDecision(False, ProblemCode.CONTACT_SUPPRESSED, "channel opt-out")
    if channel in CONSENT_REQUIRED_CHANNELS and (consent is None or not consent.consented):
        return OutreachDecision(False, ProblemCode.CONSENT_MISSING, "no recorded consent for this channel")
    if message_language != patient_language:
        return OutreachDecision(
            False, ProblemCode.VALIDATION_ERROR, "message language differs from patient's preferred language"
        )
    recent = [a for a in prior_attempts if now - a <= policy.attempt_window]
    if len(recent) >= policy.max_attempts:
        return OutreachDecision(False, ProblemCode.MAX_ATTEMPTS, "maximum attempts reached")
    local = now.astimezone(ZoneInfo(patient_tz))
    if channel in {"sms", "call"} and _in_quiet_hours(local, policy):
        return OutreachDecision(
            False, ProblemCode.QUIET_HOURS, "quiet hours in the patient's timezone", _next_open(local, policy)
        )
    return OutreachDecision(True)
