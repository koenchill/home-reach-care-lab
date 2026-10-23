# ADR-0008: How many requests the audit chain lets through

Status: **accepted for the synthetic prototype (option A), 2026-10-23.** The owner recorded the decision in
`../governance/owner-decisions.md`. There is no separate security lead, and this does not close H0.8 or H7.1. The code on `dev` is
unchanged by that acceptance. The measurements are exploratory (one laptop, synthetic data, load generator on the same machine) and
are not capacity figures. The pilot cap is now 10 requests per second (`../governance/owner-decisions.md`), which is half of the
only mixed pass on this laptop and does not by itself reopen this paper. The ceiling on the target database is still unmeasured
(H0.8).

## Problem

Every authorised request writes its decision to the audit chain, and the chain is one hash chain for the whole system: record N
contains the hash of record N-1. Extending it is one writer at a time (`pg_advisory_xact_lock`, held until the transaction commits).
Today the first audit record is written inside `ctx.authorize`, at the start of the handler, so **the lock is held for the whole
request, not just for the append**. Requests that touch the chain take turns, across all tenants and all API instances.

Two consequences, both measured below:

1. There is a ceiling on audited requests per second that depends on how long a request takes, not on how many CPUs or API
   instances there are.
2. **Adding API instances does not raise it.** More instances queue on the same lock (and, past 3 seconds of waiting, answer
   `503`, see `CHAIN_LOCK_WAIT_MS`).

Nobody has said how many requests per second the pilot needs. This paper is about what it would cost to raise the ceiling, and what
each way changes in what the chain proves, so the decision is made before it is urgent.

## What the chain is for (what must not be weakened)

As the code (`audit/chain.py`, `persistence/audit_sink.py`, `audit/anchor.py`) and `runbooks/audit-integrity.md` describe it:

- **Tamper evidence.** Altering, deleting or reordering a record breaks every later hash; keyed (HMAC) so it cannot be forged without
  the key.
- **Completeness at the time of the response.** If the API says an action happened, its record exists in the chain, in the same
  database transaction as the action. A client that was told "allowed" can find the record.
- **A single order.** Sequence numbers are contiguous and the anchor (`audit/anchor.py`) pins the head by `seq` and hash.
- **Time.** A record's `ts` is read as when the decision was made. Today it also rises with `seq`, because the record is stamped as
  it is chained. Verification only hashes `ts`; it does not check that it rises.

## Measurements

One laptop (16 logical processors), PostgreSQL 16 in a container, 2,000 open synthetic referrals and 40 clinicians (`loadseed`), load
generator on the same machine, referral and slot reads in a 5:3 mix, 20 s measured after a 5 s warm-up. "Defer" is the prototype in
"Option B" below, run from the same build with a switch. Pass/fail is the harness's verdict against p95 500 ms and the error budget.
All runs had zero errors; "fail" means queueing.

One API process:

| Offered load | Now: p50 / p95 | Deferred: p50 / p95 |
| --- | --- | --- |
| 20 per second | 25 / 35 ms (pass) | not run |
| 30 per second | 26 / 53 ms (pass) | 18 / 30 ms (pass) |
| 40 per second | 22 / 58 ms (pass) | 15 / 20 ms (pass) |
| 60 per second | 22 / 31 ms (pass) | 14 / 22 ms (pass) |
| 70 per second | 24 / 51 ms (pass) | not run |
| 80 per second | **507 / 718 ms and 1137 / 1553 ms in two runs (fail)** | 17 / 26 ms (pass) |
| 100 per second | not run | 21 / 89 ms (pass) |
| 120 per second | not run | 2380 / 4013 ms (fail) |

Two API processes against the same database:

| Offered load | Now: p50 / p95 | Deferred: p50 / p95 |
| --- | --- | --- |
| 100 per second | **3813 / 5660 ms (fail)** | 15 / 24 ms (pass) |
| 140 per second | 10748 / 16855 ms (fail) | 116 / 319 ms (pass) |
| 180 per second | not run | 4715 / 7018 ms (fail) |

What this shows, and what it does not:

- **The ceiling today is about 70 requests per second for these reads on this laptop**, up from about 30 in the first exploratory
  runs. The difference is the fixes since then (the scheduler no longer asks the database once per clinician), which shortened the time
  each request holds the lock. The ceiling moves whenever a handler gets faster or slower.
- **A second process makes it worse, not better**, which is the sign the limit is the lock and not CPU.
- **Deferring the append roughly doubles one process's ceiling (about 70 to about 100) and lets two processes carry about 140**; past
  that the process or the database, not the chain, is the limit, and this measurement cannot say which.
