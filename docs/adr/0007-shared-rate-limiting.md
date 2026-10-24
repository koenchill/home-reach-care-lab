# ADR-0007: Rate limits shared through the database

Status: accepted for the synthetic prototype. Built and tested on PostgreSQL with two API instances. Not load tested (OPS-10).

## Problem

Command, prediction and access requests are limited per user per minute. The limiter was a dictionary in each process, so with
three replicas a user had three budgets, a restart gave a fresh one, and the real limit depended on how the load balancer happened to
spread requests. The roadmap said "single instance only" until a shared store existed.

## Decision

1. **The database is the store.** It is already required, already per tenant under row-level security, and already backed up and
   monitored. A cache (Redis or similar) would be one more thing to buy, secure, size and run, and would need its own BAA review
   (GOV-4) and failure story, for a limiter that does a few writes a second per active user. Revisit if the load test (OPS-10) shows the
   writes matter.
2. **Sliding-window counter over one-minute slots**, one row per tenant, user, bucket and minute (`rate_window`). A request is let
   through when `hits this minute + 1 + hits last minute x (share of last minute still in the window) <= limit`. That keeps the old
   promise (no more than the limit in any rolling minute, up to rounding) without a row per request and without the double burst at
   a minute boundary that a plain per-minute counter has. Tested: a full burst half a second before a minute boundary gets nothing a
   second later, and most of the budget back a minute after the burst.
3. **Atomic.** One conditional `UPDATE ... SET hits = hits + 1 WHERE hits + 1 + weight <= limit`, so the database checks the
   limit under the row lock. Tested on PostgreSQL: 80 checks from 16 threads over two engines let exactly 30 through.
4. **Counted even if the request fails.** The check commits in its own transaction. The request's transaction is rolled back when a
   command is refused (409, 422), and a refused command must still have used its budget, otherwise failing requests would be free.
   Only requests that are let through are counted, as before.
5. **Its own connection pool.** Each request already holds a connection when it reaches the limiter. Taking a second from the same pool
   can leave every connection held by a request waiting for another one (a deadlock that ends only at the pool timeout). The limiter
   has a small pool of its own (5, plus 5 for bursts) that nothing waits on. Connection budgets must allow for it.
6. **Fails closed.** If the database cannot be reached the error propagates and the API answers 503, as for any storage outage.
   Letting everything through when counting is impossible would be no limit at all.
7. **Retry-After is computed, not guessed.** From the counts it works out when the request would be let through, rounded up to
   whole seconds. Tested at the told time (goes through) and two seconds earlier (still refused).
8. **Where it applies.** `HOMEREACH_RATE_LIMIT_STORE`: empty means `database` on PostgreSQL and `memory` on SQLite. Production
   requires `database`. A SQLite file is refused with `database` (see below); in-memory SQLite is allowed because tests need it.
9. **Clean-up.** When a user's new minute starts, their rows older than the previous minute are deleted, so a user has at most two
   rows per bucket.

## Not done, and limits

- **Requests that never authenticate are not limited here.** The limiter needs a tenant and a user, so it runs after the token is
  accepted. Floods of bad tokens or bad addresses need the edge (WAF, load balancer), which is OPS-8.
- **Cost.** Two or three short statements per limited request, on commands, predictions and access calls only (reads were never
  limited). Whether that is acceptable at the agreed load is for OPS-10; table churn also relies on autovacuum.
- **Clocks.** Minutes come from each instance's clock. Skew of a second or two between instances shifts the boundary slightly and does
  not change the total in any window by more than the skew's share.
- **SQLite files.** The write lock is held by the request for its whole transaction, so a second connection would wait it out and
  fail. Development on a SQLite file keeps the in-memory limiter, which is per process.
- **Other per-instance state.** An OIDC session the provider ends, or that the person ends by signing out, is shared through
  `session_revocation` (ID-1). The development token's revocation set is still memory, per process, and bounded by the token
  lifetime cap.
- **Limits are fixed numbers from the environment**, the same for every tenant and user. No per-tenant tuning, no allow list.
