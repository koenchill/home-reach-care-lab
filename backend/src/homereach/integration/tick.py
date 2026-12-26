"""One pass over the jobs a host can run (OPS-6, INT-4, INT-5).

The issuer supplies one signed claim per command. This process does not sign claims. A missing claim, or a missing
port, skips that command. A refused claim or a failed command is recorded and the other commands still run. The purge is always a dry
run: executing one stays `python -m homereach.retention --execute`. Nothing here starts a clock.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping

from homereach.domain.errors import DomainError
from homereach.integration.jobs import (
    expire_leases,
    run_notices,
    run_publish,
    run_reconcile,
    run_retention,
    run_safety,
    run_writebacks,
)
from homereach.integration.ports import NoticePort, SchedulerPort
from homereach.policy import matrix as PM
from homereach.retention.purge import STANDARD_DAYS, RetentionPolicy

log = logging.getLogger("homereach.tick")

# The order is the one a single visit needs: write the booking, deliver the notice, ask the source, then copy.
COMMANDS = (
    "job.writeback_schedule",
    "job.send_notice",
    "job.reconcile",
    "job.publish_analytical",
    "job.raise_safety",
    "job.purge",
)


def tick(
    ctx,
    claims: Mapping[str, PM.JobClaim],
    *,
    scheduler: SchedulerPort | None = None,
    notifier: NoticePort | None = None,
    policy: RetentionPolicy | None = None,
    audit_full_pass: str = "scrape",
) -> dict[str, dict]:
    """Run each supplied command once. Returns one record per command: ok, skipped, refused, or failed.
    `audit_full_pass=job` verifies the audit chain from the start. `scrape` leaves that to the metrics scrape."""
    periods = policy if policy is not None else RetentionPolicy(days=dict(STANDARD_DAYS))
    results: dict[str, dict] = {}
    _writeback(results, ctx, claims.get("job.writeback_schedule"), scheduler)
    _notice(results, ctx, claims.get("job.send_notice"), notifier)
    _reconcile(results, ctx, claims.get("job.reconcile"), scheduler)
    _call(
        results,
        "job.publish_analytical",
        claims.get("job.publish_analytical"),
        lambda claim: {"copied": run_publish(ctx, claim)},
    )
    _call(results, "job.raise_safety", claims.get("job.raise_safety"), lambda claim: run_safety(ctx, claim))
    _call(
        results,
        "job.purge",
        claims.get("job.purge"),
        lambda claim: run_retention(ctx, claim, periods, dry_run=True),
    )
    _audit_pass(results, ctx, audit_full_pass)
    return results


def _audit_pass(results: dict, ctx, mode: str) -> None:
    if mode != "job":
        results["audit.full_pass"] = {"status": "skipped", "reason": "full pass stays inside the scrape"}
        return
    from homereach.audit.fullpass import run

    with ctx.factory() as session:
        result = run(session, ctx.sink, ctx.now)
    results["audit.full_pass"] = {"status": "ok", "seq": result.seq, "bad": result.bad}


def _writeback(results: dict, ctx, claim: PM.JobClaim | None, scheduler: SchedulerPort | None) -> None:
    if scheduler is None and claim is not None and claim.command == "job.writeback_schedule":
        results["job.writeback_schedule"] = {"status": "skipped", "reason": "no scheduler port"}
        return
    _call(results, "job.writeback_schedule", claim, lambda c: _counts(run_writebacks(ctx, c, scheduler)))


def _notice(results: dict, ctx, claim: PM.JobClaim | None, notifier: NoticePort | None) -> None:
    if notifier is None and claim is not None and claim.command == "job.send_notice":
        results["job.send_notice"] = {"status": "skipped", "reason": "no notice port"}
        return
    _call(results, "job.send_notice", claim, lambda c: dict(run_notices(ctx, c, notifier)))


def _reconcile(results: dict, ctx, claim: PM.JobClaim | None, scheduler: SchedulerPort | None) -> None:
    if claim is None:
        results["job.reconcile"] = {"status": "skipped", "reason": "no claim"}
        return
    if claim.command != "job.reconcile":
        results["job.reconcile"] = {"status": "refused", "reason": "claim command does not match"}
        return
    try:
        expired = expire_leases(ctx, claim)
        if scheduler is None:
            results["job.reconcile"] = {"status": "ok", "expired": expired, "reconciled": "skipped"}
            return
        found = run_reconcile(ctx, claim, scheduler)
    except DomainError as exc:
        results["job.reconcile"] = {"status": "refused", "reason": str(exc.code)}
        return
    except Exception as exc:
        results["job.reconcile"] = _failed("job.reconcile", exc)
        return
    results["job.reconcile"] = {"status": "ok", "expired": expired, **found}


def _call(results: dict, command: str, claim: PM.JobClaim | None, fn) -> None:
    if claim is None:
        results[command] = {"status": "skipped", "reason": "no claim"}
        return
    if claim.command != command:
        results[command] = {"status": "refused", "reason": "claim command does not match"}
        return
    try:
        detail = fn(claim)
    except DomainError as exc:
        results[command] = {"status": "refused", "reason": str(exc.code)}
        return
    except Exception as exc:
        results[command] = _failed(command, exc)
        return
    results[command] = {"status": "ok", **detail}


def _failed(command: str, exc: Exception) -> dict:
    """One command failing must not stop the ones after it: the lone-worker alerts run late in the pass. Only the type is kept,
    because a message can quote data."""
    log.error("%s failed (%s)", command, type(exc).__name__)
    return {"status": "failed", "reason": type(exc).__name__}


def _counts(report) -> dict[str, int]:
    return {
        "confirmed": report.confirmed,
        "rejected": report.rejected,
        "retried": report.retried,
        "escalated": report.escalated,
        "skipped": report.skipped,
        "released": report.released,
    }
