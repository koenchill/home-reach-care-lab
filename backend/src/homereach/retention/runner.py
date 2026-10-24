"""Command line entry for the retention purge (OPS-6), so a scheduler has something to run.

    python -m homereach.retention --tenant TENANT --claim-file FILE            # dry run: counts only, nothing is deleted
    python -m homereach.retention --tenant TENANT --claim-file - --execute --approval-ref REF < claim.txt

The settings come from the environment exactly as for the API (database, key folder, `HOMEREACH_RETENTION_DAYS`, recovery epoch).
Safe by construction:

- **Dry run by default.** Deleting needs `--execute` AND `--approval-ref` (the reference of the compliance approval of the periods),
  which is written to the audit chain with the counts. Executing with no period configured is refused as a probable mistake.
- **One tenant, one signed claim.** The claim (see `homereach.security.claims issue`, command `job.purge`, at most an hour) must name
  the tenant given here. Hold the claim in a file or on stdin, never on the command line, where other users can read it.
- **Same checks as any job.** A bad, expired or wrong-tenant claim, or one from before the current recovery epoch, is refused and
  the refusal is audited before anything else happens. Legal holds win. The report holds counts and reasons, never identifiers.

Exit status: 0 done, 1 refused or failed, 2 misuse. Nothing here decides a retention period; that stays a compliance decision.

The outcome (finished, or refused or failed) is stored per tenant in `system_state` (`retention.outcome`), and the API counts the
tenants whose latest run failed. A run that cannot open the database stores nothing; its exit status is then the only signal.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from homereach.domain.errors import DomainError, ProblemCode
from homereach.retention.purge import RetentionPolicy


class RunnerError(Exception):
    """A usage or safety refusal made before any job claim was checked. `status` is the process exit status (2 means misuse)."""

    def __init__(self, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.status = status


def run(settings: Any, factory: Any, keys: Any, *, claim_header: str, tenant: str, execute: bool, approval_ref: str | None,
        now: datetime, correlation_id: str) -> dict:
    """Run one purge for the claim's tenant and return its report. Raises `RunnerError` or `DomainError`."""
    from homereach.api.auth import (
        decode_claim,  # imported late: the api package imports the retention package at startup
    )
    from homereach.integration.jobs import JobContext, run_retention
    from homereach.persistence.audit_sink import SqlAuditSink

    policy = RetentionPolicy.from_env_value(settings.retention_days)
    approval = approval_ref.strip() if approval_ref else None
    if execute and not approval:
        raise RunnerError("--execute needs --approval-ref: the reference of the approval of the retention periods", status=2)
    if execute and not policy.days:
        raise RunnerError("no retention period is configured (HOMEREACH_RETENTION_DAYS is empty); there is nothing to execute")
    try:
        claim = decode_claim(claim_header.strip())
    except DomainError:
        raise
    except Exception:  # a malformed header must read as a refusal, not a stack trace
        raise DomainError(ProblemCode.AUTHORIZATION_DENIED, "the claim could not be read") from None
    if claim.tenant_id != tenant:
        raise RunnerError("the claim is for a different tenant than --tenant")
    ctx = JobContext(factory, SqlAuditSink(keys["audit"]), keys["job"], now, correlation_id, settings.recovery_epoch)
    report = run_retention(ctx, claim, policy, dry_run=not execute, approval_ref=approval)
    return {"tenant": tenant, "mode": "executed" if execute else "dry_run", "periods": dict(policy.days), **report}


def _read_claim(path: str, stdin: Any) -> str:
    if path == "-":
        return stdin.read()
    with open(path, encoding="utf-8") as f:
        return f.read()


def main(argv: list[str] | None = None, *, stdin: Any = None, out: Any = None, err: Any = None,
         clock: Callable[[], datetime] | None = None) -> int:
    out, err, stdin = out or sys.stdout, err or sys.stderr, stdin or sys.stdin
    parser = argparse.ArgumentParser(prog="python -m homereach.retention", description="Run the retention purge for one tenant.")
    parser.add_argument("--tenant", required=True)
    parser.add_argument("--claim-file", required=True, help="file holding the job.purge claim, or - for standard input")
    parser.add_argument("--execute", action="store_true", help="delete (default is a dry run that only counts)")
    parser.add_argument("--approval-ref", default=None, help="reference of the approval of the retention periods; required with --execute")
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:  # argparse exits with 2 on misuse, before any tenant is known
        return e.code if isinstance(e.code, int) else 2

    from homereach.api.settings import Settings
    from homereach.persistence.db import make_engine, session_factory
    from homereach.persistence.schema_version import schema_status
    from homereach.retention.outcome import remember
    from homereach.security.keyring import KeyringError

    factory = None
    now = (clock or (lambda: datetime.now(UTC)))()

    def note(ok: bool) -> None:
        if factory is not None and not remember(factory, args.tenant, ok=ok, now=now):
            print("warning: the outcome was not stored", file=err)

    try:
        settings = Settings()
        settings.validate_for_production()
        engine = make_engine(settings.database_url)
        factory = session_factory(engine)  # before the claim is read, so a missing file is still a recorded failure
        if settings.env == "production":
            status = schema_status(engine)
            if not status.ok:
                raise RunnerError(f"database schema is not at the expected version: {status.describe()}")
        claim_header = _read_claim(args.claim_file, stdin)
        report = run(settings, factory, settings.key_store(), claim_header=claim_header, tenant=args.tenant,
                     execute=args.execute, approval_ref=args.approval_ref, now=now,
                     correlation_id=f"purge-{secrets.token_hex(6)}")
    except RunnerError as exc:
        print(f"error: {exc}", file=err)
        note(False)
        return exc.status
    except DomainError as exc:
        print(f"refused: {exc.message}", file=err)
        note(False)
        return 1
    except (KeyringError, RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=err)
        note(False)
        return 1
    note(True)
    print(json.dumps(report, sort_keys=True), file=out)
    return 0