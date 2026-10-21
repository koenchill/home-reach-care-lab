# ADR-0005: Key management

Status: accepted for the synthetic prototype as an **interim** design. The managed key service is a decision for human gate
**H2.1** (hosting and identity provider) and is not chosen. Nothing here is approved for real data.

## What keys do today

| Purpose | What it signs | Held by | Lifetime of what it signs |
| --- | --- | --- | --- |
| `audit` | Each audit record is sealed with an HMAC chained to the previous record | API and jobs (append), auditors (verify) | Years: the chain must verify for the whole retention period |
| `lease` | Offline authorization leases for field devices | API | One shift |
| `job` | Job claims for background workers (command, tenant, expiry, recovery epoch) | The claim issuer signs (private key); API and workers verify (public keys only) | Minutes to an hour |
| `artifact` | The model artifact digest | Release pipeline signs (private key); API verifies (public keys only) | Until the model expires (90 days) |

The development token key (`HOMEREACH_AUTH_KEY`) is not a production key: production uses the identity provider (ADR-0004).

Before this change each purpose had one key read from an environment variable, with no key id. The only way to change a key was
to replace it and lose the ability to verify anything it had signed, which for the audit chain means losing the chain.

## Decision

1. **Every signed value names its key.** Job claims, leases and audit records carry a key id inside the signed bytes, so the id
   cannot be swapped. Model artifacts already carried one (`signature.key_id`). Verification picks the key by that id; an id the
   ring does not hold fails like a bad signature.
2. **A key ring per purpose.** One key is active (it signs), others are verify-only. Callers never handle key bytes. They ask the
   ring to sign, MAC or verify. A managed key service (where the key never leaves the service) can implement the same four methods
   (`sign`, `mac`, `verify`, `active_id`) without any call site changing. That is the seam the H2.1 decision plugs into.
3. **Interim provider: mounted files.** `HOMEREACH_KEY_SOURCE=files` reads `<dir>/<purpose>/keyring.json` and `<id>.key`. This is
   what a secrets mount (Docker or Kubernetes secrets, or an agent that syncs from a key service) looks like to the process, so
   it works with whichever service is chosen. `env` (one unnamed key) remains for development and tests only.
4. **Production refuses keys in the environment.** It requires `files`, refuses to start if any key variable is set (naming the
   variable, never its value), and refuses unreadable rings, keys under 32 bytes, `dev-only` keys, and any key used twice.
5. **Rotation is add, activate, retire**, in that order, because instances restart one at a time: a new key must be on every
   instance before any instance signs with it (`docs/runbooks/key-rotation.md`). A test shows what goes wrong in the other order.
6. **The audit ring never drops keys.** Removing the key that sealed a record makes that record unverifiable, and verification
   reports it (it fails closed, at the first such record). The chain also may not go back: after a record sealed by a newer key,
   a record sealed by an older one fails, so someone holding only a retired key cannot append history.
7. **Existing data keeps verifying.** Audit records sealed before this change have no key id (`NULL` in the new column) and hash
   exactly as before. A ring can take them over by holding a key named `legacy`. Unnamed claims and leases verify the same way.
   Migration `0006` only adds a nullable column.
8. **Provider contract (executable).** Every signer or verifier is a `BaseRing`: `ids`, `active_id`, `can_sign`, `knows`, `rank`,
   `sign(data) -> (key id, signature)`, `verify(key id, data, signature)`, and `mac` for shared-secret rings. A provider is
   acceptable when it passes `backend/tests/ring_contract.py` (changed payload, changed signature, wrong key, unknown key id,
   empty or malformed signature all fail closed without raising; a verify-only ring cannot sign). The tests run it against
   HMAC rings, Ed25519 rings, a verify-only Ed25519 ring, a live (reloading) ring, and a test double that holds no key bytes at all,
   which is the shape of a managed key service. Choosing the service (H2.1) is then writing one subclass that passes the same checks.
9. **Public-key rings.** `"algorithm": "ed25519"` in a ring's manifest makes it a public-key ring. An entry is a private seed plus
   a `.pub` file, or only a `.pub` file (verify-only). A ring with only public keys has `"active": null` and cannot sign: the
   process holding it can check signatures and cannot make them. One ring never mixes algorithms, and a reload cannot change a
   ring's algorithm. Production use of these rings for job claims and for model artifacts is described in the ADR sections for ID-3
   and GOV-7 as they land.
10. **Rotation without a restart.** With the files source, a `KeyStore` checks the key folder every `HOMEREACH_KEY_RELOAD_SECONDS`
   (default 5; `0` turns it off) and, when files changed, loads the whole new set and applies it as a unit. The same production
   rules as startup apply. A reload is **refused** and the previous keys keep working if the new set does not load, fails the
   production rules, changes a ring's algorithm, adds or removes a whole ring, or (audit ring) drops a key that sealed history.
   `/readyz` then shows `keys: stale` (the instance keeps serving, since its old keys still work) and the log says why, with
   ids only. Fixing the files recovers on the next check. The order rule in item 5 still applies: add everywhere, then activate;
   reload removes the restart from each step, not the ordering.
