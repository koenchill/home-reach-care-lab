"""Issuing and checking job claims (ID-3).

A job claim lets a background worker run ONE command for ONE tenant for a short time. Until now the API and the workers shared
one HMAC key, so anything that could check a claim could also make one: a compromised worker (or API) could grant itself any
command. In production the claim key pair is split:

- the **issuer** holds an Ed25519 private key and is the only thing that can make a claim;
- the **API and workers** hold only the public keys (a ring that cannot sign). Settings refuse to start in production with
  anything else (`Settings.ring_problems`).

This module is the issuer's tool. Every claim it makes is written to an append-only, hash-chained issuance log first, so there is
a record of who asked for what, and removing or editing an entry is detectable. The log is local to the issuer; shipping it to the
audit store is a deployment step, and attributing a claim to an authenticated person or workload needs the identity provider
(human gate H2.1). The operator name recorded here is what the operator asserts, not something this tool can prove.

    python -m homereach.security.claims issue --keys ISSUER_DIR --log issued.jsonl --operator NAME \
        --job-id JOB --tenant TENANT --command job.reconcile --ttl-minutes 30 --epoch N
    python -m homereach.security.claims verify --keys API_DIR --claim HEADER
    python -m homereach.security.claims verify-log issued.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from homereach.domain.errors import DomainError
from homereach.policy import matrix as PM

from .keyring import BaseRing, KeyringError, load_ring_dir

MAX_TTL = timedelta(hours=1)  # claims are for minutes; the ADR says up to an hour
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")


class ClaimIssueError(Exception):
    """A claim was refused before anything was signed or logged."""


def issue_claim(ring: BaseRing, *, job_id: str, tenant: str, command: str, ttl: timedelta, epoch: int, now: datetime) -> PM.JobClaim:
    if ring.algorithm != "ed25519" or not ring.can_sign:
        raise ClaimIssueError("claims are issued only from an Ed25519 ring that holds a private key (the issuer's ring)")
    for label, value in (("job id", job_id), ("tenant", tenant)):
        if not NAME.match(value):
            raise ClaimIssueError(f"{label} must be 1-64 letters, digits or . _ : @ -")
    rule = PM.RULES.get(command)
    if rule is None or not rule.machine_only:
        raise ClaimIssueError("command must be a machine-only action in the policy matrix")
    if not timedelta(0) < ttl <= MAX_TTL:
        raise ClaimIssueError(f"ttl must be more than zero and at most {int(MAX_TTL.total_seconds() // 60)} minutes")
    if epoch < 0:
        raise ClaimIssueError("epoch must not be negative")
    return PM.sign_claim(PM.JobClaim(job_id, tenant, command, now + ttl, epoch=epoch), ring)


# ---- issuance log: append-only, hash-chained ---------------------------------------------------------------------
def _digest(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _last_hash(path: Path) -> tuple[int, str]:
    if not path.exists():
        return 0, ""
    last = None
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                last = line
    if last is None:
        return 0, ""
    rec = json.loads(last)
    return int(rec["seq"]), str(rec["hash"])


def log_issue(path: str | Path, claim: PM.JobClaim, operator: str, now: datetime) -> dict:
    """Append one record. The log never holds the claim's signature, only what was granted."""
    path = Path(path)
    seq, prev = _last_hash(path)
    body = {"seq": seq + 1, "at": now.isoformat(), "operator": operator, "job": claim.job_id, "tenant": claim.tenant_id,
            "command": claim.command, "expires": claim.expires_at.isoformat(), "epoch": claim.epoch, "kid": claim.kid, "prev": prev}
    rec = {**body, "hash": _digest(body)}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return rec


def verify_log(path: str | Path) -> int:
    """Number of records, or raises ClaimIssueError naming the first record that does not chain."""
    prev, count = "", 0
    for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rec = json.loads(line)
            claimed = rec.pop("hash")
        except (ValueError, KeyError, AttributeError):
            raise ClaimIssueError(f"line {n}: not a log record") from None
        count += 1
        if rec.get("seq") != count or rec.get("prev") != prev or _digest(rec) != claimed:
            raise ClaimIssueError(f"record {count} (line {n}) does not chain: the log was changed, reordered or truncated before it")
        prev = claimed
    return count


# ---- command line -------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    from homereach.api.auth import (  # imported late: the api package imports the security package
        decode_claim,
        encode_claim,
    )

    parser = argparse.ArgumentParser(prog="python -m homereach.security.claims", description="Issue and check job claims.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    issue = sub.add_parser("issue", help="sign a claim with the issuer's private key and log it")
    issue.add_argument("--keys", required=True, help="the issuer's key folder (has a job ring with a private key)")
    issue.add_argument("--log", required=True)
    issue.add_argument("--operator", required=True)
    issue.add_argument("--job-id", required=True)
    issue.add_argument("--tenant", required=True)
    issue.add_argument("--command", required=True)
    issue.add_argument("--ttl-minutes", type=int, required=True)
    issue.add_argument("--epoch", type=int, required=True, help="the current recovery epoch (GET /system/recovery-epoch)")
    verify = sub.add_parser("verify", help="check a claim header against an API-side key folder")
    verify.add_argument("--keys", required=True)
    verify.add_argument("--claim", required=True)
    verify.add_argument("--epoch", type=int, default=0)
    vlog = sub.add_parser("verify-log", help="check the issuance log's hash chain")
    vlog.add_argument("path")
    args = parser.parse_args(argv)

    now = datetime.now(UTC)
    try:
        if args.cmd == "issue":
            if not NAME.match(args.operator):
                raise ClaimIssueError("operator must be 1-64 letters, digits or . _ : @ -")
            ring = load_ring_dir(args.keys, "job")
            claim = issue_claim(ring, job_id=args.job_id, tenant=args.tenant, command=args.command,
                                ttl=timedelta(minutes=args.ttl_minutes), epoch=args.epoch, now=now)
            log_issue(args.log, claim, args.operator, now)  # logged before it is handed out
            print(encode_claim(claim))
        elif args.cmd == "verify":
            try:
                principal = PM.principal_from_claim(decode_claim(args.claim), load_ring_dir(args.keys, "job"), now, args.epoch)
            except DomainError as exc:
                print(f"INVALID: {exc.message}", file=sys.stderr)
                return 1
            print(f"valid: {principal.subject} tenant={principal.tenant_id} commands={','.join(sorted(principal.job_commands))}")
        else:
            print(f"ok: {verify_log(args.path)} records chain")
    except (KeyringError, ClaimIssueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
