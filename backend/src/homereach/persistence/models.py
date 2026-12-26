"""SQLAlchemy models. Every business table carries tenant_id, version and event/ingestion times (doc section 8).

Direct identifiers never live here: `patient_ref` is a pseudonymous key into a separate access-controlled
patient-reference boundary. Fixtures are fictional.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    TypeDecorator,
    false,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class UtcDateTime(TypeDecorator):
    """Always timezone-aware UTC, including on SQLite (which drops tzinfo)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime rejected; use offset-aware timestamps")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Base(DeclarativeBase):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


class Tenant(Base):
    __tablename__ = "tenant"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    initialized_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class SystemState(Base):
    """Deployment-wide integer state (not tenant data, so no row-level security). The recovery epoch, and the result of the audit chain's
    full verification pass (`audit.fullpass`: two keys, the last record verified and the first bad record or 0, each stamped with when
    the job finished), and the latest retention run per tenant (`retention.outcome`: 1 finished, 0 refused or failed)."""

    __tablename__ = "system_state"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    updated_by: Mapped[str] = mapped_column(String(64), default="")


class SessionRevocation(Base):
    """A session or access token that must be refused, or a logout token already accepted.

    Deployment-wide, not tenant data: the provider names a session (`sid`) or a subject (`sub`), and staff sign-out names
    one access token (`tok`), not one of our tenants, so there is no tenant column and no row-level security (the same
    choice as `system_state`). `jti` rows exist only so a logout token cannot be accepted twice; they are not sessions.
    A row is ignored after `expires_at`. An access token cannot outlive the configured maximum, so a row does not need to
    outlive that.
    """

    __tablename__ = "session_revocation"
    kind: Mapped[str] = mapped_column(String(8), primary_key=True)  # sid, sub, tok or jti
    value: Mapped[str] = mapped_column(String(256), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)


class Referral(Base):
    __tablename__ = "referral"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenant.id"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    source_system: Mapped[str] = mapped_column(String(64), default="synthetic")
    source_ref: Mapped[str] = mapped_column(String(128))
    source_version: Mapped[int] = mapped_column(Integer, default=1)
    patient_ref: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(32), default="received")
    state_entered_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    service: Mapped[str] = mapped_column(String(64))
    service_priority: Mapped[int] = mapped_column(Integer, default=3)  # assigned by source/clinician, never a model
    region: Mapped[str] = mapped_column(String(32))
    patient_state: Mapped[str] = mapped_column(String(2), default="NY")
    patient_tz: Mapped[str] = mapped_column(String(64), default="America/New_York")
    patient_location: Mapped[str] = mapped_column(String(64), default="loc")
    language: Mapped[str] = mapped_column(String(8), default="en")
    interpreter_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=60)
    requires_authorization: Mapped[bool] = mapped_column(Boolean, default=False)
    patient_windows: Mapped[list] = mapped_column(JSON, default=list)  # [[start_iso, end_iso], ...]
    equipment: Mapped[list] = mapped_column(JSON, default=list)
    assigned_to: Mapped[list] = mapped_column(JSON, default=list)  # care-team subjects
    sensitivity: Mapped[str] = mapped_column(String(24), default="standard")
    hold_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    received_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    ingested_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)

    __table_args__ = (
        Index("ix_referral_tenant_state_prio", "tenant_id", "state", "service_priority", "received_at"),
        Index("uq_referral_source", "tenant_id", "source_system", "source_ref", unique=True),
    )
    # Every UPDATE names the version it read, so a second writer gets StaleDataError (409) and cannot overwrite the first.
    # The service code sets the new number itself.
    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}