11. **Job claims are made by an issuer that holds a private key (ID-3).** In production the `job` ring on the API and workers must
   be an Ed25519 ring that cannot sign; startup and every reload refuse anything else (an HMAC ring, or an Ed25519 ring that holds a
   private key). `python -m homereach.security.claims issue` is the issuer's tool: it signs with the private key, accepts only
   machine-only commands from the policy matrix and a lifetime of at most an hour, and writes an append-only, hash-chained
   issuance log (who, which job, tenant, command, expiry, epoch, key id) before it prints the claim. `verify` checks a claim
   against an API-side folder and `verify-log` checks the chain. Tests show that holding everything the API holds (its public
   keys, its key ids) is not enough to make an accepted claim. Issuer key rotation is the same add, activate, retire order, with
   the public key copied to the API side first (`add-public`).
12. **Model artifacts are signed by the release pipeline's private key (GOV-7 mechanism).** In production the `artifact` ring must be
   Ed25519 and unable to sign, and `load_model` refuses any other ring, an artifact whose signature algorithm label does not match
   the ring, the development key, and any model without an `approved` status. `python -m homereach.scoring.release sign` is the
   pipeline's step: it checks the artifact would load (digest, feature contract, golden vectors), refuses an `approved` model whose
   record lacks `approved_by` and `approved_at`, signs the digest, and logs the signature in a hash-chained log before writing the
   file. The approval record is part of the signed digest, so it cannot be edited after release. A signed artifact still has to be
   *earned*: the tool does not approve anything, and the independent review that produces the approval record is a human gate
   (GOV-7) that no code here replaces. The committed demo artifact stays HMAC-signed with the development key, so development and
   the frozen digest are unchanged, and it is refused in production by the ring rule before approval is even looked at.
13. **The audit chain head is anchored outside the system that writes it.** `python -m homereach.audit.anchor publish` signs "record N
   has hash H" with the `anchor` ring's private key (held by that job only) and appends it to an anchor store; `check` compares every
   anchor with the database and needs only the public key and read access to the database, not the audit key. An attacker holding a
   retired audit key can cut the chain back to a record that key sealed and write a valid-looking tail (a test does exactly that, and
   shows the chain's own verification passes); the anchor for a later record then no longer matches and `check` fails. `publish`
   refuses to anchor over a store that disagrees with the database and, when given the audit ring, over a chain that does not verify.
   The reference store is a hash-chained file; the interface (`AnchorStore`) is what an object-lock bucket or a separate-account
   service implements.
14. **Generation and handling.** `python -m homereach.security.keyring add|activate|remove|check` generates 48 random bytes per
   key, never reuses an id, refuses to remove the active key, and prints ids only.

## What this does not solve

- **The key bytes are still in the process.** A file mount is better than an environment variable (not inherited by child
  processes, not shown by process listings, not in orchestrator environment dumps), but anyone who can read the container
  can read the key. Only a service that signs on our behalf removes that. That is ID-2 proper, after H2.1.
- **Anchoring is only as strong as where the anchors live, and as recent as the last one.** Records written after the newest anchor are not
  covered, so the anchoring interval is the size of the window an attacker with a retired key has. The reference file store protects
  nothing by itself: it has to be on storage the audit writers cannot modify (object storage with a retention lock, a write-once volume,
  another account), which is a hosting decision (H2.1). Until it is, anchors are a detection aid for operators, not evidence.
- **A signature is only as good as the review behind it.** Signing proves that the release key holder released these exact bytes. It does
  not prove the model is safe: that is GOV-7 (independent clinical, privacy and model review), which is not done and not replaceable by
  code. Until a real reviewer's approval record exists, production refuses every model.
- **Reload depends on the mount.** A secrets mount may take a while to show a changed file, so allow for that between the steps of a rotation.
- **Claims are not tied to a particular worker.** A compromised worker or API can no longer make claims, but a stolen claim works for
  whoever presents it until it expires (an hour at most, one command, one tenant). Binding a claim to an authenticated worker needs a
  workload identity from the platform (H2.1).
- **The issuer is a person with a shell, for now.** The issuance log records the operator name they give, which this tool cannot
  verify, and the log is local to the issuer: truncating its tail is not visible to the chain alone, so it must be shipped to storage
  the issuer cannot rewrite. Replacing the operator with a service that authenticates its callers is part of the platform work.
- **No automated rotation schedule or alert** for key age (OPS-5 metrics).

## Consequences

- One new table column (`audit_event.key_id`), one new package (`homereach.security`), three new settings, and four small command-line tools (`keyring`, `claims`, `release`, `anchor`).
- Production deployments now need a secrets mount. `docs/configuration.md` and the container smoke test show it.
- The rotation procedure is exercised two ways in CI: as tests (`backend/tests/test_key_rotation.py`, `test_key_reload.py`) and as a drill\n  against the built image, a real PostgreSQL and mounted rings (`scripts/rotation-drill.ps1`): live add, activate and retire for the audit,\n  lease and job rings with no restart, a refused rotation, a restart, claims, and anchoring. That drill runs on one machine in development\n  mode. **A drill in the target environment against the chosen key service is still owed** before ID-2 can be called done.
