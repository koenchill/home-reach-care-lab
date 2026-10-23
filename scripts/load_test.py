"""Load and soak test (OPS-10): reads, and bookings when asked. Standard library only, so it runs from anywhere that can reach the API.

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

Writes are OFF unless asked for. `--mix ...,book=1 --allow-writes` adds one command, the booking a coordinator makes: read the
referral's slots, take one, `POST /appointments` with an `Idempotency-Key`. A `book` sample is that whole action (slots read plus
booking), timed from its scheduled start. Each booking uses up one referral in the `ready` state and a slot, and the data stays changed
(`POST /workspace/reset` clears it in a test environment), so:
- only referrals whose id starts with `--book-prefix` (default `L-`, what `homereach.loadseed` writes) are booked; the run is refused
  if there are fewer of them than bookings planned, or more bookings than `--max-writes` (default 1000);
- a `409` (slot taken, or the referral already booked) is a *conflict*, counted and not an error; more than 10% of bookings
  conflicting makes the run invalid, because it measured the harness's slot choices. A ready referral with no feasible slot posts
  nothing and is *skipped*, counted on its own; more than half skipped makes the run invalid (it was mostly slot reads);
- a `429` on more than 5% of bookings makes the run invalid: the per-user command limit (`HOMEREACH_COMMAND_RATE_PER_MINUTE`,
  default 30) is what was measured. Raise it in the test environment, or use a lower booking rate;
- after a connection the server closed while idle, the booking is sent once more with the **same** `Idempotency-Key`, which the
  endpoint treats as the same request, so it cannot book twice.

What it does not cover: other commands (cancelling, check-in), scoring, ingestion and the outbox. The agreed load itself is a
decision (human gate H0.8); this tool takes it as `--rps` and `--duration`.

Exit status: 0 pass, 1 fail, 2 invalid run or misuse. The JSON report is on standard output, a short summary on standard error.
"""

from __future__ import annotations

import argparse
import http.client
import itertools
import json
import math
import os
import sys
import threading
import time
import urllib.parse
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

DEFAULT_MIX = {"workspace": 2, "referral": 5, "slots": 3}
PATHS = {"workspace": "/api/v1/workspace", "referral": "/api/v1/referrals/{id}", "slots": "/api/v1/referrals/{id}/slots",
         "book": "/api/v1/appointments"}  # for `book` the plan holds a referral id, not a path (see make_book_sender)
WRITES = frozenset({"book"})
LOOPBACK = {"localhost", "127.0.0.1", "::1"}
MAX_IDS = 20
DEFAULT_MAX_WRITES = 1000
MAX_CONFLICT_SHARE = 0.10  # of bookings: above this the run measured the harness's slot choices
MAX_WRITE_LIMITED_SHARE = 0.05  # of bookings: above this the run measured the per-user command limit
NOTHING_TO_BOOK = -1  # not an HTTP status: the referral was ready but had no feasible slot, so nothing was posted
MAX_SKIPPED_SHARE = 0.5  # of bookings: above this the run was mostly slot reads, not bookings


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
        if self.status == NOTHING_TO_BOOK:
            return "skipped"
        if self.status == 0 or self.status >= 500:
            return "error"
        if self.status == 429:
            return "rate_limited"
        if self.status == 409 and self.endpoint in WRITES:
            return "conflict"  # slot taken or nothing feasible: a business answer, not a service error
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


def planned_writes(mix: dict[str, int], total: int) -> int:
    """How many of the `total` requests of this mix are writes."""
    cycle = [name for name, weight in mix.items() for _ in range(weight)]
    return sum(1 for i in range(total) if cycle[i % len(cycle)] in WRITES)


