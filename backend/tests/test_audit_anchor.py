"""Anchoring the audit chain head: a retired audit key alone is no longer enough to rewrite history unnoticed."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, delete, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from homereach.audit import anchor as A
from homereach.persistence import models as M
from homereach.persistence.audit_sink import SqlAuditSink
from homereach.security import chainlog
from homereach.security import keyring as kr
from homereach.security.keyring import KeyRing

from .keyfiles import issuer_dir, make_key_dir

NOW = datetime(2026, 10, 21, 12, 0, tzinfo=UTC)
RING_A = KeyRing("audit", [("a", b"a" * 32)], "a")
RING_AB = KeyRing("audit", [("a", b"a" * 32), ("b", b"b" * 32)], "b")  # a retired, b active


def add(session: Session, ring, n: int, label: str = "x") -> None:
    sink = SqlAuditSink(ring)
    for i in range(n):
        sink.append(session, kind="read", actor="u", tenant="t1", action=f"{label}{i}", purpose="operations", result="allow", correlation_id="c")
    session.commit()


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    M.Base.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def rings(tmp_path):
    api = make_key_dir(tmp_path / "keys", "an1", purposes=("anchor",), production=False)
    # the anchoring job's folder holds the private key; checkers get the public key only
    priv = issuer_dir(api)
    kr.add_key(priv, "anchor", "an1", algorithm="ed25519")
    pub = tmp_path / "pub"
    kr.add_public_key(pub, "anchor", "an1", priv / "anchor" / "an1.pub")
    return kr.load_ring_dir(priv, "anchor"), kr.load_ring_dir(pub, "anchor")


def test_publish_and_check_a_clean_chain(db, rings, tmp_path):
    signer, checker = rings
    store = A.FileAnchorStore(tmp_path / "anchors.jsonl")
    add(db, RING_AB, 5)
    rec = A.publish_anchor(db, store, signer, audit_ring=RING_AB, now=NOW)
    assert rec and rec["anchored_seq"] == 5
    report = A.check_anchors(db, store, checker)  # the checker holds no audit key and no private key
    assert report.ok and report.anchors == 1 and report.latest_anchored == 5 and report.unanchored == 0
    add(db, RING_AB, 2)
    assert A.check_anchors(db, store, checker).unanchored == 2
    assert A.publish_anchor(db, store, signer, now=NOW)["anchored_seq"] == 7
    assert A.publish_anchor(db, store, signer, now=NOW) is None  # nothing new


def test_a_retired_audit_key_can_cut_back_the_chain_and_only_the_anchor_notices(db, rings, tmp_path):
    signer, checker = rings
    store = A.FileAnchorStore(tmp_path / "anchors.jsonl")
    add(db, RING_A, 3, "old")   # sealed by key a
    add(db, RING_AB, 3, "new")  # sealed by key b
    A.publish_anchor(db, store, signer, audit_ring=RING_AB, now=NOW)

    # The attacker holds only the retired key a. They remove everything key b sealed and write a new tail with a.
    db.execute(delete(M.AuditEventRow).where(M.AuditEventRow.seq > 3))
    db.commit()
    add(db, RING_A, 4, "forged")
    assert SqlAuditSink(RING_AB).verify(db) is None, "the chain alone cannot tell: this is the weakness anchoring closes"

    report = A.check_anchors(db, store, checker)
    assert not report.ok and "record 6 does not match its anchor" in report.problems[0]


def test_removing_the_newest_records_is_noticed(db, rings, tmp_path):
    signer, checker = rings
    store = A.FileAnchorStore(tmp_path / "anchors.jsonl")
    add(db, RING_A, 5)
    A.publish_anchor(db, store, signer, now=NOW)
    db.execute(delete(M.AuditEventRow).where(M.AuditEventRow.seq > 3))
    db.commit()
    assert "cut back" in A.check_anchors(db, store, checker).problems[0]


def test_rewriting_an_old_record_and_re_chaining_it_is_noticed(db, rings, tmp_path):
    signer, checker = rings
    store = A.FileAnchorStore(tmp_path / "anchors.jsonl")
    add(db, RING_A, 3)
    A.publish_anchor(db, store, signer, now=NOW)
    db.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 2).values(hash="f" * 64))
    db.commit()
    assert "does not match" not in " ".join(A.check_anchors(db, store, checker).problems)  # record 2 was never anchored...
    db.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 3).values(hash="e" * 64))  # ...but the anchored head is
    db.commit()
    assert "record 3 does not match its anchor" in A.check_anchors(db, store, checker).problems[0]


def test_changes_after_the_newest_anchor_are_the_documented_blind_spot(db, rings, tmp_path):
    signer, checker = rings
    store = A.FileAnchorStore(tmp_path / "anchors.jsonl")
    add(db, RING_A, 3)
    A.publish_anchor(db, store, signer, now=NOW)
    add(db, RING_A, 2)
    db.execute(delete(M.AuditEventRow).where(M.AuditEventRow.seq > 3))
    db.commit()
    add(db, RING_A, 2, "other")
    report = A.check_anchors(db, store, checker)
    assert report.ok and report.unanchored == 2  # reported as unanchored, not as safe


def test_anchors_cannot_be_forged_by_the_audit_writers(db, rings, tmp_path):
    signer, checker = rings
    store = A.FileAnchorStore(tmp_path / "anchors.jsonl")
    add(db, RING_A, 3)
    # someone with the audit key and write access to the store appends an anchor of their own making
    rogue_dir = tmp_path / "rogue"
    kr.add_key(rogue_dir, "anchor", "an1", algorithm="ed25519")  # same id, a key the checker does not hold
    rogue = kr.load_ring_dir(rogue_dir, "anchor")
    A.publish_anchor(db, store, rogue, now=NOW)
    report = A.check_anchors(db, store, checker)
    assert not report.ok and "signature does not verify" in report.problems[0]


def test_a_damaged_or_edited_store_is_reported(db, rings, tmp_path):
    signer, checker = rings
    path = tmp_path / "anchors.jsonl"
    store = A.FileAnchorStore(path)
    add(db, RING_A, 2)
    A.publish_anchor(db, store, signer, now=NOW)
    add(db, RING_A, 2)
    A.publish_anchor(db, store, signer, now=NOW)
    lines = path.read_text().splitlines()
    path.write_text(lines[1] + "\n")  # the first anchor removed
    assert "damaged" in A.check_anchors(db, store, checker).problems[0]
    with pytest.raises(chainlog.ChainLogError):
        store.read()


def test_publish_refuses_to_anchor_over_a_rewrite_or_a_broken_chain(db, rings, tmp_path):
    signer, checker = rings
    store = A.FileAnchorStore(tmp_path / "anchors.jsonl")
    add(db, RING_A, 3)
    A.publish_anchor(db, store, signer, now=NOW)
    add(db, RING_A, 2)
    db.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 3).values(hash="d" * 64))
    db.commit()
    with pytest.raises(A.AnchorError, match="not anchoring over it"):
        A.publish_anchor(db, store, signer, now=NOW)

    other = A.FileAnchorStore(tmp_path / "second.jsonl")
    with pytest.raises(A.AnchorError, match="does not verify at record"):
        A.publish_anchor(db, other, signer, audit_ring=RING_A, now=NOW)  # the chain itself is already broken at record 3


def test_publishing_needs_the_private_key(db, rings, tmp_path):
    _, checker = rings
    add(db, RING_A, 1)
    with pytest.raises(A.AnchorError, match="private key"):
        A.publish_anchor(db, A.FileAnchorStore(tmp_path / "a.jsonl"), checker, now=NOW)


def test_an_empty_chain_has_nothing_to_anchor(db, rings, tmp_path):
    signer, _ = rings
    assert A.publish_anchor(db, A.FileAnchorStore(tmp_path / "a.jsonl"), signer, now=NOW) is None


def test_cli_publish_then_check(tmp_path, capsys, rings):
    signer, _ = rings
    keys = tmp_path / "ck"
    kr.add_key(keys, "anchor", "an1", algorithm="ed25519")
    url = f"sqlite+pysqlite:///{tmp_path / 'audit.db'}"
    engine = create_engine(url)
    M.Base.metadata.create_all(engine)
    with Session(engine) as s:
        add(s, RING_A, 3)
    path = tmp_path / "anchors.jsonl"
    base = ["--keys", str(keys), "--path", str(path), "--database-url", url]
    assert A.main(["publish", *base]) == 0 and "anchored record 3" in capsys.readouterr().out
    assert A.main(["check", *base]) == 0 and "1 anchors" in capsys.readouterr().out
    with Session(engine) as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 3).values(hash="c" * 64))
        s.commit()
    assert A.main(["check", *base]) == 1
    assert "PROBLEM" in capsys.readouterr().err
    assert isinstance(Path(path).read_text(), str)
