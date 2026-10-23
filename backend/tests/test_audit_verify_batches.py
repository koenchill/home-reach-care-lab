"""Verifying the audit chain reads it in batches, so checking a long chain never needs the whole chain in memory, and gives the same
answers as a single pass: the same first bad record, the same checkpoint, tamper and deletion still found at a batch boundary."""

from __future__ import annotations

import math

import pytest
from sqlalchemy import create_engine, delete, event, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from homereach.audit.chain import GENESIS, AuditRecord, Checkpoint, verify_extend
from homereach.persistence import models as M
from homereach.persistence.audit_sink import VERIFY_BATCH, SqlAuditSink
from homereach.security.keyring import KeyRing

RING_A = KeyRing("audit", [("a", b"a" * 32)], "a")
RING_AB = KeyRing("audit", [("a", b"a" * 32), ("b", b"b" * 32)], "b")  # a retired, b active
FIELDS = ("seq", "ts", "kind", "actor", "tenant", "action", "object", "purpose", "result", "correlation_id", "causation_id", "details",
          "prev_hash", "hash")


@pytest.fixture
def engine():
    e = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    M.Base.metadata.create_all(e)
    return e


def add(engine, ring, n: int, label: str = "x") -> None:
    sink = SqlAuditSink(ring)
    with Session(engine) as s:
        for i in range(n):
            sink.append(s, kind="read", actor="u", tenant="t1", action=f"{label}{i}", purpose="operations", result="allow", correlation_id="c")
        s.commit()


def reference(engine, ring, after: Checkpoint = Checkpoint()):
    """The answer of one pass over every record after `after`: what the code did before it read in batches."""
    with Session(engine) as s:
        rows = s.query(M.AuditEventRow).filter(M.AuditEventRow.seq > after.seq).order_by(M.AuditEventRow.seq).all()
        recs = [AuditRecord(**{f: getattr(r, f) for f in FIELDS}, key_id=r.key_id or "") for r in rows]
    return verify_extend(recs, ring, after)


def batched(engine, ring, size: int, after: Checkpoint = Checkpoint()):
    with Session(engine) as s:
        return SqlAuditSink(ring, verify_batch=size).verify_since(s, after)


@pytest.mark.parametrize("n", [0, 1, 7, 12])
@pytest.mark.parametrize("size", [1, 2, 3, 7, 12, 13, 1000])
def test_a_clean_chain_gives_the_single_pass_answer_at_any_batch_size(engine, n, size):
    add(engine, RING_AB, n)
    assert batched(engine, RING_AB, size) == reference(engine, RING_AB)
    bad, cp = batched(engine, RING_AB, size)
    assert bad is None and cp.seq == n and (cp.hash == GENESIS) == (n == 0)


@pytest.mark.parametrize("size", [1, 3, 4, 5, 20])
@pytest.mark.parametrize("seq", [1, 3, 4, 5, 6, 9, 10])
def test_an_altered_record_is_found_wherever_it_sits_relative_to_a_batch_boundary(engine, size, seq):
    add(engine, RING_AB, 10)
    with Session(engine) as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == seq).values(action="tampered"))
        s.commit()
    assert batched(engine, RING_AB, size) == reference(engine, RING_AB) == (seq, Checkpoint())


@pytest.mark.parametrize("size", [1, 3, 4, 20])
@pytest.mark.parametrize("seq", [2, 4, 5, 8])
def test_a_deleted_record_is_found_including_the_first_or_last_of_a_batch(engine, size, seq):
    add(engine, RING_AB, 8)
    with Session(engine) as s:
        s.execute(delete(M.AuditEventRow).where(M.AuditEventRow.seq == seq))
        s.commit()
    got = batched(engine, RING_AB, size)
    assert got == reference(engine, RING_AB)
    if seq < 8:  # deleting the last record leaves a shorter chain that is still internally consistent: only an anchor notices
        assert got[0] == seq + 1


@pytest.mark.parametrize("size", [1, 2, 3, 5])
def test_going_back_to_an_older_key_is_found_across_a_batch_boundary(engine, size):
    add(engine, RING_A, 2, "old")
    add(engine, RING_AB, 2, "new")
    add(engine, RING_A, 2, "back")  # sealed by key a again after key b was used
    got = batched(engine, RING_AB, size)
    assert got == reference(engine, RING_AB) and got[0] == 5


@pytest.mark.parametrize("size", [1, 3, 4])
def test_a_checkpoint_carries_on_from_where_the_last_check_stopped(engine, size):
    add(engine, RING_AB, 6)
    _, cp = batched(engine, RING_AB, size)
    add(engine, RING_AB, 5, "more")
    got = batched(engine, RING_AB, size, cp)
    assert got == reference(engine, RING_AB, cp) and got[0] is None and got[1].seq == 11
    with Session(engine) as s:  # an edit inside the part already trusted is not seen by an incremental pass (a full pass is needed)
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 2).values(action="tampered"))
        s.commit()
    assert batched(engine, RING_AB, size, cp)[0] is None
    assert batched(engine, RING_AB, size)[0] == 2


@pytest.mark.parametrize(("n", "size"), [(10, 4), (8, 4), (9, 3), (1, 5), (0, 5), (25, 1000)])
def test_no_query_reads_more_than_one_batch(engine, n, size):
    add(engine, RING_AB, n)
    seen: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def spy(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        if "FROM audit_event" in statement:
            seen.append(statement)

    assert batched(engine, RING_AB, size)[0] is None
    assert seen and all("LIMIT" in s for s in seen), "every read of the chain is bounded"
    assert len(seen) <= math.ceil(n / size) + 1, "one query per batch, plus at most one that finds the end"


def test_the_batch_size_has_a_sensible_default_and_cannot_be_zero(engine):
    assert VERIFY_BATCH >= 1000
    add(engine, RING_AB, 4)
    for bad_size in (0, -3):
        assert batched(engine, RING_AB, bad_size) == reference(engine, RING_AB)