def build_plan(mix: dict[str, int], ids: list[str], total: int, book_ids: list[str] | None = None) -> list[tuple[str, str]]:
    """The deterministic sequence of (endpoint, path) for `total` requests: weights expanded and cycled, referral ids in turn.
    A `book` request carries the id of a referral to book, each used once (the path is not a path); too few ids is an error."""
    cycle = [name for name, weight in mix.items() for _ in range(weight)]
    plan, turn, booked = [], 0, 0
    for i in range(total):
        name = cycle[i % len(cycle)]
        if name in WRITES:
            if booked >= len(book_ids or []):
                raise ValueError(f"the plan holds more bookings than the {len(book_ids or [])} referrals available to book")
            plan.append((name, (book_ids or [])[booked]))
            booked += 1
            continue
        path = PATHS[name]
        if "{id}" in path:
            path = path.replace("{id}", urllib.parse.quote(ids[turn % len(ids)], safe=""))
            turn += 1
        plan.append((name, path))
    return plan


class _Http:
    """One keep-alive connection per thread, like a browser."""

    def __init__(self, base_url: str, token: str | None, timeout: float) -> None:
        self.parts = urllib.parse.urlsplit(base_url)
        self.timeout = timeout
        self.local = threading.local()
        self.headers = {"accept": "application/json"}
        if token:
            self.headers["authorization"] = f"Bearer {token}"

    def _connect(self) -> http.client.HTTPConnection:
        cls = http.client.HTTPSConnection if self.parts.scheme == "https" else http.client.HTTPConnection
        return cls(self.parts.hostname or "localhost", self.parts.port, timeout=self.timeout)

    def attempt(self, method: str, path: str, body: bytes | None = None, extra: dict[str, str] | None = None) -> tuple[int, bytes, bool]:
        """(status, body, stale): status 0 on a network failure or timeout. `stale` is True when a connection we had used before was
        found closed before any answer came."""
        conn = getattr(self.local, "conn", None)
        reused = conn is not None
        conn = conn or self._connect()
        self.local.conn = conn
        try:
            conn.request(method, self.parts.path.rstrip("/") + path, body=body, headers={**self.headers, **(extra or {})})
            resp = conn.getresponse()
            return resp.status, resp.read(), False
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            self.local.conn = None
            # A server closes an idle keep-alive connection without telling the client (uvicorn: after 5 seconds), so the first request
            # on it fails at once. Browsers retry that one time on a new connection; counting it as a service error would
            # make the run measure the load generator's connection reuse, not the service. A timeout is NOT retried.
            stale = reused and isinstance(exc, (http.client.RemoteDisconnected, ConnectionResetError, ConnectionAbortedError, BrokenPipeError))
            return 0, b"", stale


def make_sender(base_url: str, token: str | None, timeout: float) -> Callable[[str], int]:
    """GET requests. Returns the HTTP status, or 0 on a network failure or timeout."""
    client = _Http(base_url, token, timeout)

    def send(path: str) -> int:
        """GET only: a retry after a closed connection is safe because a GET has no effect. A write must not use this."""
        status, _, stale = client.attempt("GET", path)
        if stale:
            status, _, _ = client.attempt("GET", path)
        return status

    return send


