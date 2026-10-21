"""Anchoring the audit chain head outside the system that writes it.

The audit chain proves that nobody changed a record without the key that sealed it. It cannot prove that nobody *has* the key:
an attacker who obtains a retired audit key (retired keys stay in the ring, because the history they sealed must keep verifying)
can cut the chain back to a record that key sealed and write a new, valid-looking tail. Nothing inside the database can tell.

An anchor is a statement "at time T the chain had N records and record N's hash was H", signed with a key the audit writers do not
hold and stored where they cannot rewrite it. Checking needs only the database and the anchor store: for every anchor, the record at
that position must still have that hash. Any rewrite or truncation that reaches back to an anchored record is found, without the
audit key, which means an auditor does not need it.

What it does not do: records written after the newest anchor are unprotected until the next one, so the anchoring interval is the size of
the window. And the store has to be one the audit writers cannot modify (object storage with a retention lock, a write-once volume,
a separate account). `FileAnchorStore` is the reference implementation of that interface; it is only as protected as its location.
It runs as its own job, with its own key (the `anchor` ring: private key for the job that publishes, public key for whoever checks).

    python -m homereach.audit.anchor publish --keys ANCHOR_DIR --path anchors.jsonl [--audit-keys AUDIT_DIR]
    python -m homereach.audit.anchor check   --keys ANCHOR_DIR --path anchors.jsonl
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from homereach.persistence.audit_sink import SqlAuditSink
from homereach.persistence.models import AuditEventRow
from homereach.security import chainlog
from homereach.security.keyring import BaseRing, KeyringError, load_ring_dir


class AnchorError(Exception):
    """An anchor could not be published."""


class AnchorStore(Protocol):
    """Where anchors live. An implementation must refuse to change or remove what it already holds (that is the whole point)."""

    def append(self, record: dict) -> None: ...

    def read(self) -> list[dict]:
        """All anchors, oldest first. Raise `chainlog.ChainLogError` if the store itself has been damaged."""
        ...


class FileAnchorStore:
    """A hash-chained file. Put it on storage the audit writers cannot write to (or ship it there). Reading checks the chain."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def append(self, record: dict) -> None:
        chainlog.append(self.path, record)

    def read(self) -> list[dict]:
        return chainlog.read(self.path) if self.path.exists() else []


def _payload(seq: int, head: str, at: str) -> bytes:
    return json.dumps({"seq": seq, "head": head, "at": at}, sort_keys=True, separators=(",", ":")).encode()


@dataclass
class AnchorReport:
    problems: list[str] = field(default_factory=list)
    anchors: int = 0
    latest_anchored: int = 0   # position of the newest anchored record
    unanchored: int = 0        # records written since, which no anchor covers yet

    @property
    def ok(self) -> bool:
        return not self.problems


def check_anchors(session: Session, store: AnchorStore, ring: BaseRing) -> AnchorReport:
    """Compare every anchor with the database. Needs the anchor ring (public keys are enough) and no audit key."""
    report = AnchorReport()
    try:
        anchors = store.read()
    except (chainlog.ChainLogError, OSError, ValueError) as exc:
        report.problems.append(f"the anchor store is damaged: {exc}")
        return report
    seen: dict[int, str] = {}
    last = 0
    for a in anchors:
        try:
            seq, head, at, kid, sig = int(a["anchored_seq"]), str(a["head"]), str(a["at"]), str(a["anchor_key"]), str(a["signature"])
        except (KeyError, ValueError, TypeError):
            report.problems.append(f"anchor {a.get('seq', '?')}: malformed")
            continue
        if not ring.verify(kid, _payload(seq, head, at), sig):
            report.problems.append(f"anchor {a['seq']} (record {seq}): signature does not verify with the anchor ring")
            continue
        if seq < last or (seq in seen and seen[seq] != head):
            report.problems.append(f"anchor {a['seq']}: contradicts an earlier anchor")
            continue
        seen[seq], last = head, max(last, seq)
    report.anchors = len(seen)
    report.latest_anchored = last
    rows = dict(session.execute(select(AuditEventRow.seq, AuditEventRow.hash).where(AuditEventRow.seq.in_(list(seen)))).all()) if seen else {}
    for seq, head in sorted(seen.items()):
        if seq not in rows:
            report.problems.append(f"record {seq} is anchored but no longer exists: the audit chain was cut back")
        elif rows[seq] != head:
            report.problems.append(f"record {seq} does not match its anchor: the audit chain was rewritten from there or earlier")
    newest = session.execute(select(func.max(AuditEventRow.seq))).scalar() or 0
    report.unanchored = max(newest - last, 0)
    return report


