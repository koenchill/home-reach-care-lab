"""Load and soak test for the read endpoints (OPS-10). Standard library only, so it runs from anywhere that can reach the API.

    HOMEREACH_LOAD_TOKEN=... python scripts/load_test.py --base-url https://staging.example --rps 20 --duration 600 --warmup 30

SYNTHETIC DATA ONLY. Run it against a development or staging environment that holds synthetic data, never against production or
real patient data. A non-loopback address is refused unless `--allow-remote` is given, so a mistyped URL is not a load test of
the wrong system.

How it measures:

- **Open loop.** Requests are *scheduled* at a fixed arrival rate, whether or not earlier ones have finished. Latency is measured
  from the scheduled time, so when the server falls behind the queueing shows up as latency (a closed-loop tool would quietly send
  fewer requests and report a flattering p95: "coordinated omission"). `service_ms` is the time from the actual send, for comparison.
- **Warm-up** is excluded. Results are also given per window (default 60 s) so a soak shows drift (rising latency or errors over time).
- **Error rate** is network failures, timeouts and 5xx, the same definition as the availability SLI (`api_availability`).
  `429` is counted separately and is not an error; 401, 403 and 404 mean the test itself is wrong, and make the run *invalid*
  rather than passing on a stream of fast refusals.
- **Verdict** against the SLOs in `docs/observability.md`: p95 under 500 ms (`--slo-p95-ms`) and error rate under 0.1% (`--slo-error-rate`).

What it does not cover: commands (booking, cancelling, check-in), scoring, ingestion and the outbox. It sends no writes, so it cannot
use up slots or change data. The agreed load itself is a decision (human gate H0.8); this tool takes it as `--rps` and `--duration`.

Exit status: 0 pass, 1 fail, 2 invalid run or misuse. The JSON report is on standard output, a short summary on standard error.
"""

from __future__ import annotations

import argparse
import http.client
import json
import math
import os
import sys
import threading
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

DEFAULT_MIX = {"workspace": 2, "referral": 5, "slots": 3}
PATHS = {"workspace": "/api/v1/workspace", "referral": "/api/v1/referrals/{id}", "slots": "/api/v1/referrals/{id}/slots"}
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
MAX_IDS = 20


@dataclass(frozen=True)
class Sample:
    endpoint: str
    scheduled: float  # seconds after the start of the run
    lag_ms: float  # actual send minus scheduled
    service_ms: float
    latency_ms: float  # from the scheduled time to the end of the response
    status: int  # 0 = network failure or timeout

    @property
    def kind(self) -> str:
        if self.status == 0 or self.status >= 500:
            return "error"
        if self.status == 429:
            return "rate_limited"
        if self.status >= 400:
            return "client_error"
        return "ok"