class Verification(Base):
    __tablename__ = "verification"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    referral_id: Mapped[str] = mapped_column(ForeignKey("referral.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    verified_at: Mapped[datetime] = mapped_column(UtcDateTime)
    effective_from: Mapped[datetime] = mapped_column(UtcDateTime)
    expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    source_ref: Mapped[str] = mapped_column(String(128))
    verified_by: Mapped[str] = mapped_column(String(64))
    rationale: Mapped[str] = mapped_column(String(500))


class Clinician(Base):
    __tablename__ = "clinician"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    user_subject: Mapped[str] = mapped_column(String(64))
    tz: Mapped[str] = mapped_column(String(64), default="America/New_York")
    languages: Mapped[list] = mapped_column(JSON, default=list)
    service_areas: Mapped[list] = mapped_column(JSON, default=list)
    scope: Mapped[list] = mapped_column(JSON, default=list)
    license_state: Mapped[str] = mapped_column(String(2))
    license_ref: Mapped[str] = mapped_column(String(64))
    license_expires: Mapped[date] = mapped_column(Date)
    license_verified: Mapped[date] = mapped_column(Date)
    shifts: Mapped[list] = mapped_column(JSON, default=list)  # [[start_iso, end_iso]]
    home_base: Mapped[str] = mapped_column(String(64), default="depot")


class ResourcePool(Base):
    __tablename__ = "resource_pool"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # interpreter | equipment
    capacity: Mapped[int] = mapped_column(Integer)


class Appointment(Base):
    __tablename__ = "appointment"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    referral_id: Mapped[str] = mapped_column(ForeignKey("referral.id"), index=True)
    clinician_id: Mapped[str] = mapped_column(ForeignKey("clinician.id"), index=True)
    start: Mapped[datetime] = mapped_column(UtcDateTime)
    end: Mapped[datetime] = mapped_column(UtcDateTime)
    tz: Mapped[str] = mapped_column(String(64), default="America/New_York")
    state: Mapped[str] = mapped_column(String(32), default="reservation_pending")
    version: Mapped[int] = mapped_column(Integer, default=1)
    referral_version_at_booking: Mapped[int] = mapped_column(Integer)
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    source_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    interpreter_pool: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    change_seq: Mapped[int] = mapped_column(Integer, default=1)
    travel_version: Mapped[str] = mapped_column(String(32), default="fixed-buffer-v1")
    # Minutes the scheduler used for this visit. Null only on rows booked before migration 0016.
    travel_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Set by a check-in, cleared by a check-out, untouched by any other change of state. The lone-worker alert is based on this.
    clinician_on_site: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # The visit was cancelled or replaced here and the source may still hold the booking, so its time is not free yet.
    awaiting_source_release: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)

    __table_args__ = (Index("ix_appt_clinician_time", "tenant_id", "clinician_id", "start", "end"),)
    __mapper_args__ = {"version_id_col": version, "version_id_generator": False}  # as on Referral


ACTIVE_APPT_STATES = (
    "reservation_pending", "source_confirmed", "checked_in", "documentation_pending", "unresolved",
)


class CapacityDay(Base):
    """Per clinician-day row used as an optimistic/pessimistic lock for booking (not one workspace-wide revision)."""

    __tablename__ = "capacity_day"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    clinician_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, default=0)


class StateEventRow(Base):
    """Append-only state history (no update/delete path in the repository layer)."""

    __tablename__ = "state_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    machine: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    from_state: Mapped[str | None] = mapped_column(String(32), nullable=True)
    to_state: Mapped[str] = mapped_column(String(32))
    command: Mapped[str] = mapped_column(String(48))
    actor: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(UtcDateTime)
    rationale: Mapped[str] = mapped_column(String(500))
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    amends: Mapped[int | None] = mapped_column(Integer, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), default="")
    __table_args__ = (Index("uq_state_event_seq", "tenant_id", "machine", "entity_id", "seq", unique=True),)


class OutboxEvent(Base):
    __tablename__ = "outbox_event"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    topic: Mapped[str] = mapped_column(String(64))
    idempotency_key: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)  # ids and versions only; no clinical text
    correlation_id: Mapped[str] = mapped_column(String(64))
    causation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|processing|done|dead
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    __table_args__ = (
        Index("uq_outbox_key", "tenant_id", "idempotency_key", unique=True),
        Index("ix_outbox_ready", "status", "available_at"),
    )


class IdempotencyReceipt(Base):
    __tablename__ = "idempotency_receipt"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject: Mapped[str] = mapped_column(String(64), primary_key=True)
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int] = mapped_column(Integer)
    response: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)


