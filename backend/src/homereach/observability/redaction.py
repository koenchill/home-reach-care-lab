"""Redaction for telemetry, logs and error traces: PHI must be absent (doc section 17/18). Allow-list first, then pattern scrub."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

SENSITIVE_KEYS = re.compile(
    r"(name|dob|birth|address|street|phone|mobile|email|ssn|mrn|note|text|diagnos|payload|body|token|secret|password|authorization|cookie)",
    re.I,
)
PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[EMAIL]"),
    (re.compile(r"\b(?:\+?1[ .-]?)?\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}\b"), "[PHONE]"),
    (re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b(?=.*dob)", re.I), "[DATE]"),
    (re.compile(r"\bMRN[:# ]*\w+\b", re.I), "[MRN]"),
    (re.compile(r"Bearer\s+[\w.-]+", re.I), "[TOKEN]"),
]

SAFE_KEYS = frozenset(
    {
        "request_id", "correlation_id", "causation_id", "trace_id", "span_id", "tenant", "actor", "action", "purpose", "result", "object",
        "status", "code", "route", "method", "duration_ms", "model_version", "score_id", "referral_id", "appointment_id",
        "job_id", "attempt", "queue", "lag_seconds", "count",
    }
)


def scrub_string(s: str) -> str:
    for rx, repl in PATTERNS:
        s = rx.sub(repl, s)
    return s


def redact(value: Any, key: str | None = None) -> Any:
    """Recursively redact: sensitive keys are dropped to [REDACTED]; strings are pattern-scrubbed."""
    if isinstance(value, Mapping):
        return {k: redact(v, k) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v, key) for v in value]
    if key is not None and key not in SAFE_KEYS and SENSITIVE_KEYS.search(key):
        return "[REDACTED]"
    if isinstance(value, str):
        return scrub_string(value)
    return value


def contains_phi_like(text: str) -> bool:
    return any(rx.search(text) for rx, _ in PATTERNS[:3] + PATTERNS[4:5])
