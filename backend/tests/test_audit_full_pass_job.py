"""The full audit-chain pass as a scheduled job (OPS-5): the job stores its result, the scrape in `job` mode never reads the chain from
its start, and a job that stops running reads as "not measured", never as healthy."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import create_engine, delete, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from homereach.api.settings import Settings
from homereach.audit import fullpass
from homereach.audit.chain import Checkpoint
from homereach.observability import measure
from homereach.persistence import models as M
from homereach.persistence.audit_sink import SqlAuditSink
from homereach.security.keyring import KeyRing

from .apihelp import NOW, Env
from .test_metrics import AUTH, TOKEN, sample

DEV_KEY = b"dev-only-audit-key"  # what `Settings()` uses when no key is configured: the job's default ring in these tests
RING = KeyRing("audit", [("a", b"a" * 32)], "a")


@pytest.fixture
def engine():
    e = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    M.Base.metadata.create_all(e)
    return e


def add(engine, sink, n: int, label: str = "x") -> None:
    with Session(engine) as s:
        for i in range(n):
            sink.append(s, kind="read", actor="u", tenant="t1", action=f"{label}{i}", purpose="operations", result="allow", correlation_id="c")
        s.commit()


def job(engine, sink, now=NOW):
    with Session(engine, expire_on_commit=False) as s:
        return fullpass.run(s, sink, now)


def edit(engine, seq: int, **values) -> None:
    with Session(engine) as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == seq).values(**values))
        s.commit()


# ---- the job ---------------------------------------------------------------------------------------------------------------
def test_a_pass_over_an_intact_chain_stores_where_it_got_to_and_when(engine):
    sink = SqlAuditSink(RING)
    with Session(engine) as s:
        assert fullpass.latest(s) is None  # nothing has run
    add(engine, sink, 12)
    res = job(engine, sink, NOW)
    assert (res.seq, res.bad, res.finished_at) == (12, 0, NOW)
    add(engine, sink, 3)
    later = NOW + timedelta(hours=6)
    res = job(engine, sink, later)
    assert (res.seq, res.bad, res.finished_at) == (15, 0, later)
    with Session(engine) as s:
        assert fullpass.latest(s) == res


def test_a_pass_over_an_empty_chain_is_a_result_not_an_absence(engine):
    res = job(engine, SqlAuditSink(RING))
    assert (res.seq, res.bad) == (0, 0)


def test_a_pass_finds_an_edit_to_an_old_record_and_does_not_move_the_verified_position(engine):
    sink = SqlAuditSink(RING)
    add(engine, sink, 10)
    assert job(engine, sink).seq == 10
    edit(engine, 3, actor="mallory")
    add(engine, sink, 2)
    later = NOW + timedelta(hours=6)
    res = job(engine, sink, later)
    assert (res.bad, res.seq, res.finished_at) == (3, 10, later)  # the failure is stamped; the position is the last clean one
    with Session(engine) as s:
        assert fullpass.latest(s) == res


def test_a_clean_pass_after_a_repair_clears_the_stored_failure(engine):
    sink = SqlAuditSink(RING)
    add(engine, sink, 6)
    with Session(engine) as s:
        original = s.get(M.AuditEventRow, 2).actor
    edit(engine, 2, actor="mallory")
    assert job(engine, sink).bad == 2
    edit(engine, 2, actor=original)
    assert job(engine, sink, NOW + timedelta(hours=1)).bad == 0


def test_the_position_can_be_rebuilt_from_the_record_itself(engine):
    sink = SqlAuditSink(RING)
    add(engine, sink, 9)
    with Session(engine) as s:
        _, cp = sink.verify_since(s, Checkpoint())
        assert sink.checkpoint_at(s, 9) == cp
        assert sink.checkpoint_at(s, 0) == Checkpoint()
        assert sink.checkpoint_at(s, 10) is None  # no such record
        assert SqlAuditSink(KeyRing("audit", [("z", b"z" * 32)], "z")).checkpoint_at(s, 9) is None  # sealed by a key this ring lacks


# ---- the command line ------------------------------------------------------------------------------------------------------
@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    url = f"sqlite+pysqlite:///{tmp_path / 'chain.db'}"
    e = create_engine(url)
    M.Base.metadata.create_all(e)
    monkeypatch.delenv("HOMEREACH_DATABASE_URL", raising=False)
    monkeypatch.delenv("HOMEREACH_KEY_SOURCE", raising=False)
    add(e, SqlAuditSink(DEV_KEY), 5)
    yield url, e
    e.dispose()


def test_the_command_reports_by_exit_status_and_stores_the_result(cli_db, capsys):
    url, e = cli_db
    assert fullpass.main(["status", "--database-url", url]) == 1  # nothing has run
    assert fullpass.main(["run", "--database-url", url]) == 0
    assert "verified through record 5" in capsys.readouterr().out
    assert fullpass.main(["status", "--database-url", url]) == 0
    edit(e, 2, actor="mallory")
    assert fullpass.main(["run", "--database-url", url]) == 1
    assert "record 2" in capsys.readouterr().err
    assert fullpass.main(["status", "--database-url", url]) == 1


def test_a_pass_that_cannot_run_exits_with_2_and_leaks_no_message(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("HOMEREACH_DATABASE_URL", raising=False)
    assert fullpass.main(["run"]) == 2  # no database named
    url = f"sqlite+pysqlite:///{tmp_path / 'empty.db'}"  # a database with no tables
    assert fullpass.main(["run", "--database-url", url]) == 2
    err = capsys.readouterr().err
    assert "could not run" in err and "empty.db" not in err and "no such table" not in err


# ---- the scrape in job mode ------------------------------------------------------------------------------------------------
class Scrape:
    def __init__(self, **settings) -> None:
        self.env = Env(metrics_token=TOKEN, audit_full_pass="job", **settings)
        self.sink = self.env.app.state.audit_sink
        self.clock = {"t": 1000.0}
        self.env.app.state.measurements._mono = lambda: self.clock["t"]
        self.starts: list[int] = []  # where each verification made by a SCRAPE began (the job's own passes are not counted)
        self.in_job = False
        real = self.sink.verify_since

        def spy(session, after):
            if not self.in_job:
                self.starts.append(after.seq)
            return real(session, after)

        self.sink.verify_since = spy

    def text(self) -> str:
        self.clock["t"] += measure.CACHE_SECONDS + 1
        r = self.env.client.get("/metrics", headers=AUTH)
        assert r.status_code == 200
        return r.text

    def records(self, n: int) -> None:
        with self.env.session() as s:
            for i in range(n):
                self.sink.append(s, kind="read", actor="u", tenant="t1", action=f"a{i}", purpose="operations", result="allow",
                                 correlation_id="c")
            s.commit()

    def job(self, now=None):
        self.in_job = True
        try:
            with self.env.session() as s:
                return fullpass.run(s, self.sink, now or self.env.now)
        finally:
            self.in_job = False


def measured(text: str) -> float | None:
    return sample(text, "homereach_sli_measured", sli="audit_chain_integrity")


def test_without_a_job_result_nothing_is_read_and_the_sli_is_not_measured():
    sc = Scrape()
    sc.records(40)
    text = sc.text()
    assert measured(text) == 0
    assert sample(text, "homereach_audit_chain_failures") is None and sample(text, "homereach_audit_chain_verified_seq") is None
    assert sample(text, "homereach_audit_full_pass_age_seconds") is None
    assert sc.starts == []  # the scrape did not read the chain, from the start or otherwise


def test_the_scrape_starts_from_the_jobs_position_and_never_from_the_start():
    sc = Scrape()
    sc.records(40)
    sc.job()
    text = sc.text()
    assert measured(text) == 1 and sample(text, "homereach_audit_chain_failures") == 0
    assert sample(text, "homereach_audit_chain_verified_seq") == 40
    assert sample(text, "homereach_audit_full_pass_age_seconds") == 0
    sc.records(5)  # new records are checked, from where the last check ended
    assert sample(sc.text(), "homereach_audit_chain_verified_seq") == 45
    sc.job()
    sc.records(1)
    assert sample(sc.text(), "homereach_audit_chain_verified_seq") == 46
    assert sc.starts and 0 not in sc.starts and sc.starts == sorted(sc.starts)


def test_a_restarted_process_does_not_redo_the_pass_either():
    sc = Scrape()
    sc.records(30)
    sc.job()
    sc.text()
    sc.env.app.state.measurements._checkpoint = Checkpoint()  # what a restart forgets
    sc.starts.clear()
    assert sample(sc.text(), "homereach_audit_chain_verified_seq") == 30
    assert sc.starts == [30]


def test_an_old_edit_is_left_to_the_job_and_then_reported_and_stays_reported():
    sc = Scrape()
    sc.records(20)
    sc.job()
    sc.text()
    with sc.env.session() as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 4).values(actor="mallory"))
        s.commit()
    assert sample(sc.text(), "homereach_audit_chain_failures") == 0  # the scrape trusts the job's position, as designed
    later = sc.env.now + timedelta(hours=1)
    assert sc.job(later).bad == 4
    text = sc.text()
    assert sample(text, "homereach_audit_chain_failures") == 1 and measured(text) == 1
    with sc.env.session() as s:  # repaired, and a clean pass follows: still reported until restart, as for a failure found in a scrape
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 4).values(actor="u"))
        s.commit()
    sc.job(later + timedelta(hours=1))
    assert sample(sc.text(), "homereach_audit_chain_failures") == 1


def test_a_record_the_job_verified_that_is_now_missing_is_a_failure():
    sc = Scrape()
    sc.records(10)
    sc.job()
    with sc.env.session() as s:  # the chain was cut back past the job's position
        s.execute(delete(M.AuditEventRow).where(M.AuditEventRow.seq > 7))
        s.commit()
    text = sc.text()
    assert sample(text, "homereach_audit_chain_failures") == 1 and measured(text) == 1


def test_a_record_after_the_jobs_position_that_breaks_the_chain_is_caught_by_the_scrape():
    sc = Scrape()
    sc.records(10)
    sc.job()
    sc.records(2)
    with sc.env.session() as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 12).values(actor="mallory"))
        s.commit()
    assert sample(sc.text(), "homereach_audit_chain_failures") == 1


def test_a_job_that_has_stopped_running_reads_as_not_measured_never_as_healthy():
    sc = Scrape()
    sc.records(10)
    sc.job()
    assert measured(sc.text()) == 1
    sc.env.now = sc.env.now + timedelta(hours=13)  # past the default 12-hour maximum age
    text = sc.text()
    assert measured(text) == 0
    assert sample(text, "homereach_audit_chain_failures") is None
    assert sample(text, "homereach_audit_full_pass_age_seconds") == 13 * 3600
    sc.job()  # it runs again
    assert measured(sc.text()) == 1


def test_a_failure_stays_reported_even_when_the_job_has_stopped():
    sc = Scrape()
    sc.records(10)
    with sc.env.session() as s:
        s.execute(update(M.AuditEventRow).where(M.AuditEventRow.seq == 3).values(actor="mallory"))
        s.commit()
    assert sc.job().bad == 3
    sc.env.now = sc.env.now + timedelta(days=3)
    assert sample(sc.text(), "homereach_audit_chain_failures") == 1  # old news is still bad news


def test_the_maximum_age_is_a_setting():
    sc = Scrape(audit_full_pass_max_age_hours=2)
    sc.records(5)
    sc.job()
    sc.env.now = sc.env.now + timedelta(hours=3)
    assert measured(sc.text()) == 0


def test_the_default_mode_is_unchanged_and_has_no_job_gauge():
    env = Env(metrics_token=TOKEN)
    assert env.settings.audit_full_pass == "scrape"
    env.init()
    text = env.client.get("/metrics", headers=AUTH).text
    assert measured(text) == 1 and sample(text, "homereach_audit_full_pass_age_seconds") is None


# ---- settings --------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("kw", [{"audit_full_pass": "sometimes"}, {"audit_full_pass": ""}, {"audit_full_pass_max_age_hours": 0}])
def test_bad_settings_fail_at_startup(kw):
    with pytest.raises(RuntimeError, match="AUDIT_FULL_PASS"):
        Settings(env="dev", **kw).validate_for_production()


def test_the_documented_defaults(monkeypatch):
    monkeypatch.delenv("HOMEREACH_AUDIT_FULL_PASS", raising=False)
    monkeypatch.delenv("HOMEREACH_AUDIT_FULL_PASS_MAX_AGE_HOURS", raising=False)
    s = Settings(env="dev")
    assert (s.audit_full_pass, s.audit_full_pass_max_age_hours) == ("scrape", 12)