class AuditEventRow(Base):
    __tablename__ = "audit_event"
    __table_args__ = (Index("ix_audit_event_tenant_kind_actor", "tenant", "kind", "actor"),)
    seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[str] = mapped_column(String(40))
    kind: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(64))
    tenant: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(64))
    object: Mapped[str | None] = mapped_column("object", String(128), nullable=True)
    purpose: Mapped[str] = mapped_column(String(48))
    result: Mapped[str] = mapped_column(String(96))
    correlation_id: Mapped[str] = mapped_column(String(64), index=True)
    causation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))
    key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # which ring key sealed the record (ID-2)


class AccessDisclosureLog(Base):
    __tablename__ = "access_disclosure_log"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    patient_ref: Mapped[str] = mapped_column(String(64), index=True)
    disclosed_to: Mapped[str] = mapped_column(String(128))
    purpose: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    by: Mapped[str] = mapped_column(String(64))


class ScoreDisplayLog(Base):
    """Which user saw which score and model version (doc section 8 gap fill)."""

    __tablename__ = "score_display_log"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    score_id: Mapped[str] = mapped_column(String(64), index=True)
    referral_id: Mapped[str] = mapped_column(String(64), index=True)
    viewer: Mapped[str] = mapped_column(String(64))
    model_version: Mapped[str] = mapped_column(String(64))
    shown_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    used_for_action: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str] = mapped_column(Text, default="")


class PatientIdentity(Base):
    """Opaque source-issued tokens only (no names, DOB, SSN). A patient may hold several alias rows after a reviewed link."""

    __tablename__ = "patient_identity"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    patient_ref: Mapped[str] = mapped_column(String(64), index=True)
    identifier_token: Mapped[str] = mapped_column(String(128))
    demographic_token: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    __table_args__ = (
        Index("uq_identity_identifier", "tenant_id", "identifier_token", unique=True),
        Index("ix_identity_demographic", "tenant_id", "demographic_token"),
    )


class InboundEvent(Base):
    """Append-only record of everything received from a source system, including quarantined and superseded events.
    Quarantined events keep only a payload hash and the offending key names (never the payload)."""

    __tablename__ = "inbound_event"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    source_system: Mapped[str] = mapped_column(String(64))
    source_ref: Mapped[str] = mapped_column(String(128))
    source_version: Mapped[int] = mapped_column(Integer)
    event_type: Mapped[str] = mapped_column(String(48))
    payload_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)  # normalized, minimum-necessary fields only
    status: Mapped[str] = mapped_column(String(16))  # applied|superseded|duplicate|quarantined|pending_identity
    reason: Mapped[str] = mapped_column(String(300), default="")
    cursor: Mapped[str] = mapped_column(String(128), default="")
    received_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    __table_args__ = (
        Index("ix_inbound_ref", "tenant_id", "source_system", "source_ref", "source_version"),
        Index("ix_inbound_status", "tenant_id", "status"),
    )


class IngestCursor(Base):
    __tablename__ = "ingest_cursor"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_system: Mapped[str] = mapped_column(String(64), primary_key=True)
    cursor: Mapped[str] = mapped_column(String(128), default="")
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)


class IdentityReview(Base):
    """Possible duplicate or conflicting identity. Never auto-merged: a human decides link vs distinct."""

    __tablename__ = "identity_review"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    referral_id: Mapped[str] = mapped_column(ForeignKey("referral.id"), index=True)
    candidate_patient_ref: Mapped[str] = mapped_column(String(64))
    identifier_token: Mapped[str] = mapped_column(String(128))
    demographic_token: Mapped[str] = mapped_column(String(128))
    reason: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|linked|distinct
    decided_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    rationale: Mapped[str] = mapped_column(String(500), default="")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)


class ReconciliationFinding(Base):
    """Evidence gathered by the reconcile worker about an `unresolved` appointment. A human owner resolves it."""

    __tablename__ = "reconciliation_finding"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    appointment_id: Mapped[str] = mapped_column(ForeignKey("appointment.id"), index=True)
    kind: Mapped[str] = mapped_column(String(24))  # remote_found|remote_absent|still_unknown
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)


class LegalHold(Base):
    """A hold that blocks purging. Scope is the whole tenant, one patient (`patient_ref`) or one referral. The matter reference is
    an opaque case/ticket id (no free text, no identifiers). Holds are never deleted; they are released with a reference."""

    __tablename__ = "legal_hold"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    scope_kind: Mapped[str] = mapped_column(String(16))  # tenant | patient | referral
    scope_ref: Mapped[str] = mapped_column(String(64), default="*")
    matter_ref: Mapped[str] = mapped_column(String(64))
    placed_by: Mapped[str] = mapped_column(String(64))
    placed_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    released_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    released_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    release_ref: Mapped[str | None] = mapped_column(String(64), nullable=True)
    __table_args__ = (Index("ix_legal_hold_scope", "tenant_id", "scope_kind", "scope_ref"),)


