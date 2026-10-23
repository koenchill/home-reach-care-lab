# Runbook: audit chain integrity

Status: **draft, unapproved.** Owner: security on-call (backup: privacy officer). SLI `audit_chain_integrity`: verification failures
of the audit hash chain, target 0. Alert: `AuditChainBroken` (any failure). Treat as a suspected security incident until shown otherwise.

`homereach_audit_chain_failures` is 1 once a verification has found a broken chain, and stays 1 until the process restarts, so a
failure cannot clear itself. `homereach_audit_chain_verified_seq` is the highest sequence number verified.

How it is checked: each scrape (at most every 30 seconds) verifies only records written since the last check; every 6 hours it verifies
the whole chain from the start, which is what catches an edit to an old record. Verification is read-only and uses the audit key ring.

## When the full pass is a scheduled job (`HOMEREACH_AUDIT_FULL_PASS=job`)

The 6-hourly pass is then `python -m homereach.audit.fullpass run` (exit 0 intact, 1 the chain does not verify, 2 it could not run),
scheduled by whatever the platform provides (not set up: H2.1); a 6-hour interval is the documented one. It stores two numbers in
`system_state`: the last record an intact pass verified and the first bad record (0 if none), stamped with the finish time.
`python -m homereach.audit.fullpass status` prints them.

- The scrape then starts from the job's position. A job that **fails to run, or stops running**, shows as `SliUnmeasured` for
  `audit_chain_integrity` once its last result is older than `HOMEREACH_AUDIT_FULL_PASS_MAX_AGE_HOURS` (default 12; the alert is a
  ticket after another hour, not a page), and
  `homereach_audit_full_pass_age_seconds` says how old it is. Nothing is checked from the start of the chain meanwhile, so treat that as
  an incident of its own, not a quiet period: run the job by hand.
- A stored failure survives a restart (the new process reads it again), until a later pass finds the chain intact. The latch in memory
  still holds until restart, but restarting does not hide it.
- The stored result is as trustworthy as the database: someone who can write to it can write "intact". The anchors (step 3) do not
  depend on it.
- The job needs the audit ring (the same key settings as the API, or `--audit-keys <folder>`) and a database role that can write
  `system_state`. It never writes `audit_event`.

## Steps

1. **Preserve evidence first.** Do not restart the API (with the default `scrape` mode it clears the latch), do not run anything that
   writes to `audit_event`.
   Take a database snapshot.
2. Find where it broke: the log line `audit chain verification failed at seq N` names the first bad record. A break at one record with
   an intact chain after it is an edit; a gap or reordering shows as the first record after the gap.
3. Check the anchors: `python -m homereach.audit.anchor check --keys <anchor key folder> --path <anchor store>` compares the chain
   with the signed anchors held outside the database (it needs no audit key).
   An anchor that disagrees with the chain proves the chain changed after that point, even if the database now verifies.
4. Check the keys: a record sealed by a key that is not in the ring, or by an older key after a newer one was used, fails by design.
   Compare with `python -m homereach.security.keyring check` and recent rotation activity (`key-rotation.md`). A rotation that dropped a key
   too early looks like tampering and is not; confirm before escalating, but do not assume it.
5. If tampering is plausible, follow `breach-response.md`. Who has database write access to `audit_event` is the first question.

## Never

Repair the chain by recomputing hashes. That destroys the evidence and is exactly what an attacker would do.
