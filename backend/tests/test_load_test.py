"""The load and soak harness (OPS-10): its arithmetic, its refusals, and a short real run against the API over HTTP.
The harness itself lives in scripts/ (standard library only, so it runs anywhere); it is loaded here by path."""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from .apihelp import Env

_spec = importlib.util.spec_from_file_location("load_test", Path(__file__).resolve().parents[2] / "scripts" / "load_test.py")
assert _spec and _spec.loader
lt = importlib.util.module_from_spec(_spec)
sys.modules["load_test"] = lt  # dataclasses resolves its annotations through sys.modules
_spec.loader.exec_module(lt)


def sample(status: int = 200, latency: float = 50.0, scheduled: float = 1.0, endpoint: str = "workspace", lag: float = 0.0):
    return lt.Sample(endpoint, scheduled, lag, latency - lag, latency, status)


def summary(samples, **over):
    args = dict(warmup=0.0, window=60.0, slo_p95_ms=500.0, slo_error_rate=0.001, rps=10.0)
    return lt.summarize(samples, **{**args, **over})


# ---- arithmetic -----------------------------------------------------------------------------------------------------
def test_percentile_is_nearest_rank_and_safe_when_empty():
    assert lt.percentile([], 95) == 0.0
    assert lt.percentile([5.0], 99) == 5.0
    data = [float(i) for i in range(1, 101)]
    assert (lt.percentile(data, 50), lt.percentile(data, 95), lt.percentile(data, 99), lt.percentile(data, 100)) == (50.0, 95.0, 99.0, 100.0)
    assert lt.percentile([3.0, 1.0, 2.0], 50) == 2.0  # order does not matter


def test_mix_parsing_accepts_known_endpoints_and_rejects_the_rest():
    assert lt.parse_mix("workspace=1, referral=4") == {"workspace": 1, "referral": 4}
    for bad in ("", "nope=1", "workspace=0", "workspace=x", "workspace"):
        with pytest.raises(ValueError):
            lt.parse_mix(bad)


def test_the_plan_is_deterministic_weighted_and_rotates_referral_ids():
    plan = lt.build_plan({"workspace": 1, "referral": 2}, ["S-1", "S 2/x"], 6)
    assert [name for name, _ in plan] == ["workspace", "referral", "referral"] * 2
    assert [path for _, path in plan if "referrals" in path] == ["/api/v1/referrals/S-1", "/api/v1/referrals/S%202%2Fx"] * 2
    assert lt.build_plan({"workspace": 1, "referral": 2}, ["S-1", "S 2/x"], 6) == plan


# ---- the generator ----------------------------------------------------------------------------------------------------
def test_requests_are_scheduled_at_the_arrival_rate_whatever_the_server_does():
    now = [0.0]

    def sleep(s: float) -> None:
        now[0] += s

    seen: list[str] = []
    plan = lt.build_plan({"workspace": 1}, [], 20)
    samples = lt.run_load(lambda path: (seen.append(path), 200)[1], plan, rps=10.0, workers=4, clock=lambda: now[0], sleep=sleep)
    assert len(samples) == 20 and len(seen) == 20
    assert sorted(round(s.scheduled, 3) for s in samples) == [round(i / 10, 3) for i in range(20)]
    # (lag is not asserted here: the fake clock moves while pool threads start, so it measures the test, not the harness)


def test_a_slow_server_shows_up_as_latency_not_as_fewer_requests():
    """Open loop: one worker, 200 ms service time, 20 requests/s. A closed-loop tool would report ~200 ms. Measured from the
    scheduled time, the queue shows: later requests wait over a second."""
    def slow(_: str) -> int:
        time.sleep(0.2)
        return 200

    plan = lt.build_plan({"workspace": 1}, [], 10)
    samples = lt.run_load(slow, plan, rps=20.0, workers=1)
    assert len(samples) == 10
    worst = max(s.latency_ms for s in samples)
    assert worst > 1000 and max(s.service_ms for s in samples) < 600
    report = summary(samples, rps=20.0)
    assert report["overall"]["latency_ms"]["p95"] > 500 and report["verdict"] == "fail"
    assert report["schedule_lag_p95_ms"] > 100 and any("could not keep up" in p for p in report["problems"])


