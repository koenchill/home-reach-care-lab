# Load and soak testing (OPS-10)

Status: **harness built and tested; no capacity result exists.** The pilot cap is 10 requests per second, bookings at most a
fifth, 25 concurrent staff, soak 60 minutes (`governance/owner-decisions.md`). That cap is not a capacity acceptance, and nothing
has been measured against realistic infrastructure (H2.1). H0.8 stays open until a run on the target database meets the cap. The results table at the end is empty on purpose. A first set of
**exploratory runs on one laptop** found five problems (fixed in code: concurrent reads refused, a stall under overload, the harness's own error, the whole-queue workspace, and per-clinician queries when reading slots) and one limit (open: the audit chain); they are in "What the first measurements found" and
are not capacity figures.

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

**Booking traffic (opt-in).** `--mix referral=5,slots=3,book=2 --allow-writes` adds `book`, the booking a coordinator makes: read the
referral's slots, take one, `POST /appointments` with an `Idempotency-Key`. One `book` sample is that whole action, timed from its
scheduled start (so it is two HTTP requests, one counted request in the plan). It **changes data**: each booking uses up one `ready`
referral and a slot, and stays until `POST /workspace/reset` (a test environment only). So:

- Only referrals whose id starts with `--book-prefix` (default `L-`, what `loadseed` writes) are booked, and the run is refused if there
  are fewer of them than bookings planned, or more bookings than `--max-writes` (default 1000). Seed enough: in the measurements below
  about half of a `loadseed` population (1,125 of 2,000) was `ready`, about a quarter of the ready ones had no feasible slot, and the
  booked ones are used up.
- A `409` (slot taken, referral already booked) is a **conflict**: counted, not an error. A ready referral with **no feasible slot posts
  nothing** and is **skipped**, counted on its own (it still cost a slots read). More than 10% conflicts, or more than half skipped, makes
  the run `invalid`; so does more than 5% `429`, because the per-user command limit (`HOMEREACH_COMMAND_RATE_PER_MINUTE`, default 30 a
  minute) is then what was measured. Raise it in the test environment.
- After a connection the server closed while idle, the booking is sent once more with the **same** `Idempotency-Key`, which the endpoint
  treats as the same request, so it cannot book twice.
- Writes are refused without `--allow-writes`; the loopback and `--allow-remote` rules are unchanged.

Exit status: `0` pass, `1` fail, `2` invalid run or misuse. The JSON report goes to standard output and a short summary to standard error.

## Data of a realistic size

A freshly initialised workspace has ten referrals, so a run against it measures an almost empty system. `homereach.loadseed` adds
fictional referrals and clinicians (ids `L-000001…` and `lc-0001…`, `source_system = "synthetic"`, opaque hashed patient references):

```
python -m homereach.loadseed --tenant t1 --referrals 2000 --clinicians 40          # same --seed, same rows
python -m homereach.loadseed --tenant t1 --referrals 2000 --staging                # staging runs with HOMEREACH_ENV=production
```

It refuses a tenant that holds any referral from a real source system, refuses to run twice (the workspace reset, which is not available
in production, clears it), refuses production settings without `--staging`, and does not call `workspace/initialize`. Size it to the
open queue you expect, not the biggest number you can type: every open referral is part of the workspace response (see below).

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

- **Commands other than booking.** Cancelling, check-in, ingest and the outbox are not exercised, and the database rate limiter makes a
  single test user a poor model of many users (raise the limit to run bookings at all).
- **Scoring**, the downtime export and offline sync.
- **A realistic user population.** One token sends all the traffic. Per-user effects (the rate limit, caches) are not modelled.
- **Network and edge.** The edge (WAF, TLS termination, load balancer) is not built yet (OPS-8), so its limits are not part of any result.
- **Data volume.** Results are only meaningful at the data size you expect. Use `loadseed` (above) and record how many referrals the run had.
- **A realistic write mix.** Booking is the only write, and slots are chosen in turn rather than as coordinators choose them, so
  contention for a popular slot is not modelled (in a probe of 119 bookings at four at a time, one was refused as infeasible).

## What the first measurements found

Exploratory, on one Windows laptop: one API process (`uvicorn`, one worker) against PostgreSQL 16 in Docker on the same machine, the load
generator on the same machine too (so it competed for the same CPU), 2,000 referrals and 40 clinicians from `loadseed`, development
tokens. **These are not capacity figures** and say nothing about the production shape; they show where the design bends.

**Defects found and fixed**

1. **Concurrent reads answered `409 version_conflict`.** Every request writes its authorisation decision to the audit chain, and the
   chain head was read with `SELECT … FOR UPDATE` on the head row. In PostgreSQL's default isolation a waiter wakes on the same unchanged
   row, takes the same next sequence number and fails on the primary key; the global error handler turned that into a 409 for a person who
   only read. Twelve simultaneous reads: nine refused. Fixed with a transaction-level advisory lock taken before the head is read
   (`persistence/audit_sink.py`); regression tests run 12 threads on PostgreSQL and check the chain is gapless and verifies. The
   existing PostgreSQL tests were all sequential, which is why this was not seen before.
2. **A server that could not recover from overload.** Past a certain arrival rate every request timed out, the health probe too, and the
   process stayed that way while load continued: requests that had opened a transaction held connections while they waited for a worker
   thread, and the ones holding the threads were waiting for a connection. Fixed by admission control (`api/admission.py`, settings
   `HOMEREACH_MAX_INFLIGHT` and `HOMEREACH_ADMISSION_WAIT_SECONDS`): at most half the pool's connections are worked on at once, the
   rest wait in the event loop holding nothing and are refused with `503 server_busy` after two seconds. A bounded wait on the audit lock
   (three seconds, then 503) is a second guard. After the change, 40 requests per second (above capacity) was answered, slowly, and the next run
   at 10 per second was normal again.
3. **The harness counted its own mistake as the server's.** The sender reused a connection that the server had closed while idle
   (uvicorn does so after five seconds) and recorded the failure as a service error, which made a healthy server look 0.7% unavailable.
   It now reopens once, as a browser does; a timeout or a server that is down is still an error.

4. **`GET /workspace` returned every open referral** (fixed in code, re-measured on PostgreSQL, see the table below). With 2,000 open referrals it took about 1.0 to 1.6 s and 668 KB per request, and one process served about one per second; at two per second it shed 47% of requests as `server_busy`. It is now paged: a keyset cursor over the same order (priority, waiting age, id), a default of 50 rows and a ceiling of 200 (`HOMEREACH_WORKSPACE_PAGE_SIZE`, `HOMEREACH_WORKSPACE_PAGE_MAX`), and the whole-queue counts, denominator and stale holds computed in SQL rather than by loading every referral. `tests/test_workspace_paging.py` bounds the database statements per page and checks the pages join without gaps or repeats. The page size stays 50, with a ceiling of 200 (`governance/owner-decisions.md`). It has not been checked against a real queue. `GET /referrals` uses the same cursor.
5. **Reading slots and booking cost queries in proportion to the roster** (fixed in code, measured on PostgreSQL). Building what the scheduler needs asked the database once per clinician, once per resource pool and once per appointment, so the work grew with clinicians times appointments. With the standard seed plus 60 clinicians a booking took 95 statements (35 with the standard seed alone). It now loads the tenant's in-flight appointments, with their referrals' place and equipment, in one query that the clinician and pool builders share, and booking builds only the clinician it is booking. A slots read takes 8 statements and a booking 30, whatever the roster or the number of appointments (`tests/test_scheduling_inputs.py`, which also checks the new code returns what the old code did, on randomised data). One deliberate difference: an appointment whose referral belongs to another tenant now counts as having an unknown place (the API cannot produce that row; row-level security already gave this answer on PostgreSQL).

   Measured on one laptop, PostgreSQL 16, 2,000 referrals, 30 sequential slots reads (the first page of 50 slots), no appointments in the data:

   | Clinicians | Before p50 / p95 | After p50 / p95 |
   | --- | --- | --- |
   | 40 | 110 / 118 ms | 47 / 62 ms |
   | 500 | 910 / 1091 ms | 90 / 108 ms |

   **What this does not show:** it is not a capacity figure and it has no appointments in it (`loadseed` does not create any), so the per-appointment part of the saving is shown by the statement counts, not by time. The read still takes longer with a bigger roster (47 to 90 ms from 40 to 500 clinicians): the rest is the scheduler's own enumeration in Python, which looks at every clinician. Narrowing the clinicians before enumerating (by region, language and service area) would reduce it further; not done, because it changes what is searched and needs the scheduler's rules checked.

6. **Reading a grant's uses back from the audit chain had no index** (found by reviewing the queries, not by a load run; fixed by migration 0011). The access review report reads every `emergency_access` record of the tenant's grant holders. Only `tenant` was indexed, which does not narrow anything for a single-tenant deployment, so the database scanned the whole chain. Every audited request adds a record, so that grows without bound. Measured on PostgreSQL 16 with 1,000,000 generated `audit_event` rows (one tenant, 300 actors, 0.1% emergency access; the hashes are placeholders, which does not matter for the plan):

   | | Plan | Pages read | Execution |
   | --- | --- | --- | --- |
   | Before | parallel sequential scan of all 1,000,000 rows | about 35,700 | 79 ms |
   | After (`ix_audit_event_tenant_kind_actor` on `tenant, kind, actor`) | index scan | about 1,000 | 4 ms |

   The index took 4 seconds to build and is 7 MB. It is built with `CREATE INDEX CONCURRENTLY`; a separate connection inserting a row every 20 ms during the build was never blocked (slowest insert 52 ms, 149 inserts). Downgrade and upgrade again both work. **What this does not show:** one query shape on generated data on one laptop; a real chain will have a different mix of kinds and actors, and the build time on a real chain will be longer (it is not blocking, but it competes for I/O, so run it off-peak). The index slows every audit append slightly (one more index to maintain); that cost was not measured separately.

**Limit found and not fixed (open, decision needed)**

| Finding | Evidence | Why it is not fixed here |
| --- | --- | --- |
| **One global audit chain means one writer at a time.** | Every request holds the chain lock from its first audit record to its commit, so the whole system, across tenants, has a ceiling on requests per second. In the first runs on this laptop, referral and slot reads passed at 25 and 30 requests per second (p95 about 125 to 140 ms) and were over capacity at 40. After the fixes above (a request holds the lock for less time) the same reads passed at 70 and failed at 80 with one API process, and **two processes did worse, not better** (fail at 100): the limit is the lock, not CPU. A prototype that appends just before the commit passed at 100 with one process and at 140 with two. See `adr/0008-audit-chain-throughput.md` for all the numbers, the options and what each changes. | Appending the audit records at the end of the request (to shorten the lock), or one chain per tenant, changes what the chain proves. The owner accepted leaving the chain as it is, with a trigger for revisiting (ADR-0008; `governance/owner-decisions.md`); the numbers will differ on the production database. |

First exploratory runs (referral and slot reads, 5:3, 20 s measured after a 5 s warm-up; **superseded** by the table in ADR-0008, taken after the scheduler fix, where the ceiling is about 70 per second):

| Offered load | p50 | p95 | Errors | Notes |
| --- | --- | --- | --- | --- |
| 10 per second | 22 ms | 72 ms | 0 | |
| 25 per second | 65 ms | 124 ms | 0 | |
| 30 per second | 79 ms | 138 ms | 0 | |
| 40 per second | seconds | seconds | 0 | over capacity: queueing, no collapse; recovered at the next run |

Before paging, the workspace read alone failed the p95 budget at one request per second (p50 1.0 s, p95 1.2 s) with 2,000 open referrals.

**The same exploratory setup after paging** (commit `9fb7e1f`; PostgreSQL 16 in a container, one API process, 2,000 open synthetic referrals
and 40 clinicians from `loadseed`, load generator on the same laptop, 20 s measured after a 5 s warm-up, first page only):

| Load | Mix | Workspace p50 / p95 | Overall p95 | Errors | Verdict |
| --- | --- | --- | --- | --- | --- |
| 2 per second | workspace only | 63 / 78 ms | 78 ms | 0 | pass |
| 5 per second | workspace only | 59 / 72 ms | 72 ms | 0 | pass |
| 10 per second | workspace only | 59 / 71 ms | 71 ms | 0 | pass |
| 10 per second | workspace 2, referral 5, slots 3 | 56 / 72 ms | 84 ms | 0 | pass |
| 20 per second | workspace 2, referral 5, slots 3 | 110 / 185 ms | 125 ms | 0 | pass |

A single first-page response is about 32 KB (was 668 KB); a page of 200 is about 81 KB. Timed one request at a time from PowerShell (which
adds its own overhead), a default page took about 140 to 190 ms and a page of 200 about 320 to 330 ms, so the per-row cost is roughly a
millisecond (each row still checks what blocks it). Before paging, one process served about one workspace read per second and shed 47% of
requests at two per second; it now carried ten per second with no refusals.

What this does not show: **it is not a capacity figure.** One laptop, generator on the same machine, 20-second windows, one tenant, one
user, no write traffic, and the harness reads only the first page (a coordinator who clicks "Show more" costs more). The workspace p95 rose
from 72 ms to 185 ms between 10 and 20 requests per second, which is the audit-chain ceiling (open limit above) starting to show, so a
production-shaped run may differ either way. Read the by-endpoint table in the report, not only the overall line.

**The mixed ceiling, with bookings in the mix** (same exploratory setup: one API process, PostgreSQL 16 in a container, load generator on
the same laptop, 6,000 referrals and 80 clinicians from `loadseed`, `HOMEREACH_COMMAND_RATE_PER_MINUTE=100000`, 40 s measured after a 5 s
warm-up, one run per row unless stated). "Mixed" is referral 5, slots 3, book 2: **20% of the counted requests are bookings**, and a
booking is a slots read plus a `POST`, so at 20 per second there are about 4 bookings and about 24 HTTP requests a second.

| Load | Mix | Overall p95 | Booking p95 | Errors | Verdict |
| --- | --- | --- | --- | --- | --- |
| 40 per second | reads only | 459 ms | | 0 | pass (close to the budget) |
| 60 per second | reads only | 17.9 s | | 16 `503` (0.7%) | fail: over capacity |
| 20 per second | mixed | 232 ms, then 423 ms on a repeat | 299 ms, then 862 ms | 0 | pass, twice |
| 25 per second | mixed | 1.56 s | 2.3 s | 0 | fail on latency alone |
| 30 per second | mixed | 14.5 s | 16.5 s | 29% `503` | fail: shedding |
| 40 per second | mixed | 29.4 s | 31.4 s | 6% `503` | fail: shedding |
| 60 per second | mixed | 69.8 s | 70.9 s | 21% `503` | fail: shedding |

What this shows: **with bookings making up a fifth of the traffic, one process passed at 20 per second and failed at 25**, against about
40 per second for reads alone in the same session (and about 70 in the earlier measurements in ADR-0008: this session's reads-only
ceiling is lower, so compare within the table, not across sessions; this run's database was also larger and kept growing). Bookings are
the expensive requests (booking p95 about 1.5 to 2 times the reads at 20 per second). The `503`s are admission control (`server_busy`),
the designed answer to overload. Past the ceiling the server shed load and did not fall over, and the next run was fine.

What it does not show: **it is not a capacity figure.** The numbers are not monotonic (30 per second did worse than 40, and the repeat at
20 per second had a p95 almost twice the first), which is run-to-run noise plus a database that grew by about 960 bookings (and their audit records) during the
session; treat each row as a bracket, not a measurement to the unit. Single 40 s runs, no repeats beyond the one, one tenant, one user,
the generator on the machine under test, the rate limit lifted, bookings spread evenly over slots, a seeded roster, and the laptop's
Docker PostgreSQL. It does not say how much of the booking cost is the audit lock (a booking holds it longer than a read: this is
the caveat ADR-0008 carried) and it did not test the deferred-append prototype with writes.

## Before the first real run

1. The pilot cap is recorded (`governance/owner-decisions.md`): 10 requests per second, 25 concurrent staff, soak 60 minutes.
   A run that meets it on the target database is still H0.8.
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
