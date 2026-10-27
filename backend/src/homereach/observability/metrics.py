"""Metrics in the Prometheus text exposition format, with no third-party client (OPS-5).

Why hand-written: the surface is small (counters, gauges, one histogram), the format is stable, and the lock file stays unchanged.
What matters here is what is allowed to become a label. Only values from fixed, finite sets are: the route *template* (never the
URL), the HTTP method (clamped to the standard verbs), the status code, and a handful of named outcomes. Identifiers, tenants,
users and anything from a request body never appear, so the output is aggregate operational data and cannot carry PHI.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Iterable, Sequence

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
# Latency buckets in seconds; the 0.5 edge is the api_latency_p95 target in observability/slo.py.
LATENCY_BUCKETS: tuple[float, ...] = (0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
# The last edge is the chain-lock wait (3s): a timeout lands in it, so the histogram shows waits gathering at the cap.
LOCK_WAIT_BUCKETS: tuple[float, ...] = (0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.0, 3.0)
_LE_INF = 'le="+Inf"'
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _num(value: float) -> str:
    if math.isinf(value):
        return "+Inf" if value > 0 else "-Inf"
    if math.isnan(value):
        return "NaN"
    return repr(float(value)) if not float(value).is_integer() else str(int(value))


def _labels(names: Sequence[str], values: Sequence[str], extra: str = "") -> str:
    parts = [f'{n}="{_escape(v)}"' for n, v in zip(names, values, strict=True)]
    if extra:
        parts.append(extra)
    return "{" + ",".join(parts) + "}" if parts else ""


class _Metric:
    kind = ""

    def __init__(self, name: str, help_text: str, labels: Sequence[str]) -> None:
        self.name, self.help, self.label_names = name, help_text, tuple(labels)
        self._lock = threading.Lock()

    def _key(self, labels: dict[str, str]) -> tuple[str, ...]:
        if set(labels) != set(self.label_names):
            raise ValueError(f"{self.name} takes labels {list(self.label_names)}")
        return tuple(str(labels[n]) for n in self.label_names)

    def lines(self) -> list[str]:  # pragma: no cover - overridden
        raise NotImplementedError

    def header(self) -> list[str]:
        return [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} {self.kind}"]


class Counter(_Metric):
    kind = "counter"

    def __init__(self, name: str, help_text: str, labels: Sequence[str] = ()) -> None:
        super().__init__(name, help_text, labels)
        self._v: dict[tuple[str, ...], float] = {}

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        if amount < 0:
            raise ValueError("a counter only goes up")
        k = self._key(labels)
        with self._lock:
            self._v[k] = self._v.get(k, 0.0) + amount

    def value(self, **labels: str) -> float:
        with self._lock:
            return self._v.get(self._key(labels), 0.0)

    def lines(self) -> list[str]:
        with self._lock:
            items = sorted(self._v.items())
        return [f"{self.name}{_labels(self.label_names, k)} {_num(v)}" for k, v in items]


class Gauge(_Metric):
    kind = "gauge"

    def __init__(self, name: str, help_text: str, labels: Sequence[str] = ()) -> None:
        super().__init__(name, help_text, labels)
        self._v: dict[tuple[str, ...], float] = {}

    def set(self, value: float, **labels: str) -> None:
        k = self._key(labels)
        with self._lock:
            self._v[k] = float(value)

    def clear(self) -> None:
        with self._lock:
            self._v.clear()

    def value(self, **labels: str) -> float | None:
        with self._lock:
            return self._v.get(self._key(labels))

    def lines(self) -> list[str]:
        with self._lock:
            items = sorted(self._v.items())
        return [f"{self.name}{_labels(self.label_names, k)} {_num(v)}" for k, v in items]


class Histogram(_Metric):
    kind = "histogram"

    def __init__(self, name: str, help_text: str, labels: Sequence[str] = (), buckets: Sequence[float] = LATENCY_BUCKETS) -> None:
        super().__init__(name, help_text, labels)
        self.buckets = tuple(sorted(buckets))
        self._v: dict[tuple[str, ...], tuple[list[int], float, int]] = {}

    def observe(self, value: float, **labels: str) -> None:
        k = self._key(labels)
        with self._lock:
            counts, total, n = self._v.get(k) or ([0] * len(self.buckets), 0.0, 0)
            for i, edge in enumerate(self.buckets):
                if value <= edge:
                    counts[i] += 1
            self._v[k] = (counts, total + value, n + 1)

    def lines(self) -> list[str]:
        with self._lock:
            items = sorted((k, (list(c), s, n)) for k, (c, s, n) in self._v.items())
        out: list[str] = []
        for k, (counts, total, n) in items:
            for edge, c in zip(self.buckets, counts, strict=True):
                le = 'le="' + repr(float(edge)) + '"'  # "1.0", as the reference client libraries print it
                out.append(f"{self.name}_bucket{_labels(self.label_names, k, le)} {c}")
            out.append(f"{self.name}_bucket{_labels(self.label_names, k, _LE_INF)} {n}")
            out.append(f"{self.name}_sum{_labels(self.label_names, k)} {_num(total)}")
            out.append(f"{self.name}_count{_labels(self.label_names, k)} {n}")
        return out


class Registry:
    def __init__(self) -> None:
        self._metrics: dict[str, _Metric] = {}

    def _add(self, m: _Metric) -> _Metric:
        if m.name in self._metrics:
            raise ValueError(f"metric {m.name} is already registered")
        self._metrics[m.name] = m
        return m

    def counter(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Counter:
        m = Counter(name, help_text, labels)
        self._add(m)
        return m

    def gauge(self, name: str, help_text: str, labels: Sequence[str] = ()) -> Gauge:
        m = Gauge(name, help_text, labels)
        self._add(m)
        return m

    def histogram(self, name: str, help_text: str, labels: Sequence[str] = (), buckets: Sequence[float] = LATENCY_BUCKETS) -> Histogram:
        m = Histogram(name, help_text, labels, buckets)
        self._add(m)
        return m

    def names(self) -> Iterable[str]:
        return self._metrics.keys()

    def render(self) -> str:
        out: list[str] = []
        for m in self._metrics.values():
            out.extend(m.header())
            out.extend(m.lines())
        return "\n".join(out) + "\n"


class AppMetrics:
    """The instruments one application instance exports. Built per app (not global) so tests and multiple apps never share state."""

    def __init__(self) -> None:
        r = self.registry = Registry()
        self.requests = r.counter("homereach_http_requests_total", "API requests by method, route template and status code.",
                                  ("method", "route", "status"))
        self.duration = r.histogram("homereach_http_request_duration_seconds", "API request latency by method and route template.",
                                    ("method", "route"))
        self.score_requests = r.counter(
            "homereach_score_requests_total",
            "Scoring requests by outcome: scored, or abstained (model unavailable/expired, or inputs outside the model's contract).",
            ("outcome",))
        self.break_glass_grants = r.counter("homereach_break_glass_grants_total", "Break-glass (emergency access) grants taken.")
        self.break_glass_uses = r.counter("homereach_break_glass_uses_total",
                                          "Actions that were allowed only because of a break-glass grant.")
        self.break_glass_overdue = r.gauge("homereach_break_glass_reviews_overdue",
                                           "Break-glass grants not reviewed by their due date (all tenants).")
        self.identity_authentications = r.counter(
            "homereach_identity_authentications_total",
            "OIDC tokens this process verified. accepted: the session was usable. revoked: the token verified but the session was ended. "
            "Not an interactive sign-in at the provider, and not the development token.",
            ("result",))
        self.identity_rejections = r.counter(
            "homereach_identity_rejections_total",
            "OIDC access tokens this process refused, by reason code. The token and the claims are never labels. Not the development token.",
            ("reason",))
        self.backchannel_logouts = r.counter(
            "homereach_backchannel_logouts_total",
            "Back-channel logout tokens this process accepted or rejected. The token itself is never a label.",
            ("result",))
        self.chain_lock_timeouts = r.counter(
            "homereach_audit_chain_lock_timeouts_total",
            "Requests this process refused because the audit-chain lock was still held when the wait ran out. "
            "The response is the same 503 as any other storage failure; this counter is what tells them apart.")
        self.chain_lock_timeouts.inc(0)  # the series exists at zero, so "none yet" is a measurement and not a missing metric
        self.retention_failed = r.gauge(
            "homereach_retention_runs_failed",
            "Tenants whose latest retention run was refused or failed. A tenant that has never run is not counted.")
        self.chain_lock_wait = r.histogram(
            "homereach_audit_chain_lock_wait_seconds",
            "Seconds this process spent waiting for the audit-chain lock, including waits that gave up.",
            buckets=LOCK_WAIT_BUCKETS)
        self.suspension_unconfirmed = r.gauge("homereach_suspensions_unconfirmed_overdue",
                                              "Suspensions that nobody in the other access role confirmed within 72 hours (all tenants).")
        self.countersign_lapsed = r.gauge("homereach_countersignatures_lapsed",
                                          "Access-review sign-offs that needed the other role and were neither countersigned nor withdrawn within 7 days (all tenants).")
        self.safety_overdue = r.gauge("homereach_safety_alerts_overdue",
                                      "Missed check-out alerts not acknowledged within the primary window, including visits past that "
                                      "point that nobody has looked at yet (all tenants).")
        self.safety_alerts_raised = r.counter("homereach_safety_alerts_raised_total",
                                              "Missed check-out alerts recorded by this process (the list endpoint raises them).")
        self.epoch_behind = r.gauge("homereach_recovery_epoch_behind",
                                    "1 if the database recovery epoch is lower than the deployment has used (a restore not yet fenced), else 0.")
        self.epoch_stored = r.gauge("homereach_recovery_epoch_stored", "The recovery epoch stored in the database.")
        self.cdc_lag = r.gauge("homereach_cdc_lag_seconds",
                               "Age in seconds of the oldest change not yet copied into the analytical store (all tenants). 0 when none are waiting.")
        self.cdc_unpublished = r.gauge("homereach_cdc_unpublished",
                                       "Changes captured and not yet copied into the analytical store (all tenants).")
        self.sli_measured = r.gauge("homereach_sli_measured", "1 if the SLI is being measured on this instance, 0 if it is a gap.",
                                    ("sli",))
        self.queue_age = r.gauge("homereach_queue_oldest_age_seconds", "Age of the oldest due, unfinished outbox event (all tenants).")
        self.outbox = r.gauge("homereach_outbox_events", "Outbox events by status (all tenants).", ("status",))
        self.unreconciled = r.gauge("homereach_unreconciled_reservations",
                                    "Appointments left unresolved for more than an hour (all tenants).")
        self.identity_reviews_overdue = r.gauge(
            "homereach_identity_reviews_overdue",
            "Identity reviews still pending more than 24 hours after they opened (all tenants). A working reading of the daily step, not a legal deadline.")
        self.referrals_past_sla = r.gauge(
            "homereach_referrals_past_sla",
            "Referrals that have reached the timer for their current state (all tenants). The same set the workspace lists as stale_holds. The timers already exist; this does not add one.")
        self.quarantine_overdue = r.gauge(
            "homereach_inbound_quarantined_overdue",
            "Quarantined inbound events older than 24 hours (all tenants). A working reading of the daily step, not a legal deadline. Nothing is retried or edited.")
        self.source_age = r.gauge("homereach_source_age_seconds",
                                  "Age of the least recently updated ingest cursor (all tenants and sources); the worst case, stricter than p95.")
        self.psi_max = r.gauge("homereach_model_input_psi_max", "Largest PSI over the model's input features and score, recent vs baseline.")
        self.audit_failures = r.gauge("homereach_audit_chain_failures", "1 once a verification found a broken audit chain, else 0.")
        self.audit_verified = r.gauge("homereach_audit_chain_verified_seq", "Highest audit sequence number verified as intact.")
        self.audit_full_pass_age = r.gauge("homereach_audit_full_pass_age_seconds",
                                           "Seconds since the scheduled full audit-chain pass last finished (absent unless it is a scheduled job).")
        self.last_collect = r.gauge("homereach_measurements_collected_timestamp_seconds",
                                    "When the database-derived gauges were last refreshed (unix time).")