# ---- the verdict ----------------------------------------------------------------------------------------------------
def test_a_clean_fast_run_passes():
    r = summary([sample(latency=40 + i % 7) for i in range(200)])
    assert r["verdict"] == "pass" and r["problems"] == [] and r["overall"]["errors"] == 0


def test_slow_p95_fails_and_names_the_reason():
    r = summary([sample(latency=100)] * 90 + [sample(latency=900)] * 10)
    assert r["verdict"] == "fail" and any("p95" in p for p in r["problems"])


def test_5xx_timeouts_and_network_failures_are_errors_and_fail_the_error_budget():
    r = summary([sample()] * 995 + [sample(503), sample(0), sample(500), sample(502), sample(504)])
    assert r["overall"]["errors"] == 5 and r["verdict"] == "fail" and any("error rate" in p for p in r["problems"])
    ok = summary([sample()] * 2000 + [sample(500)])  # 1 in 2001 is under 0.1%
    assert ok["verdict"] == "pass"


def test_rate_limited_responses_are_counted_but_are_not_errors():
    r = summary([sample()] * 90 + [sample(429)] * 10)
    assert r["overall"]["rate_limited"] == 10 and r["overall"]["errors"] == 0 and r["verdict"] == "pass"


def test_a_run_of_refusals_is_invalid_rather_than_a_pass():
    r = summary([sample(401, latency=3)] * 100)
    assert r["verdict"] == "invalid" and "refusals" in r["problems"][0]
    assert summary([sample(404)] * 5 + [sample()] * 995)["verdict"] == "pass"  # an odd 404 is under the 1% tolerance
    assert summary([])["verdict"] == "invalid"


def test_warmup_is_excluded_and_windows_show_drift():
    early = [sample(latency=5000, scheduled=0.5)] * 20  # warm-up, would fail the run if counted
    first = [sample(latency=50, scheduled=2 + i * 0.01) for i in range(50)]
    second = [sample(latency=400, scheduled=12 + i * 0.01) for i in range(50)]
    r = summary(early + first + second, warmup=1.0, window=10.0)
    assert r["overall"]["requests"] == 100 and r["verdict"] == "pass"
    assert [w["from_s"] for w in r["windows"]] == [0.0, 10.0]
    assert r["windows"][0]["latency_ms"]["p95"] == 50 and r["windows"][1]["latency_ms"]["p95"] == 400


def test_endpoints_are_reported_separately():
    r = summary([sample(endpoint="workspace", latency=20)] * 10 + [sample(endpoint="slots", latency=300)] * 10)
    assert set(r["by_endpoint"]) == {"workspace", "slots"} and r["by_endpoint"]["slots"]["latency_ms"]["p50"] == 300


# ---- command line --------------------------------------------------------------------------------------------------
def cli(*args: str, env: dict[str, str] | None = None):
    out, err = io.StringIO(), io.StringIO()
    code = lt.main(list(args), out=out, err=err, env=env or {})
    return code, out.getvalue(), err.getvalue()


def test_misuse_is_refused_before_anything_is_sent():
    assert cli("--base-url", "http://127.0.0.1:1")[0] == 2  # missing --rps and --duration
    code, _, err = cli("--base-url", "http://staging.example.org", "--rps", "5", "--duration", "5")
    assert code == 2 and "--allow-remote" in err
    assert cli("--base-url", "ftp://localhost", "--rps", "5", "--duration", "5")[0] == 2
    assert cli("--base-url", "http://localhost", "--rps", "0", "--duration", "5")[0] == 2
    assert cli("--base-url", "http://localhost", "--rps", "5", "--duration", "5", "--mix", "bogus=1")[0] == 2


