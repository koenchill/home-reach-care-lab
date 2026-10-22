# Load and soak testing (OPS-10)

Status: **harness built and tested; no capacity result exists.** The agreed load is a decision nobody has made (H0.8), and
nothing has been measured against realistic infrastructure (H2.1). The results table at the end is empty on purpose.

`scripts/load_test.py` is a standard-library Python script. It sends **read requests only** at a fixed arrival rate and reports
latency, errors and drift against the service objectives in `observability.md`.

**Synthetic data only.** Run it against a development or staging environment that holds synthetic data, never against production or
real patient data. It refuses a non-loopback address unless you pass `--allow-remote`.

## Running it

```
HOMEREACH_LOAD_TOKEN=<bearer token> python scripts/load_test.py \
    --base-url https://staging.example --allow-remote --rps 20 --duration 600 --warmup 30 > report.json
```

The token comes from the environment, never the command line, and is never written to the report. Use an ordinary staff role with
access to the workspace (for example a coordinator). The referral ids are read from the workspace queue unless you pass
`--referral-ids`. Options: `--mix workspace=2,referral=5,slots=3` (weights), `--window` (seconds per row of the over-time table),
`--workers` (most requests in flight), `--slo-p95-ms` (default 500) and `--slo-error-rate` (default 0.001).

Exit status: `0` pass, `1` fail, `2` invalid run or misuse. The JSON report goes to standard output and a short summary to standard error.

## How to read the result

- **Open loop.** Requests are *scheduled* at the arrival rate whether or not earlier ones have finished, and latency is measured
  from the scheduled time. A server that falls behind shows as rising latency. (A tool that waits for each reply before sending
  the next would send fewer requests and report a flattering p95.) `service_p95_ms` is the time from the actual send, for comparison.
  If `schedule_lag_p95_ms` is large the run says so: either the server or the machine running the test could not keep up. Run the
  generator on a machine that is not the one under test, and check its own CPU.
- **Errors** are network failures, timeouts and 5xx: the availability SLI's definition. **429** is counted separately and is not an error.
- **Invalid.** If more than 1% of replies are 4xx other than 429, the run is `invalid`, not a pass. A wrong token or role produces a fast
  stream of refusals that would otherwise look like a superb p95.
- **Windows.** The `windows` table gives requests, errors and latency per window. For a soak (hours), look for latency or errors that
  climb: leaks, pool exhaustion, a growing table, log volume. A flat table at the target load is the result you want.
- **Verdict** is `pass` when overall p95 is under the budget and the error rate is under the budget. It says nothing about CPU,
  memory, database connections or disk. Watch those from the platform and from `/metrics` while the test runs.

## What it does not cover

- **Commands.** Booking, cancelling, check-in, ingest and the outbox are not exercised: they change data and use up slots, and the
  database rate limiter makes a single test user a poor model of many users. A write mix needs a seeded environment that can be reset.
- **Scoring**, the downtime export and offline sync.
- **A realistic user population.** One token sends all the traffic. Per-user effects (the rate limit, caches) are not modelled.
- **Network and edge.** The edge (WAF, TLS termination, load balancer) is not built yet (OPS-8), so its limits are not part of any result.
- **Data volume.** Results are only meaningful at the data size you expect. A fresh workspace has a handful of referrals.

## Before the first real run

1. Decide the load (H0.8): peak requests per second, number of concurrent staff, the soak length. Record it with its owner.
2. Stand up staging with the production shape (PostgreSQL, the shared rate limiter, more than one API instance) and realistic data volume.
3. Run a short smoke (`--rps 5 --duration 60`) to prove the token and ids work. Then the agreed load for the agreed time.
4. Record the result below with the commit, the environment and the report file.

## Results

| Date | Commit | Environment | Load | p95 | Error rate | Verdict | Report |
| --- | --- | --- | --- | --- | --- | --- | --- |
| _none yet_ | | | | | | | |

## Evidence

`backend/tests/test_load_test.py`: the arithmetic and verdicts, the open-loop property (a slow server shows as latency, not as fewer
requests), refusal of a non-loopback address, the token staying out of the report, and a short real run over HTTP against the API
(including a bad token being `invalid`, not a pass).