class ScoreInstance(Base):
    """One immutable support-planning score. Inputs, probability and bindings never change after creation; only the
    lifecycle fields (`status`, `invalidated_*`) may be written, and only to invalidate. A score is bound to one referral
    source version, one appointment, its planned start, a feature cutoff, a feature version and a model version."""

    __tablename__ = "score_instance"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    referral_id: Mapped[str] = mapped_column(ForeignKey("referral.id"), index=True)
    referral_version: Mapped[int] = mapped_column(Integer)
    source_version: Mapped[int] = mapped_column(Integer)
    appointment_id: Mapped[str] = mapped_column(ForeignKey("appointment.id"), index=True)
    planned_start: Mapped[datetime] = mapped_column(UtcDateTime)
    cutoff: Mapped[datetime] = mapped_column(UtcDateTime)
    feature_version: Mapped[str] = mapped_column(String(48))
    model_version: Mapped[str] = mapped_column(String(64))
    model_digest: Mapped[str] = mapped_column(String(64))
    intended_use: Mapped[str] = mapped_column(String(300))
    features: Mapped[dict] = mapped_column(JSON, default=dict)
    probability: Mapped[float] = mapped_column()
    above_operating_point: Mapped[bool] = mapped_column(Boolean, default=False)
    computed_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    status: Mapped[str] = mapped_column(String(16), default="active")  # active | invalidated
    invalidated_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    invalidated_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    requested_by: Mapped[str] = mapped_column(String(64))


class ExperimentDef(Base):
    """A randomized support-intervention study. Starting one requires a recorded governance approval reference (human gate)."""

    __tablename__ = "experiment_def"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(160))
    status: Mapped[str] = mapped_column(String(16), default="draft")  # draft | running | stopped
    arms: Mapped[list] = mapped_column(JSON, default=list)
    holdout_fraction: Mapped[float] = mapped_column()
    salt: Mapped[str] = mapped_column(String(64))
    primary_metric: Mapped[str] = mapped_column(String(160))
    baseline_rate: Mapped[float] = mapped_column()
    min_detectable_effect: Mapped[float] = mapped_column()
    alpha: Mapped[float] = mapped_column()
    power: Mapped[float] = mapped_column()
    required_per_arm: Mapped[int] = mapped_column(Integer)
    approval_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class ExperimentAssignment(Base):
    """Deterministic arm assignment (salted hash of the unit), recorded once and never reassigned."""

    __tablename__ = "experiment_assignment"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiment_def.id"), index=True)
    unit_id: Mapped[str] = mapped_column(String(64))  # referral id
    arm: Mapped[str] = mapped_column(String(32))
    bucket: Mapped[int] = mapped_column(Integer)
    assigned_at: Mapped[datetime] = mapped_column(UtcDateTime, default=_now)
    __table_args__ = (Index("uq_assignment_unit", "experiment_id", "unit_id", unique=True),)


class InterventionLog(Base):
    __tablename__ = "intervention_log"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    experiment_id: Mapped[str] = mapped_column(ForeignKey("experiment_def.id"), index=True)
    unit_id: Mapped[str] = mapped_column(String(64), index=True)
    arm: Mapped[str] = mapped_column(String(32))
    intervention: Mapped[str] = mapped_column(String(48))
    delivered_by: Mapped[str] = mapped_column(String(64))
    delivered_at: Mapped[datetime] = mapped_column(UtcDateTime)
    score_informed: Mapped[bool] = mapped_column(Boolean, default=False)  # derived server-side from the display log