def publish_anchor(session: Session, store: AnchorStore, signer: BaseRing, *, audit_ring: BaseRing | None = None,
                   now: datetime | None = None) -> dict | None:
    """Anchor the current head. Returns the anchor, or None when the head is already anchored (or the chain is empty).

    Refuses to build on a store that does not check out against the database (a rewrite already happened: investigate, do not
    anchor over it) and, when the audit ring is supplied, on a chain that does not verify."""
    if not signer.can_sign:
        raise AnchorError("publishing needs the anchor ring's private key")
    before = check_anchors(session, store, signer)
    if not before.ok:
        raise AnchorError("existing anchors do not match the audit chain; not anchoring over it: " + "; ".join(before.problems))
    if audit_ring is not None:
        bad = SqlAuditSink(audit_ring).verify(session)
        if bad is not None:
            raise AnchorError(f"the audit chain does not verify at record {bad}; not anchoring it")
    head = session.execute(select(AuditEventRow).order_by(AuditEventRow.seq.desc()).limit(1)).scalars().first()
    if head is None or head.seq == before.latest_anchored:
        return None
    at = (now or datetime.now(UTC)).isoformat()
    kid, sig = signer.sign(_payload(head.seq, head.hash, at))
    record = {"anchored_seq": head.seq, "head": head.hash, "at": at, "anchor_key": kid, "signature": sig,
              "chain_key": head.key_id or ""}
    store.append(record)
    return record


# ---- command line -------------------------------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    from homereach.persistence.db import make_engine

    parser = argparse.ArgumentParser(prog="python -m homereach.audit.anchor", description="Anchor and check the audit chain head.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("publish", "check"):
        p = sub.add_parser(name)
        p.add_argument("--keys", required=True, help="folder holding the `anchor` ring (private key to publish, public key to check)")
        p.add_argument("--path", required=True, help="the anchor store (a file on storage the audit writers cannot rewrite)")
        p.add_argument("--database-url", default=os.environ.get("HOMEREACH_DATABASE_URL"))
    sub.choices["publish"].add_argument("--audit-keys", help="also verify the whole audit chain first (needs the audit ring)")
    args = parser.parse_args(argv)
    if not args.database_url:
        print("error: --database-url or HOMEREACH_DATABASE_URL is required", file=sys.stderr)
        return 1
    try:
        ring = load_ring_dir(args.keys, "anchor")
        audit_ring = load_ring_dir(args.audit_keys, "audit") if getattr(args, "audit_keys", None) else None
        factory = sessionmaker(make_engine(args.database_url), expire_on_commit=False)
        store = FileAnchorStore(args.path)
        with factory() as session:
            if args.cmd == "publish":
                rec = publish_anchor(session, store, ring, audit_ring=audit_ring)
                print("nothing new to anchor" if rec is None else f"anchored record {rec['anchored_seq']} (key {rec['anchor_key']})")
                return 0
            report = check_anchors(session, store, ring)
            for problem in report.problems:
                print(f"PROBLEM: {problem}", file=sys.stderr)
            print(f"{report.anchors} anchors, newest covers record {report.latest_anchored}; {report.unanchored} newer records are not anchored yet")
            return 0 if report.ok else 1
    except (KeyringError, AnchorError, chainlog.ChainLogError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())