- It does **not** show a production figure. It covers reads only (a first mixed run is in `load-testing.md`: one process, 20% bookings,
  passed at 20 per second and failed at 25). Writes (booking, state changes) take the lock for longer and, in the
  prototype, are not deferred at all, so a mixed load would gain less than this. The real database, network and disks will differ, and
  so will the agreed load.

## Options

**A. Leave it as it is.** Nothing changes in what the chain proves. The ceiling is the table above, and it falls if handlers get
slower. Scaling out does not help audited requests. Choose this if the agreed load (H0.8) is comfortably below the ceiling measured on
the real infrastructure (H2.1).

**B. Append just before the commit** (prototype, measured above). The allow-path record is queued on the session and chained in a
`before_commit` hook, so the lock covers the append and the commit instead of the whole handler. The record is still in the same
transaction, still HMAC-chained, still in the chain before the response. Differences:

- **`ts` is when the decision was made, not when the record was chained.** In a run of 24,254 records, 86 had an earlier `ts` than the
  record before them in the chain. The chain and its verification are unaffected (verification does not read `ts` order); anything that
  assumes `ts` rises with `seq` would be wrong. Today that is true by construction.
- **Four callers need the sequence number back** (`granted_audit_seq`, `reviewed_audit_seq`, the attestation's `audit_seq` which the API
  returns, `raised_audit_seq`) and must keep appending at once. Those requests still hold the lock from the append to the commit.
- **The prototype defers only the allow record in `authorize`.** Denials, state changes and other records still append immediately.
- A request that fails after the decision loses the queued record with the rest of its transaction. That is the same as today for
  anything written in the request's transaction; the prototype does not change it.
- After the prototype's runs the chain verified intact (24,254 records, contiguous sequence numbers). The 16 PostgreSQL tests pass with
  it on and off. **There are no tests of the deferred path itself, and it is not production code.**

**C. One chain per tenant.** Tenants stop waiting on each other. It does nothing for a deployment with one tenant, which is the first
deployment, and it changes the anchor (one head per tenant), the verifier, the metric, the runbook, the migration and the meaning of
"the audit chain". It is a design of its own, not a change.

**D. Write records in any order, seal them in batches by one worker.** The highest ceiling. Weakens the completeness property: the
record exists when the response is sent, but it is chained (and so tamper-evident) only later; the four callers that return a sequence
number would have to return something else, and a crash between write and seal needs its own recovery. Not recommended without a
reason A and B cannot meet.

## Recommendation (accepted: see the status above and `../governance/owner-decisions.md`)

1. **Choose A for now.** The pilot cap is 10 requests per second, half of the only mixed pass on this laptop, and the measured
   reads-only ceiling is well above that.
   Record that **adding API instances does not add capacity for audited requests** wherever capacity is planned (OPS-10, OPS-8).
2. **Set the trigger now**, so it is not argued later: revisit this paper if the agreed load (H0.8) is more than half of the ceiling
   measured on the target infrastructure, or if `503 storage temporarily unavailable` from the chain lock appears in production.
3. **If triggered, choose B**, with this work first: dedicated tests of the deferred path (rollback, the four immediate callers, mixed
   load, two processes), a decision on `ts` (keep decision time and say so in the runbook, or add a separate chained-at field), and a
   re-measurement on the real database with writes in the mix. C and D only if B is measured and not enough.
4. **Answered with the acceptance above.** A timestamp that does not rise with `seq` is not accepted, so it does not arise while A
   stands and has to be settled before B could merge. "The record is in the chain before the response" stays a hard requirement, so
   D is out.

## Not done

- No change to the code on `dev`. The prototype is a local branch and is not for merge.
- The load harness now has a booking write mix, and one exploratory run set with it (`load-testing.md`, "The mixed ceiling"): with
  bookings as a fifth of the traffic one process passed at 20 per second and failed at 25, against about 40 per second for reads alone in
  the same session. So **the mixed ceiling is lower than the reads-only figure above, as expected**. It was not run with the deferred-append
  prototype, so how much of the gap deferring would close is still unmeasured; it is not a figure for the target database.
- No measurement on the target database or with the generator on a separate machine.
- The wait is now measured on the API process: `homereach_audit_chain_lock_timeouts_total` counts the `503`s that are the chain lock
  (alert `AuditChainLockBusy`, the trigger in the recommendation above) and `homereach_audit_chain_lock_wait_seconds` shows the waits,
  including the ones that gave up. A job's waits are not in it, and it resets when the process restarts.