class AccessSubject(Base):
    """Everyone who has used this tenant, with the roles the identity provider asserted the last time we saw them (ID-4).
    The identity provider owns identities and roles; this is the application's own register of what it observed, plus a local
    deny switch (`suspended`). A subject can be suspended before it has ever been seen (offboarding)."""

    __tablename__ = "access_subject"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject: Mapped[str] = mapped_column(String(64), primary_key=True)
    roles: Mapped[list] = mapped_column(JSON, default=list)
    first_seen_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    suspended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    suspended_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    suspend_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # Restoring needs two administrators: one asks, a different one approves (ID-4). Both are empty when nothing is waiting.
    restore_requested_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    restore_requested_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # A suspension takes effect at once; a person in the other access role must then confirm it (dual control). `suspended_by_roles`
    # is the suspender's access-administrator roles at that moment, which decides who counts as the other role. All three are empty on
    # a row suspended before dual control existed, which then reads as unconfirmed.
    suspended_by_roles: Mapped[list | None] = mapped_column(JSON, nullable=True)
    suspend_confirmed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    suspend_confirmed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class AccessGrant(Base):
    """One break-glass (emergency access) grant: time-boxed, with a stated reason, and reviewed afterwards by someone else."""

    __tablename__ = "access_grant"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    subject: Mapped[str] = mapped_column(String(64))
    roles: Mapped[list] = mapped_column(JSON, default=list)  # the roles the subject held when it asked
    reason: Mapped[str] = mapped_column(String(300))
    granted_at: Mapped[datetime] = mapped_column(UtcDateTime)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)  # set when ended early
    ended_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    use_count: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    granted_audit_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)  # the audit chain record of the grant itself
    review_due_at: Mapped[datetime] = mapped_column(UtcDateTime)
    reviewed_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    review_outcome: Mapped[str | None] = mapped_column(String(16), nullable=True)  # appropriate | inappropriate
    review_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    reviewed_audit_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    __table_args__ = (Index("ix_access_grant_subject", "tenant_id", "subject", "expires_at"),)


class AccessAttestation(Base):
    """A periodic sign-off that the access review report was read. Records what was reviewed, by whom and a digest of it.

    Dual control: a row made with `countersign_required` counts only once a person in the other access role has countersigned it
    (each signs the digest of the report they read). Rows from before dual control have it false and count as they always did."""

    __tablename__ = "access_attestation"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    attested_by: Mapped[str] = mapped_column(String(64))
    attested_at: Mapped[datetime] = mapped_column(UtcDateTime)
    report_digest: Mapped[str] = mapped_column(String(64))
    counts: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(String(300), default="")
    audit_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    countersign_required: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    attested_by_roles: Mapped[list | None] = mapped_column(JSON, nullable=True)  # the first signer's access roles when signing
    countersigned_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    countersigned_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    countersigned_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)  # the report the second person read
    countersign_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    countersign_audit_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    withdrawn_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class RateWindow(Base):
    """Request counts for the shared rate limiter (OPS-4): one row per user, bucket and minute, counting requests let through.
    Rows hold identifiers and a number, nothing else. Rows older than the previous minute are removed as new ones are made."""

    __tablename__ = "rate_window"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject: Mapped[str] = mapped_column(String(64), primary_key=True)
    bucket: Mapped[str] = mapped_column(String(32), primary_key=True)
    slot: Mapped[int] = mapped_column(Integer, primary_key=True)  # whole minutes since the epoch
    hits: Mapped[int] = mapped_column(Integer, default=0)


class SafetyAlertRow(Base):
    """A missed-check-out (lone worker) alert that survives restarts (`domain.safety`, `persistence.safety`). One per appointment.
    Holds only what a responder needs to start the welfare-check procedure: opaque ids, times and the opaque location reference given
    at check-in. No patient name, address or phone number, and no free text except the outcome note a person writes on closing."""

    __tablename__ = "safety_alert"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    appointment_id: Mapped[str] = mapped_column(String(64))
    clinician_id: Mapped[str] = mapped_column(String(64))
    planned_end: Mapped[datetime] = mapped_column(UtcDateTime)
    last_known_location_ref: Mapped[str] = mapped_column(String(128), default="")
    raised_at: Mapped[datetime] = mapped_column(UtcDateTime)
    primary_role: Mapped[str] = mapped_column(String(48))
    backup_role: Mapped[str] = mapped_column(String(48))
    welfare_check_route: Mapped[str] = mapped_column(String(64))
    acknowledged_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    disposition: Mapped[str | None] = mapped_column(String(32), nullable=True)
    disposition_note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    disposition_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    raised_audit_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (Index("uq_safety_alert_appointment", "tenant_id", "appointment_id", unique=True),)


