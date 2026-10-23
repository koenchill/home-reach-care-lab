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
