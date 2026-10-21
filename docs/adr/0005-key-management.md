# ADR-0005: Key management

Status: accepted for the synthetic prototype as an **interim** design. The managed key service is a decision for human gate
**H2.1** (hosting and identity provider) and is not chosen. Nothing here is approved for real data.

## What keys do today

| Purpose | What it signs | Held by | Lifetime of what it signs |
| --- | --- | --- | --- |
| `audit` | Each audit record is sealed with an HMAC chained to the previous record | API and jobs (append), auditors (verify) | Years: the chain must verify for the whole retention period |
| `lease` | Offline authorization leases for field devices | API | One shift |
| `job` | Job claims for background workers (command, tenant, expiry, recovery epoch) | API and workers | Minutes to an hour |
| `artifact` | The model artifact digest | Release pipeline (sign), API (verify) | Until the model expires (90 days) |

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
8. **Generation and handling.** `python -m homereach.security.keyring add|activate|remove|check` generates 48 random bytes per
   key, never reuses an id, refuses to remove the active key, and prints ids only.

## What this does not solve

- **The key bytes are still in the process.** A file mount is better than an environment variable (not inherited by child
  processes, not shown by process listings, not in orchestrator environment dumps), but anyone who can read the container
  can read the key. Only a service that signs on our behalf removes that. That is ID-2 proper, after H2.1.
- **Audit history depends on old keys staying secret.** An attacker who gets a retired audit key can rewrite the chain from the
  first record sealed with it, unless the chain head is anchored somewhere they cannot reach. Anchoring (periodic head hashes
  to write-once storage) is the fix and is listed in the roadmap.
- **Model signing is still symmetric.** Anyone who can verify can also sign. The better design is a signature the API can check
  but not make (public-key signatures, private key only in the release pipeline). It needs a change to the artifact format and
  the independent model review (GOV-7), so it is left for then. The key id mechanism here carries over unchanged.
- **Rotation needs a restart.** Rings are read once at startup. A reload on signal is possible later.
- **Job claims still share one key** between the API (issuer) and workers (verifiers), so a worker that is compromised can mint
  claims. Per-worker identity is ID-3.
- **No automated rotation schedule or alert** for key age (OPS-5 metrics).

## Consequences

- One new table column (`audit_event.key_id`), one new package (`homereach.security`), and two new settings.
- Production deployments now need a secrets mount. `docs/configuration.md` and the container smoke test show it.
- The rotation drill runs in CI as a test (`backend/tests/test_key_rotation.py`). A real drill in staging against the chosen key
  service is still needed before ID-2 can be called done.