class EvidenceRecord(Base):
    """Versioned, hashed evidence for one subject (an appointment or a referral). Append-only: a new fact is a new version
    whose hash covers the previous hash, so a gap or an edit is visible. The body is identifiers and codes, never a note."""

    __tablename__ = "evidence_record"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    subject_type: Mapped[str] = mapped_column(String(32))
    subject_id: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    body: Mapped[dict] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    prev_hash: Mapped[str] = mapped_column(String(64), default="")
    recorded_at: Mapped[datetime] = mapped_column(UtcDateTime)
    actor: Mapped[str] = mapped_column(String(64))
    __table_args__ = (Index("uq_evidence_version", "tenant_id", "subject_type", "subject_id", "version", unique=True),)


class ChangeFeed(Base):
    """Append-only capture of a state change, an evidence version or a notice. This is the feed, not the analytical store:
    a row here is unpublished until a copy exists in `analytical_fact`."""

    __tablename__ = "change_feed"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    origin: Mapped[str] = mapped_column(String(16))  # state | evidence | notice
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime)
    payload: Mapped[dict] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    __table_args__ = (Index("uq_change_feed_seq", "tenant_id", "seq", unique=True),)


class AnalyticalFact(Base):
    """Governed analytical store. One immutable row per published change. Training reads an export of this table and does not
    read the scheduling tables. The payload is the same allowlist as the feed, plus identifiers the publisher copied across
    (patient and referral) so a dataset can be built without going back to those tables."""

    __tablename__ = "analytical_fact"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # the change_feed id; publishing twice is a no-op
    tenant_id: Mapped[str] = mapped_column(String(64), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    origin: Mapped[str] = mapped_column(String(16))
    entity: Mapped[str] = mapped_column(String(32))
    entity_id: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime)
    payload: Mapped[dict] = mapped_column(JSON)
    content_hash: Mapped[str] = mapped_column(String(64))
    published_at: Mapped[datetime] = mapped_column(UtcDateTime)
    __table_args__ = (Index("uq_analytical_seq", "tenant_id", "seq", unique=True),)


class NoticeRow(Base):
    """One closed-loop notice per appointment change. Delivery and acknowledgement are separate columns: a delivered row has
    no acknowledgement until a person or a reply records one."""

    __tablename__ = "notice"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    appointment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    change_seq: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(24))
    source_confirmed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    patient_notified_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    delivery_status: Mapped[str] = mapped_column(String(16), default="not_sent")
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    acknowledged_via: Mapped[str | None] = mapped_column(String(32), nullable=True)
    manual_task: Mapped[str | None] = mapped_column(String(64), nullable=True)
    superseded_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class OutcomeRecord(Base):
    """The reconciled outcome of one appointment. Missing means open: unknown is not a negative label.
    A score does not write this row. The cause stays on the state event, not in the analytical store."""

    __tablename__ = "outcome_record"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    appointment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(40))
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime)


class OfflineEvent(Base):
    """One event accepted from a clinician's device. The key is the id the device gave it, so an event sent twice is stored and applied
    once. `note` is the visit note's text; it is kept here only, never in the state history, the audit chain or the change feed."""

    __tablename__ = "offline_event"
    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    device_id: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(16))
    appointment_id: Mapped[str] = mapped_column(String(64))
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime)  # the device's own time
    recorded_at: Mapped[datetime] = mapped_column(UtcDateTime)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    __table_args__ = (Index("ix_offline_event_appointment", "tenant_id", "appointment_id", "occurred_at"),)


TENANT_TABLES = (
    "referral", "verification", "clinician", "resource_pool", "appointment", "capacity_day", "state_event",
    "outbox_event", "idempotency_receipt", "access_disclosure_log", "score_display_log",
    "patient_identity", "inbound_event", "ingest_cursor", "identity_review", "reconciliation_finding",
    "score_instance", "experiment_def", "experiment_assignment", "intervention_log", "legal_hold",
    "access_subject", "access_grant", "access_attestation", "rate_window",
    "safety_alert",
    "evidence_record", "change_feed", "analytical_fact", "notice",
    "outcome_record", "offline_event",
)