def make_book_sender(base_url: str, token: str | None, timeout: float) -> Callable[[str], int]:
    """The booking a coordinator makes, for the referral id given: read its slots, take one, `POST /appointments`. Returns the status of
    the booking (or of the slots read if that failed). Slots are taken in turn, so requests in flight at the same moment ask for
    different ones. A referral no longer `ready` answers 409, like a taken slot: a conflict, not an error. A ready referral with no
    feasible slot returns NOTHING_TO_BOOK: nothing is posted, and it is counted as skipped (not a conflict, not an error).
    The booking is retried once, with the same `Idempotency-Key`, only after a connection the server had closed while idle."""
    client = _Http(base_url, token, timeout)
    counter, lock, run_id = itertools.count(), threading.Lock(), uuid.uuid4().hex[:12]

    def book(referral_id: str) -> int:
        slots_path = PATHS["slots"].replace("{id}", urllib.parse.quote(referral_id, safe=""))
        status, data, stale = client.attempt("GET", slots_path)
        if stale:
            status, data, _ = client.attempt("GET", slots_path)
        if status != 200:
            return status
        try:
            body = json.loads(data)
            slots, version = body.get("slots") or [], body["referral_version"]
        except (ValueError, KeyError, AttributeError):
            return 0  # an answer that cannot be read is a service problem
        if not body.get("ready"):
            return 409  # someone else got there first: a conflict
        if not slots:
            return NOTHING_TO_BOOK  # this referral has no feasible slot: nothing to post, and not a statement about the service
        with lock:
            n = next(counter)
        slot = slots[n % len(slots)]
        try:
            payload = json.dumps({"referral_id": referral_id, "clinician_id": slot["clinician_id"], "start": slot["start"],
                                  "expected_referral_version": version, "rationale": "Load test booking (synthetic data)."}).encode()
        except (KeyError, TypeError):
            return 0
        extra = {"content-type": "application/json", "idempotency-key": f"load-{run_id}-{n}"}
        status, _, stale = client.attempt("POST", PATHS["book"], payload, extra)
        if stale:
            status, _, _ = client.attempt("POST", PATHS["book"], payload, extra)
        return status

    return book


def run_load(send: Callable[[str], int], plan: list[tuple[str, str]], *, rps: float, workers: int,
             clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
             send_write: Callable[[str], int] | None = None) -> list[Sample]:
    """Open loop: request i is due at i/rps after the start, and is dispatched then regardless of how many are still in flight.
    Writes in the plan go to `send_write` (given the referral id), everything else to `send` (given the path)."""
    if send_write is None and any(endpoint in WRITES for endpoint, _ in plan):
        raise ValueError("the plan holds writes and no write sender was given")
    samples: list[Sample] = []
    lock = threading.Lock()
    start = clock()

    def task(endpoint: str, path: str, due: float) -> None:
        began = clock()
        status = send_write(path) if endpoint in WRITES and send_write else send(path)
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
        "conflicts": counts["conflict"], "skipped": counts["skipped"],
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
    elif (writes := [s for s in kept if s.endpoint in WRITES]) and sum(s.kind == "rate_limited" for s in writes) / len(writes) > MAX_WRITE_LIMITED_SHARE:
        verdict = "invalid"
        problems.append(f"more than {MAX_WRITE_LIMITED_SHARE:.0%} of bookings were refused with 429: the run measured the per-user command limit "
                        "(HOMEREACH_COMMAND_RATE_PER_MINUTE), not the system; raise it in the test environment or lower the booking rate")
    elif writes and sum(s.kind == "conflict" for s in writes) / len(writes) > MAX_CONFLICT_SHARE:
        verdict = "invalid"
        problems.append(f"more than {MAX_CONFLICT_SHARE:.0%} of bookings conflicted (a slot taken, or the referral already booked): the run "
                        "measured the harness's choice of slots; use more clinicians or referrals, or a lower booking rate")
    elif writes and sum(s.kind == "skipped" for s in writes) / len(writes) > MAX_SKIPPED_SHARE:
        verdict = "invalid"
        problems.append(f"more than {MAX_SKIPPED_SHARE:.0%} of bookings found no feasible slot and posted nothing: the run was mostly slot "
                        "reads; seed referrals that have slots, or drop `book` from the mix")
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