def test_the_token_comes_from_the_environment_and_is_never_in_the_report(monkeypatch: pytest.MonkeyPatch):
    seen: dict[str, object] = {}
    monkeypatch.setattr(lt, "_fetch_json", lambda base, token, timeout: (seen.setdefault("token", token), (lambda path: (200, {"queue": [{"id": "S-1"}]})))[1])
    monkeypatch.setattr(lt, "make_sender", lambda base, token, timeout: (lambda path: 200))
    code, out, err = cli("--base-url", "http://localhost:9", "--rps", "50", "--duration", "0.2", "--warmup", "0", env={"HOMEREACH_LOAD_TOKEN": "secret-token-value"})
    assert code == 0 and seen["token"] == "secret-token-value"
    assert "secret-token-value" not in out + err and json.loads(out)["verdict"] == "pass"


# ---- a short real run, over HTTP, against the API -------------------------------------------------------------------
@pytest.fixture
def served():
    import uvicorn

    env = Env()
    env.init()
    server = uvicorn.Server(uvicorn.Config(env.app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", env
    server.should_exit = True
    thread.join(10)


def test_a_real_run_against_the_api_reads_the_workspace_and_passes(served):
    base, env = served
    code, out, err = cli("--base-url", base, "--rps", "40", "--duration", "1", "--warmup", "0.25", "--window", "1",
                         env={"HOMEREACH_LOAD_TOKEN": env.token("coord")})
    report = json.loads(out)
    assert code in (0, 1), err  # pass, or (on a slow shared runner) fail the 500 ms budget; never invalid
    assert report["verdict"] in ("pass", "fail")
    assert report["overall"]["requests"] == 40 and report["overall"]["client_errors"] == 0 and report["overall"]["errors"] == 0
    assert set(report["by_endpoint"]) == {"workspace", "referral", "slots"} and report["config"]["referral_ids"] >= 1
    assert report["status_counts"] == {"200": 40}


def test_a_real_run_with_a_bad_token_is_invalid_not_a_pass(served):
    base, _ = served
    code, out, err = cli("--base-url", base, "--rps", "20", "--duration", "0.5", "--warmup", "0", "--referral-ids", "S-101",
                         env={"HOMEREACH_LOAD_TOKEN": "not.a.token"})
    assert code == 2 and json.loads(out)["verdict"] == "invalid" and "INVALID" in err


# ---- writes: the booking ---------------------------------------------------------------------------------------------------
def booking(status: int = 202, latency: float = 60.0, scheduled: float = 1.0):
    return sample(status, latency, scheduled, endpoint="book")


def test_the_mix_accepts_book_and_counts_the_writes_in_a_plan():
    assert lt.parse_mix("referral=3,book=1") == {"referral": 3, "book": 1}
    assert lt.planned_writes({"referral": 3, "book": 1}, 8) == 2 and lt.planned_writes({"referral": 1}, 100) == 0
    assert lt.planned_writes({"book": 1}, 0) == 0


def test_a_plan_gives_each_booking_its_own_referral_and_refuses_when_there_are_too_few():
    plan = lt.build_plan({"referral": 1, "book": 1}, ["R-1"], 6, ["L-1", "L-2", "L-3"])
    assert [(n, p) for n, p in plan if n == "book"] == [("book", "L-1"), ("book", "L-2"), ("book", "L-3")]
    assert [p for n, p in plan if n == "referral"] == ["/api/v1/referrals/R-1"] * 3
    with pytest.raises(ValueError, match="more bookings"):
        lt.build_plan({"book": 1}, [], 4, ["L-1", "L-2"])


def test_a_conflict_on_a_booking_is_counted_and_is_not_an_error_but_a_409_on_a_read_still_is_a_client_error():
    assert booking(409).kind == "conflict" and sample(409).kind == "client_error"
    r = summary([booking()] * 95 + [booking(409)] * 5)
    assert r["overall"]["conflicts"] == 5 and r["overall"]["errors"] == 0 and r["verdict"] == "pass"
    assert r["by_endpoint"]["book"]["conflicts"] == 5


def test_a_skipped_booking_is_counted_on_its_own_and_is_neither_a_conflict_nor_an_error():
    assert booking(lt.NOTHING_TO_BOOK).kind == "skipped"
    r = summary([booking()] * 70 + [booking(lt.NOTHING_TO_BOOK)] * 30)
    assert r["overall"]["skipped"] == 30 and r["overall"]["conflicts"] == 0 and r["overall"]["errors"] == 0
    assert r["by_endpoint"]["book"]["skipped"] == 30 and r["verdict"] == "pass"


def test_a_run_where_most_bookings_found_nothing_to_book_is_invalid_not_a_pass():
    r = summary([booking()] * 40 + [booking(lt.NOTHING_TO_BOOK)] * 60)
    assert r["verdict"] == "invalid" and "no feasible slot" in r["problems"][0]
    assert summary([booking()] * 50 + [booking(lt.NOTHING_TO_BOOK)] * 50)["verdict"] == "pass"  # exactly half is tolerated


def test_a_run_where_many_bookings_conflict_is_invalid_not_a_pass():
    r = summary([booking()] * 85 + [booking(409)] * 15)
    assert r["verdict"] == "invalid" and "conflicted" in r["problems"][0]
    assert summary([booking()] * 90 + [booking(409)] * 10)["verdict"] == "pass"  # exactly 10% is tolerated


def test_a_run_limited_by_the_command_limit_is_invalid_even_though_it_is_fast():
    r = summary([booking(latency=5)] * 90 + [booking(429, latency=3)] * 10)
    assert r["verdict"] == "invalid" and "429" in r["problems"][0] and "COMMAND_RATE" in r["problems"][0]
    assert summary([booking()] * 96 + [booking(429)] * 4)["verdict"] == "pass"
    # reads are never limited, so a few 429 among reads keep their old meaning (counted, not an error)
    assert summary([sample()] * 90 + [sample(429)] * 10)["verdict"] == "pass"


def test_a_booking_that_fails_is_an_error_and_a_slow_one_fails_the_budget():
    r = summary([booking()] * 995 + [booking(500)] * 5)
    assert r["overall"]["errors"] == 5 and r["verdict"] == "fail"
    assert summary([booking(latency=900)] * 10 + [sample(latency=50)] * 90)["verdict"] == "fail"


def test_writes_go_to_the_write_sender_with_the_referral_id_and_reads_to_the_read_sender():
    reads, writes = [], []
    plan = lt.build_plan({"workspace": 1, "book": 1}, [], 6, ["L-1", "L-2", "L-3"])
    samples = lt.run_load(lambda p: (reads.append(p), 200)[1], plan, rps=200.0, workers=4,
                          send_write=lambda rid: (writes.append(rid), 202)[1])
    assert sorted(writes) == ["L-1", "L-2", "L-3"] and reads == ["/api/v1/workspace"] * 3
    assert {s.endpoint: s.status for s in samples} == {"workspace": 200, "book": 202}
    with pytest.raises(ValueError, match="no write sender"):
        lt.run_load(lambda p: 200, plan, rps=10.0, workers=1)  # writes in the plan and nobody to send them


def test_ready_referrals_are_found_by_state_and_prefix_across_pages_and_only_as_many_as_needed():
    pages = {
        "/api/v1/workspace?limit=200": {"queue": [{"id": "L-1", "state": "ready"}, {"id": "L-2", "state": "on_hold"},
                                                  {"id": "S-1", "state": "ready"}], "page": {"next_cursor": "c 1"}},
        "/api/v1/workspace?limit=200&cursor=c%201": {"queue": [{"id": "L-3", "state": "ready"}, {"id": "L-4", "state": "ready"}],
                                                     "page": {"next_cursor": None}},
    }
    asked: list[str] = []

    def get(path: str):
        asked.append(path)
        return 200, pages[path]

    assert lt.discover_ready_ids(get, 10, "L-") == ["L-1", "L-3", "L-4"]  # fewer than wanted: all there are
    assert lt.discover_ready_ids(get, 1, "L-") == ["L-1"] and asked[-1] == "/api/v1/workspace?limit=200"  # stops once it has enough
    assert lt.discover_ready_ids(lambda p: (403, None), 5, "L-") == []


def test_writes_are_refused_unless_asked_for_and_nothing_is_read_or_sent(monkeypatch: pytest.MonkeyPatch):
    def boom(*_a, **_k):
        raise AssertionError("the harness touched the server")

    monkeypatch.setattr(lt, "_fetch_json", boom)
    monkeypatch.setattr(lt, "make_sender", boom)
    monkeypatch.setattr(lt, "make_book_sender", boom)
    base = ("--base-url", "http://127.0.0.1:9", "--rps", "5", "--duration", "2", "--warmup", "0", "--mix", "book=1")
    code, _, err = cli(*base, env={"HOMEREACH_LOAD_TOKEN": "t"})
    assert code == 2 and "--allow-writes" in err
    code, _, err = cli(*base, "--allow-writes", "--max-writes", "5", env={"HOMEREACH_LOAD_TOKEN": "t"})
    assert code == 2 and "10 bookings" in err and "--max-writes 5" in err
    assert cli(*base, "--allow-writes", "--book-prefix", "", env={"HOMEREACH_LOAD_TOKEN": "t"})[0] == 2
    assert cli(*base, "--allow-writes", "--max-writes", "0", env={"HOMEREACH_LOAD_TOKEN": "t"})[0] == 2


def test_a_run_with_too_few_referrals_to_book_is_refused_before_any_booking(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(lt, "_fetch_json", lambda *a: (lambda p: (200, {"queue": [{"id": "L-1", "state": "ready"}], "page": {}})))
    monkeypatch.setattr(lt, "make_book_sender", lambda *a: (_ for _ in ()).throw(AssertionError("a booking was prepared")))
    code, _, err = cli("--base-url", "http://127.0.0.1:9", "--rps", "5", "--duration", "2", "--warmup", "0", "--mix", "book=1",
                       "--allow-writes", env={"HOMEREACH_LOAD_TOKEN": "t"})
    assert code == 2 and "10 bookings but only 1 referrals" in err and "'L-'" in err


@pytest.fixture
def served_writes():
    import uvicorn

    env = Env(command_rate_per_minute=100000)  # the per-user command limit would otherwise be what a booking run measures
    env.init()
    for i in range(1, 5):
        env.add_ready_referral(f"S-90{i}")
    server = uvicorn.Server(uvicorn.Config(env.app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started
    yield f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}", env
    server.should_exit = True
    thread.join(10)


def appointments(env) -> list:
    from homereach.persistence import models as M

    with env.session() as s:
        return [(a.referral_id, a.state) for a in s.query(M.Appointment).all()]


def test_a_real_booking_run_books_each_referral_once_and_is_measured_as_a_booking(served_writes):
    base, env = served_writes
    before = appointments(env)
    code, out, err = cli("--base-url", base, "--rps", "5", "--duration", "1", "--warmup", "0", "--window", "1", "--mix", "book=1",
                         "--allow-writes", "--book-prefix", "S-", env={"HOMEREACH_LOAD_TOKEN": env.token("coord")})
    report = json.loads(out)
    assert code in (0, 1), err  # pass, or fail the 500 ms budget on a slow runner; never invalid
    assert report["config"]["bookings_planned"] == 5 and "BOOKINGS" in err
    book = report["by_endpoint"]["book"]
    assert book["requests"] == 5 and book["errors"] == 0 and book["conflicts"] == 0 and report["status_counts"] == {"202": 5}
    made = [row for row in appointments(env) if row not in before]
    assert len(made) == 5 and len({referral for referral, _ in made}) == 5  # one booking per referral, none twice


def test_a_mixed_run_reads_and_books_and_reports_both(served_writes):
    base, env = served_writes
    code, out, err = cli("--base-url", base, "--rps", "10", "--duration", "1", "--warmup", "0", "--window", "1",
                         "--mix", "referral=3,slots=1,book=1", "--allow-writes", "--book-prefix", "S-",
                         env={"HOMEREACH_LOAD_TOKEN": env.token("coord")})
    report = json.loads(out)
    assert code in (0, 1), err
    assert set(report["by_endpoint"]) == {"referral", "slots", "book"} and report["by_endpoint"]["book"]["requests"] == 2
    assert report["overall"]["errors"] == 0 and report["overall"]["client_errors"] == 0


def test_the_booking_is_retried_with_the_same_idempotency_key_only_after_a_connection_died(monkeypatch: pytest.MonkeyPatch):
    """The server takes the first POST and closes without answering (a reused connection dying mid-request). The retry carries the
    same Idempotency-Key, so the endpoint can recognise it as the same request."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    posts: list[tuple[str, dict]] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, {"ready": True, "referral_version": 3,
                             "slots": [{"clinician_id": "C-1", "start": "2026-01-05T14:00:00+00:00"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            posts.append((self.headers["idempotency-key"], body))
            if len(posts) == 1:
                self.close_connection = True  # no answer: the client sees the connection die
                return
            self._send(202, {"appointment": {}})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        book = lt.make_book_sender(f"http://127.0.0.1:{srv.server_address[1]}", "tok", 3.0)
        assert book("L-7") == 202
    finally:
        srv.shutdown()
    assert len(posts) == 2 and posts[0] == posts[1] and posts[0][0].startswith("load-")
    assert posts[0][1] == {"referral_id": "L-7", "clinician_id": "C-1", "start": "2026-01-05T14:00:00+00:00",
                           "expected_referral_version": 3, "rationale": "Load test booking (synthetic data)."}


def test_a_referral_with_nothing_to_book_is_skipped_not_a_conflict_and_not_a_request_for_a_nonexistent_slot():
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def do_GET(self):
            seen.append("GET")
            data = json.dumps({"ready": True, "referral_version": 1, "slots": []}).encode()
            self.send_response(200)
            self.send_header("content-length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            seen.append("POST")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        assert lt.make_book_sender(f"http://127.0.0.1:{srv.server_address[1]}", None, 3.0)("L-1") == lt.NOTHING_TO_BOOK
    finally:
        srv.shutdown()
    assert seen == ["GET"]  # nothing was posted


# ---- a connection the server closed while it sat idle (uvicorn does this after 5 seconds) -----------------------------------
def _closing_server():
    """Answers each connection once and then closes it WITHOUT saying so (no `Connection: close`), like a keep-alive timeout."""
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    seen = {"connections": 0, "requests": 0}

    def serve():
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            seen["connections"] += 1
            try:
                conn.recv(4096)
                seen["requests"] += 1
                conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 2\r\n\r\nok")
            finally:
                conn.close()

    threading.Thread(target=serve, daemon=True).start()
    return srv, seen


def test_a_connection_closed_by_the_server_while_idle_is_reopened_not_counted_as_an_error():
    srv, seen = _closing_server()
    try:
        send = lt.make_sender(f"http://127.0.0.1:{srv.getsockname()[1]}", None, 2.0)
        assert [send("/x") for _ in range(4)] == [200, 200, 200, 200]  # the 2nd to 4th find the old connection dead
        assert seen["requests"] == 4
    finally:
        srv.close()


def test_a_server_that_is_really_down_is_still_an_error():
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()  # nothing listens here now
    assert lt.make_sender(f"http://127.0.0.1:{port}", None, 1.0)("/x") == 0
