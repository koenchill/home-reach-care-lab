# Runbook: rotating signing keys

Status: **draft, unapproved.** Owner: platform lead with the security lead (H0.3). Practised in automated tests (`backend/tests/test_key_rotation.py`, `test_key_reload.py`) and by `scripts/rotation-drill.ps1` (the built image,\na real PostgreSQL, mounted rings, development mode, one machine; it also runs in CI). A drill in the target environment against the chosen\nkey service is still outstanding: do it, then write the date and result here.
Design and limits: `../adr/0005-key-management.md`. Settings: `../configuration.md` (Keys).

Applies to the four key rings: `audit`, `lease`, `job`, `artifact`. Examples use the folder the rings are mounted from
(`$KEYS`, for example `/run/homereach/keys`). Generate and edit rings with the tool; it prints key ids, never key material.

```text
python -m homereach.security.keyring check  $KEYS
python -m homereach.security.keyring add    $KEYS <purpose> <new-id>     # verify-only until activated
python -m homereach.security.keyring activate $KEYS <purpose> <id>
python -m homereach.security.keyring remove $KEYS <purpose> <id>         # refuses the active key
```

Choose ids that say when (for example `2026-10`). Ids are never reused.

## The job ring is different: the issuer signs, the API only verifies

In production the `job` ring on the API and workers holds **public keys only**. The private key lives with the claim issuer
(a separate folder, never mounted into the API or workers). Rotation, in the same order as below:

```text
# on the issuer
python -m homereach.security.keyring add $ISSUER job <new-id> --algorithm ed25519     # not active yet
# copy $ISSUER/job/<new-id>.pub to the API side (it is public; the .key file is never copied)
python -m homereach.security.keyring add-public $KEYS job <new-id> <new-id>.pub       # on the API and workers, verify-only
# wait until every instance shows keys: ok (reload), then on the issuer
python -m homereach.security.keyring activate $ISSUER job <new-id>
# after the longest claim lifetime (one hour), on the API and workers
python -m homereach.security.keyring remove $KEYS job <old-id>
```

Claims are issued, checked and audited with `python -m homereach.security.claims issue|verify|verify-log` (`../adr/0005-key-management.md`
item 11). Copy the issuance log off the issuer regularly to storage the issuer cannot rewrite, and run `verify-log` on the copy.
If a private issuer key may be exposed: add a new key as above, activate it, **remove the old public key from the API side at once**
(claims signed by it stop working), and advance the recovery epoch.

Model artifacts work the same way as the job ring: the release pipeline holds the private key, the API holds the public key only,
and `python -m homereach.scoring.release sign|verify|verify-log` signs, checks and logs releases (ADR item 12). Rotating the release key does not
invalidate the artifact in service until you remove the old public key, so re-sign first.

## Planned rotation (no compromise)
Order matters. Instances pick up the new files at slightly different moments (and a rolling restart is slower still), so for a while some instances know the new key and some do not. If an instance
signs with the new key before every instance holds it, the others will refuse what it signed (a test shows this).

1. **Add** the new key to the ring of every instance and worker (`add`). It is verify-only. Running instances pick it up within
   `HOMEREACH_KEY_RELOAD_SECONDS` (default 5) of the mount updating; no restart is needed. Wait until every instance has it
   (`/readyz` shows `keys: ok`, and the log line `key rings reloaded`). Nothing changes for users. Check the audit chain.
2. **Activate** it (`activate`) on every instance, and wait the same way. New values carry the new key id; old values still
   verify because the old key is still in the ring.
3. **Retire** the old key once nothing signed with it can still be presented:
   - `job`: after the longest claim lifetime (one hour by default) plus a restart cycle.
   - `lease`: after the longest shift (eight hours) plus a restart cycle. Devices holding older leases must re-authenticate.
   - `artifact`: after every model artifact signed with it has been replaced. Check `signature.key_id` in the registry.
   - **`audit`: do not retire.** Old audit keys stay in the ring as verify-only for the whole retention period. Removing one makes
     the records it sealed unverifiable (verification fails at the first such record).

After each step: verify the audit chain (`SqlAuditSink.verify`, or the existing operations check), confirm a new job claim and
a new lease work, and keep the previous ring files until the step is confirmed.

## Suspected compromise of a key

Follow `breach-response.md` as well. Then, per purpose:

- `job` or `lease`: add a new key and activate it as above, then **remove the old key immediately** (do not wait out the lifetime).
  Everything signed by the old key stops working at once: workers need new claims, devices need new leases. Advance the recovery
  epoch (`backup-restore.md`) if claims may already be in the wrong hands.
- `artifact`: on the release side add and activate a new key (`keyring add ... --algorithm ed25519`, copy the `.pub` to the API side with `add-public`), re-sign the artifact (`python -m homereach.scoring.release sign`), then remove the old public key from the API side. The API refuses an
  artifact signed by a removed key and stays in whatever mode the model rollback runbook sets (`model-rollback.md`).
- `audit`: do **not** remove the key and do not rewrite records. Add and activate a new key so new records are safe. Treat every
  record sealed by the exposed key as unverified: someone holding it could have rewritten the chain from the first record it
  sealed. Run `python -m homereach.audit.anchor check` (see below): it reports every anchored record that was rewritten or cut back, and how many newer records no anchor covers. Record the
  window in the incident file.

## Anchoring the audit chain head

An anchoring job (separate from the API, with read access to the database and the `anchor` ring's private key, and write access to the
anchor store only) runs on a schedule, for example every 15 minutes:

```text
python -m homereach.audit.anchor publish --keys $ANCHOR_KEYS --path $ANCHOR_STORE [--audit-keys $AUDIT_KEYS]
python -m homereach.audit.anchor check   --keys $ANCHOR_PUBLIC_KEYS --path $ANCHOR_STORE      # auditors; no audit key needed
```

The anchor store must be on storage the audit writers cannot modify; copy it off the job's host regularly. `check` exits non-zero and
prints each problem if the store was damaged, an anchor does not verify, or an anchored record was rewritten or removed. `publish`
refuses to anchor over a mismatch, so a failing `publish` is itself an alert. Records newer than the newest anchor are reported as
unanchored, not as safe. Rotate the anchor key like the job ring (add the public key to checkers first, then activate).

## Moving to key files from the single unnamed key

Existing records and claims carry no key id. Create the audit ring with the old key under the id `legacy` first (oldest), then
add the new key and activate it. Records sealed before the change then keep verifying, and nothing new is signed by `legacy`.
Do the same for `job` and `lease` if values signed before the move may still be in use. Never put a production key in the
environment to do this: production refuses it.

## Things that go wrong

| Symptom | Likely cause |
| --- | --- |
| Instance refuses to start: `key rings: <purpose>: cannot read ...` | Mount missing, or `keyring.json` does not list the key file. Run `check` |
| Instance refuses to start: `key material must not be in the environment` | A key variable is set. Remove it; use the mounted ring |
| Some requests fail with 401 right after activation | An instance that did not yet have the new key refused what another instance signed. Finish adding the key everywhere |
| `/readyz` shows `keys: stale` | A reload was refused (bad file, development or duplicate key, algorithm change, or an audit key removed). The instance is still on its previous keys. The log says why, by key id. Fix the files; the next check recovers |
| Audit verification fails at one record | That record was sealed by a key the ring does not hold, or it was altered. Restore the key (if removed in error) before assuming tampering |
