# Runbook: API latency

Status: **draft, unapproved.** Owner: platform on-call (backup: platform lead). SLI `api_latency_p95`: 95th percentile request
duration, 5-minute window, target under 500 ms. Alert: `ApiLatencyHigh` (over 500 ms for 10 minutes).

Latency is measured inside the application, from the request arriving at the first middleware to the response being sent. It does
not include time in a load balancer or on the network.

## Steps

1. Which routes? Compare `histogram_quantile(0.95, sum by (le, route) (rate(homereach_http_request_duration_seconds_bucket[5m])))`
   across routes. One slow route is usually one query; every route slow is the database or the instance.
2. Is the database slow or saturated? Connection waits and lock waits show up as slow *writes* first (booking takes a lock per
   clinician-day; see `docs/architecture.md`). Check the database's own slow-query log.
3. Is one instance slower than the others? Compare instances. A single slow one: restart it; the cause is probably its host.
4. Rate-limit rejections (429) are fast and are not latency, but a burst of them points at a client in a retry loop. Check
   `homereach_http_requests_total{status="429"}`.
5. Is the metrics endpoint itself the cause? A scrape runs database aggregates at most every 30 seconds (and a full audit pass every
   6 hours). If slowness lines up with scrapes, lengthen the scrape interval.

## Not a fix

Raising the threshold. If 500 ms is wrong for real use, change the target through the owner (H0.8) and record why.
