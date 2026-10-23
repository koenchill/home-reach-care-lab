"""The full verification pass over the audit chain, as a scheduled job (OPS-5).

The metrics scrape checks only the records written since it last looked. An edit to an old record is found by a pass from the start
of the chain, which reads every record. Run inside a scrape (the default, `HOMEREACH_AUDIT_FULL_PASS=scrape`) that pass makes the scrape
as slow as the chain is long. This job does the same pass on its own schedule; with `HOMEREACH_AUDIT_FULL_PASS=job` the scrape stops
doing it and starts from where the job got to.

    python -m homereach.audit.fullpass run    [--audit-keys DIR] [--database-url URL]
    python -m homereach.audit.fullpass status [--database-url URL]

Exit status of `run`: 0 the chain verified, 1 it did not (the first bad record is printed and stored), 2 the pass could not run.

The result is two integers in `system_state` (not tenant data): the last record verified and the first bad record or 0, each stamped
with the time the job finished. The metrics read them. **They are as trustworthy as the database**: someone who can write to it can
write "fine". What does not depend on the database is the anchor store (`audit/anchor.py`); this job finds edits, the anchors find
a rewrite by someone holding the key. A failed or missed run is visible as age: a result older than
`HOMEREACH_AUDIT_FULL_PASS_MAX_AGE_HOURS` makes the integrity SLI read as unmeasured, never as healthy.
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from homereach.audit.chain import Checkpoint
from homereach.persistence.audit_sink import SqlAuditSink
from homereach.persistence.models import SystemState

KEY_SEQ = "audit_full_pass_seq"  # the last record a full pass verified; moves only when a pass finds the chain intact
KEY_BAD = "audit_full_pass_bad"  # the first bad record the latest pass found, 0 when it found none; its time is when the pass finished
ACTOR = "audit-full-pass"


@dataclass(frozen=True)
class PassResult:
    seq: int  # last record verified by an intact pass (0 before any)
    bad: int  # first bad record found by the latest pass, 0 if none
    finished_at: datetime


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=UTC)


def _set(session: Session, key: str, value: int, now: datetime) -> None:
    row = session.get(SystemState, key)
    if row is None:
        session.add(SystemState(key=key, value=value, updated_at=now, updated_by=ACTOR))
    else:
        row.value, row.updated_at, row.updated_by = value, now, ACTOR


def latest(session: Session) -> PassResult | None:
    """The latest pass's result, or None when no pass has finished."""
    rows = {r.key: r for r in session.execute(select(SystemState).where(SystemState.key.in_((KEY_SEQ, KEY_BAD)))).scalars()}
    bad = rows.get(KEY_BAD)
    if bad is None:
        return None
    seq = rows.get(KEY_SEQ)
    return PassResult(seq=seq.value if seq else 0, bad=bad.value, finished_at=_aware(bad.updated_at))


def run(session: Session, sink: SqlAuditSink, now: datetime | None = None) -> PassResult:
    """Verify the whole chain from the start and store the result (committed here)."""
    bad, cp = sink.verify_since(session, Checkpoint())
    finished = now or datetime.now(UTC)
    if bad is None:
        _set(session, KEY_SEQ, cp.seq, finished)
    _set(session, KEY_BAD, bad or 0, finished)
    session.commit()
    result = latest(session)
    if result is None:
        raise RuntimeError("the result of the pass was not stored")
    return result


def main(argv: list[str] | None = None) -> int:
    from sqlalchemy.orm import sessionmaker

    from homereach.persistence.db import make_engine

    parser = argparse.ArgumentParser(prog="python -m homereach.audit.fullpass", description="Full verification pass over the audit chain.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("run", "status"):
        p = sub.add_parser(name)
        p.add_argument("--database-url", default=os.environ.get("HOMEREACH_DATABASE_URL"))
    sub.choices["run"].add_argument("--audit-keys", help="folder holding the `audit` ring (default: the application's own key settings)")
    args = parser.parse_args(argv)
    if not args.database_url:
        print("error: --database-url or HOMEREACH_DATABASE_URL is required", file=sys.stderr)
        return 2
    try:
        factory = sessionmaker(make_engine(args.database_url), expire_on_commit=False)
        with factory() as session:
            if args.cmd == "status":
                res = latest(session)
                if res is None:
                    print("no full pass has finished")
                    return 1
                print(f"finished {res.finished_at.isoformat()}; verified through record {res.seq}; "
                      + ("no bad record" if not res.bad else f"FIRST BAD RECORD {res.bad}"))
                return 0 if not res.bad else 1
            if args.audit_keys:
                from homereach.security.keyring import load_ring_dir

                ring = load_ring_dir(args.audit_keys, "audit")
            else:
                from homereach.api.settings import Settings

                ring = Settings().load_keyrings()["audit"]
            res = run(session, SqlAuditSink(ring))
    except Exception as exc:  # the job could not run: say what kind of error, never a message that may hold a connection string
        print(f"error: the pass could not run ({type(exc).__name__})", file=sys.stderr)
        return 2
    if res.bad:
        print(f"PROBLEM: the audit chain does not verify at record {res.bad}", file=sys.stderr)
        return 1
    print(f"audit chain verified through record {res.seq}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