def parse_mix(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for part in text.split(","):
        name, _, weight = part.partition("=")
        name = name.strip()
        if name not in PATHS or not weight.strip().isdigit() or int(weight) < 1:
            raise ValueError(f"--mix wants name=weight pairs from {', '.join(PATHS)} with whole weights of at least 1")
        out[name] = int(weight)
    if not out:
        raise ValueError("--mix is empty")
    return out


def percentile(values: list[float], p: float) -> float:
    """Nearest-rank percentile; 0 for no data."""
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def build_plan(mix: dict[str, int], ids: list[str], total: int) -> list[tuple[str, str]]:
    """The deterministic sequence of (endpoint, path) for `total` requests: weights expanded and cycled, referral ids in turn."""
    cycle = [name for name, weight in mix.items() for _ in range(weight)]
    plan, turn = [], 0
    for i in range(total):
        name = cycle[i % len(cycle)]
        path = PATHS[name]
        if "{id}" in path:
            path = path.replace("{id}", urllib.parse.quote(ids[turn % len(ids)], safe=""))
            turn += 1
        plan.append((name, path))
    return plan


def make_sender(base_url: str, token: str | None, timeout: float) -> Callable[[str], int]:
    """One keep-alive connection per thread, like a browser. Returns the HTTP status, or 0 on a network failure or timeout."""
    parts = urllib.parse.urlsplit(base_url)
    local = threading.local()
    headers = {"accept": "application/json"}
    if token:
        headers["authorization"] = f"Bearer {token}"

    def connect() -> http.client.HTTPConnection:
        cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        return cls(parts.hostname or "localhost", parts.port, timeout=timeout)

    def attempt(path: str) -> tuple[int, bool]:
        """(status, stale): `stale` is True when a connection we had used before was found closed before any answer came."""
        conn = getattr(local, "conn", None)
        reused = conn is not None
        conn = conn or connect()
        local.conn = conn
        try:
            conn.request("GET", parts.path.rstrip("/") + path, headers=headers)
            resp = conn.getresponse()
            resp.read()
            return resp.status, False
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            local.conn = None
            # A server closes an idle keep-alive connection without telling the client (uvicorn: after 5 seconds), so the first request
            # on it fails at once. Browsers retry that one time on a new connection; counting it as a service error would
            # make the run measure the load generator's connection reuse, not the service. A timeout is NOT retried.
            stale = reused and isinstance(exc, (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError))
            return 0, stale

    def send(path: str) -> int:
        """GET only: a retry after a closed connection is safe because a GET has no effect. A write mix must not reuse this."""
        status, stale = attempt(path)
        if stale:
            status, _ = attempt(path)
        return status

    return send


def run_load(send: Callable[[str], int], plan: list[tuple[str, str]], *, rps: float, workers: int,
             clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep) -> list[Sample]:
    """Open loop: request i is due at i/rps after the start, and is dispatched then regardless of how many are still in flight."""
    samples: list[Sample] = []
    lock = threading.Lock()
    start = clock()

    def task(endpoint: str, path: str, due: float) -> None:
        began = clock()
        status = send(path)
        ended = clock()
        s = Sample(endpoint, due, (began - start - due) * 1000, (ended - began) * 1000, (ended - start - due) * 1000, status)
        with lock:
            samples.append(s)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, (endpoint, path) in enumerate(plan):
            due = i / rps
            wait = start + due - clock()
            if wait > 0:
                sleep(wait)
            pool.submit(task, endpoint, path, due)
    return samples


def _stats(samples: list[Sample]) -> dict[str, Any]:
    lat = [s.latency_ms for s in samples]
    counts = Counter(s.kind for s in samples)
    n = len(samples)
    return {
        "requests": n, "errors": counts["error"], "rate_limited": counts["rate_limited"], "client_errors": counts["client_error"],
        "error_rate": counts["error"] / n if n else 0.0,
        "latency_ms": {"p50": round(percentile(lat, 50), 1), "p95": round(percentile(lat, 95), 1),
                       "p99": round(percentile(lat, 99), 1), "max": round(max(lat, default=0.0), 1)},
        "service_p95_ms": round(percentile([s.service_ms for s in samples], 95), 1),
    }


def summarize(samples: list[Sample], *, warmup: float, window: float, slo_p95_ms: float, slo_error_rate: float, rps: float) -> dict[str, Any]:
    kept = [s for s in samples if s.scheduled >= warmup]
    overall = _stats(kept)
    by_endpoint = {name: _stats([s for s in kept if s.endpoint == name]) for name in sorted({s.endpoint for s in kept})}
    windows = []
    for k in sorted({int((s.scheduled - warmup) // window) for s in kept}):
        w = [s for s in kept if int((s.scheduled - warmup) // window) == k]
        windows.append({"from_s": round(k * window, 1), **{key: _stats(w)[key] for key in ("requests", "errors", "error_rate", "latency_ms")}})
    lag_p95 = round(percentile([s.lag_ms for s in kept], 95), 1)
    status = Counter(str(s.status) for s in kept)
    problems = []
    if not kept:
        verdict = "invalid"
        problems.append("no requests were measured")
    elif overall["client_errors"] / overall["requests"] > 0.01:
        verdict = "invalid"
        problems.append("more than 1% of responses were 4xx other than 429 (check the token, its role and the referral ids): "
                        "the run measured refusals, not the service")
    else:
        failed = []
        if overall["latency_ms"]["p95"] > slo_p95_ms:
            failed.append(f"p95 {overall['latency_ms']['p95']} ms is over {slo_p95_ms} ms")
        if overall["error_rate"] > slo_error_rate:
            failed.append(f"error rate {overall['error_rate']:.4f} is over {slo_error_rate}")
        verdict = "fail" if failed else "pass"
        problems.extend(failed)
    if lag_p95 > 100:
        problems.append(f"requests started {lag_p95} ms late at p95: the load generator or the server could not keep up with {rps} requests per second")
    return {"verdict": verdict, "problems": problems, "overall": overall, "by_endpoint": by_endpoint, "windows": windows,
            "status_counts": dict(sorted(status.items())), "schedule_lag_p95_ms": lag_p95,
            "slo": {"p95_ms": slo_p95_ms, "error_rate": slo_error_rate}}


def discover_ids(send_json: Callable[[str], tuple[int, Any]]) -> list[str]:
    status, body = send_json(PATHS["workspace"])
    if status != 200 or not isinstance(body, dict):
        return []
    return [str(r["id"]) for r in body.get("queue", []) if isinstance(r, dict) and "id" in r][:MAX_IDS]


def _fetch_json(base_url: str, token: str | None, timeout: float) -> Callable[[str], tuple[int, Any]]:
    parts = urllib.parse.urlsplit(base_url)

    def get(path: str) -> tuple[int, Any]:
        cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        conn = cls(parts.hostname or "localhost", parts.port, timeout=timeout)
        try:
            conn.request("GET", parts.path.rstrip("/") + path, headers={"accept": "application/json", **({"authorization": f"Bearer {token}"} if token else {})})
            resp = conn.getresponse()
            text = resp.read().decode("utf-8", "replace")
            try:
                return resp.status, json.loads(text)
            except ValueError:
                return resp.status, None
        except (OSError, http.client.HTTPException):
            return 0, None
        finally:
            conn.close()

    return get


def main(argv: list[str] | None = None, *, out: Any = None, err: Any = None, env: dict[str, str] | None = None) -> int:
    out, err, env = out or sys.stdout, err or sys.stderr, os.environ if env is None else env
    p = argparse.ArgumentParser(prog="load_test.py", description="Open-loop load and soak test for the read endpoints. Synthetic data only.")
    p.add_argument("--base-url", required=True)
    p.add_argument("--rps", type=float, required=True, help="arrival rate, requests per second")
    p.add_argument("--duration", type=float, required=True, help="seconds measured, after the warm-up")
    p.add_argument("--warmup", type=float, default=10.0, help="seconds sent first and not measured")
    p.add_argument("--window", type=float, default=60.0, help="seconds per row of the over-time table")
    p.add_argument("--workers", type=int, default=64, help="most requests in flight at once")
    p.add_argument("--timeout", type=float, default=10.0)
    p.add_argument("--mix", default=",".join(f"{k}={v}" for k, v in DEFAULT_MIX.items()), help="endpoint=weight list")
    p.add_argument("--referral-ids", default="", help="comma list; by default taken from the workspace queue")
    p.add_argument("--token-env", default="HOMEREACH_LOAD_TOKEN", help="environment variable holding a bearer token (never on the command line)")
    p.add_argument("--slo-p95-ms", type=float, default=500.0)
    p.add_argument("--slo-error-rate", type=float, default=0.001)
    p.add_argument("--allow-remote", action="store_true", help="permit a non-loopback address (staging)")
    try:
        a = p.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2

    def misuse(message: str) -> int:
        print(f"error: {message}", file=err)
        return 2

    try:
        mix = parse_mix(a.mix)
    except ValueError as exc:
        return misuse(str(exc))
    parts = urllib.parse.urlsplit(a.base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return misuse("--base-url must be an http or https address")
    if parts.hostname not in LOOPBACK and not a.allow_remote:
        return misuse("refusing a non-loopback address without --allow-remote (synthetic data only; never production)")
    if a.rps <= 0 or a.duration <= 0 or a.warmup < 0 or a.window <= 0 or a.workers < 1:
        return misuse("--rps, --duration, --window and --workers must be positive and --warmup not negative")
    token = env.get(a.token_env) or None
    if token is None:
        print(f"note: {a.token_env} is not set; requests go out unauthenticated and will be refused", file=err)

    ids = [i.strip() for i in a.referral_ids.split(",") if i.strip()]
    if not ids and any("{id}" in PATHS[name] for name in mix):
        ids = discover_ids(_fetch_json(a.base_url, token, a.timeout))
        if not ids:
            return misuse("could not read any referral ids from the workspace (check the token and that the data is initialised); pass --referral-ids")

    total = int((a.warmup + a.duration) * a.rps)
    plan = build_plan(mix, ids, total)
    print(f"sending {total} requests at {a.rps}/s ({a.warmup:g}s warm-up, {a.duration:g}s measured) to {parts.netloc}", file=err)
    samples = run_load(make_sender(a.base_url, token, a.timeout), plan, rps=a.rps, workers=a.workers)
    report = summarize(samples, warmup=a.warmup, window=a.window, slo_p95_ms=a.slo_p95_ms, slo_error_rate=a.slo_error_rate, rps=a.rps)
    report["config"] = {"base_url": f"{parts.scheme}://{parts.netloc}", "rps": a.rps, "duration_s": a.duration, "warmup_s": a.warmup,
                        "workers": a.workers, "mix": mix, "referral_ids": len(ids)}
    print(json.dumps(report, indent=2, sort_keys=True), file=out)
    o = report["overall"]
    print(f"{report['verdict'].upper()}: p95 {o['latency_ms']['p95']} ms, p99 {o['latency_ms']['p99']} ms, error rate {o['error_rate']:.4f}, "
          f"{o['requests']} requests, {o['rate_limited']} rate limited", file=err)
    for problem in report["problems"]:
        print(f"  - {problem}", file=err)
    return {"pass": 0, "fail": 1}.get(report["verdict"], 2)


if __name__ == "__main__":
    raise SystemExit(main())