def discover_ready_ids(send_json: Callable[[str], tuple[int, Any]], need: int, prefix: str) -> list[str]:
    """Up to `need` ids of referrals in the `ready` state whose id starts with `prefix`, following the workspace's pages."""
    ids: list[str] = []
    cursor: str | None = None
    while len(ids) < need:
        path = PATHS["workspace"] + "?limit=200" + (f"&cursor={urllib.parse.quote(cursor, safe='')}" if cursor else "")
        status, body = send_json(path)
        if status != 200 or not isinstance(body, dict):
            break
        ids += [str(r["id"]) for r in body.get("queue", [])
                if isinstance(r, dict) and r.get("state") == "ready" and str(r.get("id", "")).startswith(prefix)]
        page = body.get("page")
        cursor = page.get("next_cursor") if isinstance(page, dict) else None
        if not cursor:
            break
    return ids[:need]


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
    p = argparse.ArgumentParser(prog="load_test.py", description="Open-loop load and soak test (reads; bookings only with --allow-writes). Synthetic data only.")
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
    p.add_argument("--allow-writes", action="store_true", help="permit a mix with `book`, which makes real bookings (synthetic data only)")
    p.add_argument("--max-writes", type=int, default=DEFAULT_MAX_WRITES, help="refuse a run that would make more bookings than this")
    p.add_argument("--book-prefix", default="L-", help="book only referrals whose id starts with this (default: what homereach.loadseed writes)")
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

    total = int((a.warmup + a.duration) * a.rps)
    writes = planned_writes(mix, total)
    if any(name in WRITES for name in mix):
        if not a.allow_writes:
            return misuse("this mix makes bookings, which change data and use up referrals and slots: add --allow-writes "
                          "(synthetic data only; in a test environment POST /workspace/reset clears it)")
        if a.max_writes < 1 or not a.book_prefix:
            return misuse("--max-writes must be at least 1 and --book-prefix must not be empty")
        if writes > a.max_writes:
            return misuse(f"this run would make {writes} bookings, more than --max-writes {a.max_writes}: lower the rate or duration, "
                          "or raise --max-writes on purpose")

    ids = [i.strip() for i in a.referral_ids.split(",") if i.strip()]
    if not ids and any("{id}" in PATHS[name] for name in mix):
        ids = discover_ids(_fetch_json(a.base_url, token, a.timeout))
        if not ids:
            return misuse("could not read any referral ids from the workspace (check the token and that the data is initialised); pass --referral-ids")
    book_ids: list[str] = []
    if writes:
        book_ids = discover_ready_ids(_fetch_json(a.base_url, token, a.timeout), writes, a.book_prefix)
        if len(book_ids) < writes:
            return misuse(f"this run would make {writes} bookings but only {len(book_ids)} referrals in the ready state with an id starting "
                          f"{a.book_prefix!r} were found (seed more with homereach.loadseed, or lower the rate or duration)")

    plan = build_plan(mix, ids, total, book_ids)
    print(f"sending {total} requests at {a.rps}/s ({a.warmup:g}s warm-up, {a.duration:g}s measured) to {parts.netloc}"
          + (f"; {writes} of them are BOOKINGS that change data" if writes else ""), file=err)
    samples = run_load(make_sender(a.base_url, token, a.timeout), plan, rps=a.rps, workers=a.workers,
                       send_write=make_book_sender(a.base_url, token, a.timeout) if writes else None)
    report = summarize(samples, warmup=a.warmup, window=a.window, slo_p95_ms=a.slo_p95_ms, slo_error_rate=a.slo_error_rate, rps=a.rps)
    report["config"] = {"base_url": f"{parts.scheme}://{parts.netloc}", "rps": a.rps, "duration_s": a.duration, "warmup_s": a.warmup,
                        "workers": a.workers, "mix": mix, "referral_ids": len(ids), "bookings_planned": writes}
    print(json.dumps(report, indent=2, sort_keys=True), file=out)
    o = report["overall"]
    print(f"{report['verdict'].upper()}: p95 {o['latency_ms']['p95']} ms, p99 {o['latency_ms']['p99']} ms, error rate {o['error_rate']:.4f}, "
          f"{o['requests']} requests, {o['rate_limited']} rate limited", file=err)
    for problem in report["problems"]:
        print(f"  - {problem}", file=err)
    return {"pass": 0, "fail": 1}.get(report["verdict"], 2)


if __name__ == "__main__":
    raise SystemExit(main())
