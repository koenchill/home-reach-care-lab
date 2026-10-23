"""Stable problem codes shared by the domain, API and workers (doc section 6/9: reject with stable codes)."""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ProblemCode(StrEnum):
    ILLEGAL_TRANSITION = "illegal_transition"
    MISSING_EVIDENCE = "missing_evidence"
    ACTOR_NOT_ALLOWED = "actor_not_allowed"
    VERSION_CONFLICT = "version_conflict"
    REVISION_CONFLICT = "revision_conflict"
    STALE_EVENT = "stale_event"
    VERSION_GAP = "version_gap"
    SLOT_INFEASIBLE = "slot_infeasible"
    CAPACITY_UNAVAILABLE = "capacity_unavailable"
    REFERRAL_NOT_READY = "referral_not_ready"
    VERIFICATION_EXPIRED = "verification_expired"
    CREDENTIAL_INVALID = "credential_invalid"
    AUTHORIZATION_DENIED = "authorization_denied"
    TENANT_MISMATCH = "tenant_mismatch"
    IDEMPOTENCY_KEY_REUSE = "idempotency_key_reuse"
    RATE_LIMITED = "rate_limited"
    UPLOAD_REJECTED = "upload_rejected"
    PHI_FIELD_REJECTED = "phi_field_rejected"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
    VALIDATION_ERROR = "validation_error"
    NOT_FOUND = "not_found"
    AUTHENTICATION_REQUIRED = "authentication_required"
    ORIGIN_REJECTED = "origin_rejected"
    STORAGE_UNAVAILABLE = "storage_unavailable"
    OFFLINE_ACTION_NOT_ALLOWED = "offline_action_not_allowed"
    LEASE_EXPIRED = "lease_expired"
    SCORE_EXPIRED = "score_expired"
    SCORE_UNAVAILABLE = "score_unavailable"
    SCORE_NOT_PERMITTED = "score_not_permitted"
    CONSENT_MISSING = "consent_missing"
    CONTACT_SUPPRESSED = "contact_suppressed"
    QUIET_HOURS = "quiet_hours"
    MAX_ATTEMPTS = "max_attempts"
    AUTHORITY_INVALID = "authority_invalid"
    CLINICAL_HOLD_ACTIVE = "clinical_hold_active"
    SOURCE_UNAVAILABLE = "source_unavailable"
    ENDPOINT_RETIRED = "endpoint_retired"
    SERVER_BUSY = "server_busy"


HTTP_STATUS: dict[ProblemCode, int] = {
    ProblemCode.ILLEGAL_TRANSITION: 409,
    ProblemCode.MISSING_EVIDENCE: 422,
    ProblemCode.ACTOR_NOT_ALLOWED: 403,
    ProblemCode.VERSION_CONFLICT: 409,
    ProblemCode.REVISION_CONFLICT: 409,
    ProblemCode.STALE_EVENT: 409,
    ProblemCode.VERSION_GAP: 409,
    ProblemCode.SLOT_INFEASIBLE: 409,
    ProblemCode.CAPACITY_UNAVAILABLE: 409,
    ProblemCode.REFERRAL_NOT_READY: 409,
    ProblemCode.VERIFICATION_EXPIRED: 409,
    ProblemCode.CREDENTIAL_INVALID: 409,
    ProblemCode.AUTHORIZATION_DENIED: 403,
    ProblemCode.TENANT_MISMATCH: 403,
    ProblemCode.IDEMPOTENCY_KEY_REUSE: 409,
    ProblemCode.RATE_LIMITED: 429,
    ProblemCode.UPLOAD_REJECTED: 415,
    ProblemCode.PHI_FIELD_REJECTED: 422,
    ProblemCode.PAYLOAD_TOO_LARGE: 413,
    ProblemCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ProblemCode.VALIDATION_ERROR: 422,
    ProblemCode.NOT_FOUND: 404,
    ProblemCode.AUTHENTICATION_REQUIRED: 401,
    ProblemCode.ORIGIN_REJECTED: 403,
    ProblemCode.STORAGE_UNAVAILABLE: 503,
    ProblemCode.SERVER_BUSY: 503,
    ProblemCode.OFFLINE_ACTION_NOT_ALLOWED: 403,
    ProblemCode.LEASE_EXPIRED: 401,
    ProblemCode.SCORE_EXPIRED: 409,
    ProblemCode.SCORE_UNAVAILABLE: 404,
    ProblemCode.SCORE_NOT_PERMITTED: 403,
    ProblemCode.CONSENT_MISSING: 409,
    ProblemCode.CONTACT_SUPPRESSED: 409,
    ProblemCode.QUIET_HOURS: 409,
    ProblemCode.MAX_ATTEMPTS: 409,
    ProblemCode.AUTHORITY_INVALID: 409,
    ProblemCode.CLINICAL_HOLD_ACTIVE: 409,
    ProblemCode.SOURCE_UNAVAILABLE: 503,
    ProblemCode.ENDPOINT_RETIRED: 410,
}


class DomainError(Exception):
    """A rule violation with a stable machine-readable code. Never carries PHI in message/details."""

    def __init__(self, code: ProblemCode, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}

    @property
    def http_status(self) -> int:
        return HTTP_STATUS[self.code]
