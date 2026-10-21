"""Key rings (ID-2): every signing or MAC key has an id, so keys can be rotated without invalidating what they already signed.

Callers never handle key bytes. They ask a ring to `sign` (which uses the active key and reports its id), `mac`, or `verify`
a value against the key id that came with it. That is the shape a managed key service needs: a provider whose keys never leave
the service subclasses `BaseRing`, implements `_sign` and `_verify`, and no call site changes (docs/adr/0005-key-management.md,
"Provider contract"; the contract is executable in `backend/tests/ring_contract.py`).

Two kinds of ring ship here:

- `KeyRing`: shared-secret HMAC-SHA256. Whoever can verify can also sign. Used for audit records and leases.
- `Ed25519Ring`: public-key signatures. A ring that holds only public keys can verify but cannot sign, so a service that checks
  job claims or model artifacts cannot also forge them (ID-3, GOV-7).

Rotation is three steps (docs/runbooks/key-rotation.md): add the new key everywhere (verify-only), make it active, then remove
the old key once nothing signed with it can still be presented. The audit ring is the exception: old keys must stay so the
history keeps verifying. A `KeyStore` re-reads the files while the process runs, so a rotation does not need a restart.

Files layout read by `load_ring_dir` (the interim provider until a key service is chosen, human gate H2.1):

    <dir>/<purpose>/keyring.json   {"active": "2026-10", "keys": ["2026-04", "2026-10"]}   (oldest first)
    <dir>/<purpose>/<id>.key       HMAC: the key. Ed25519: the 32-byte private seed. Base64 text
    <dir>/<purpose>/<id>.pub       Ed25519 only: the 32-byte public key, base64 (a verify-only entry has this and no .key)

An Ed25519 ring says so in its manifest (`"algorithm": "ed25519"`); a ring that only verifies has `"active": null`.
Messages here name key ids and purposes, never key material.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

log = logging.getLogger("homereach.keys")

PURPOSES = ("audit", "lease", "job", "artifact", "anchor")  # "anchor" is used by the audit anchoring tool only (homereach.audit.anchor)
KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
MIN_KEY_BYTES = 32
MANIFEST = "keyring.json"
LEGACY_ID = "legacy"
GENERATED_KEY_BYTES = 48
ALGORITHMS = ("hmac-sha256", "ed25519")


class KeyringError(Exception):
    """A ring could not be built or a key id is not usable."""


def _check_ids(purpose: str, ids: Sequence[str], *, legacy: bool = False) -> None:
    if len(set(ids)) != len(ids):
        raise KeyringError(f"{purpose}: key ids must be unique")
    for kid in ids:
        if not legacy and not KEY_ID_PATTERN.match(kid):
            raise KeyringError(f"{purpose}: key id '{kid[:40]}' must be 1-32 letters, digits, '.', '_' or '-'")


class BaseRing:
    """Key ids, order, the active key and the lookup rules. Subclasses supply `_sign` and `_verify` for one algorithm."""

    algorithm = ""

    def __init__(self, purpose: str, ids: Sequence[str], active: str | None, *, legacy: bool = False) -> None:
        if not ids:
            raise KeyringError(f"{purpose}: a key ring needs at least one key")
        _check_ids(purpose, ids, legacy=legacy)
        if active is not None and active not in ids:
            raise KeyringError(f"{purpose}: the active key '{active}' is not in the ring")
        self.purpose = purpose
        self._ids = tuple(ids)
        self._active = active
        self._legacy = legacy and len(ids) == 1

    # -- reading ------------------------------------------------------------------------------
    @property
    def active_id(self) -> str:
        """The id new values are signed with. Raises if this ring only verifies."""
        if self._active is None:
            raise KeyringError(f"{self.purpose}: this ring has no active key; it can verify but not sign")
        return self._active

    @property
    def can_sign(self) -> bool:
        return self._active is not None

    @property
    def ids(self) -> tuple[str, ...]:
        return self._ids

    def _resolve(self, kid: str) -> str | None:
        """The ring's own id for a value's key id, or None. Data signed before ids existed carries an empty id; a ring can
        take it over by holding a key named 'legacy' (the old key, carried forward so existing history keeps verifying)."""
        if kid in self._ids:
            return kid
        if self._legacy:
            return self._ids[0]  # a single unnamed key verifies whatever id the value carries (it is the only key there is)
        if kid == "" and LEGACY_ID in self._ids:
            return LEGACY_ID
        return None

    def knows(self, kid: str) -> bool:
        return self._resolve(kid) is not None

    def rank(self, kid: str) -> int:
        """Position in the ring, oldest first; -1 when unknown. The audit chain uses it so a chain can only move forward."""
        found = self._resolve(kid)
        return -1 if found is None else self._ids.index(found)

    def material_for_checks(self) -> list[tuple[str, bytes]]:
        """For startup validation only (length, distinctness, development values). Not for signing."""
        raise NotImplementedError

    # -- using --------------------------------------------------------------------------------
    def _sign(self, kid: str, data: bytes) -> str:
        raise NotImplementedError

    def _verify(self, kid: str, data: bytes, signature: str) -> bool:
        raise NotImplementedError

    def sign(self, data: bytes) -> tuple[str, str]:
        """Sign with the active key. Returns (key id, hex signature)."""
        kid = self.active_id
        return kid, self._sign(kid, data)

    def verify(self, kid: str, data: bytes, signature: str) -> bool:
        found = self._resolve(kid)
        if found is None:
            return False
        try:
            return bool(self._verify(found, data, signature))
        except KeyringError:
            return False

    def mac(self, kid: str, data: bytes) -> str:
        """A keyed digest by id (HMAC rings only). The audit chain and leases use this."""
        found = self._resolve(kid)
        if found is None:
            raise KeyringError(f"{self.purpose}: unknown key id '{kid[:40]}'")
        return self._sign(found, data)

    def __repr__(self) -> str:  # ids only, never material
        return f"<{type(self).__name__} {self.purpose} ids={list(self._ids)} active={self._active!r}>"


class KeyRing(BaseRing):
    """Shared-secret HMAC-SHA256 ring."""

    algorithm = "hmac-sha256"

    def __init__(self, purpose: str, keys: Sequence[tuple[str, bytes]], active: str, *, legacy: bool = False) -> None:
        super().__init__(purpose, [k for k, _ in keys], active, legacy=legacy)
        for kid, material in keys:
            if not material:
                raise KeyringError(f"{purpose}: key '{kid}' is empty")
        self._keys = dict(keys)

    @classmethod
    def single(cls, purpose: str, key: bytes) -> KeyRing:
        """One key with no id: the development and test arrangement, and what signed data without ids was made with."""
        return cls(purpose, [("", key)], "", legacy=True)

    def material_for_checks(self) -> list[tuple[str, bytes]]:
        return list(self._keys.items())

    def _sign(self, kid: str, data: bytes) -> str:
        return hmac.new(self._keys[kid], data, hashlib.sha256).hexdigest()

    def _verify(self, kid: str, data: bytes, signature: str) -> bool:
        return hmac.compare_digest(self._sign(kid, data), signature)


class Ed25519Ring(BaseRing):
    """Public-key ring. Each entry is (id, private seed or None, public key). Entries without a private seed only verify."""

    algorithm = "ed25519"

    def __init__(self, purpose: str, keys: Sequence[tuple[str, bytes | None, bytes]], active: str | None) -> None:
        super().__init__(purpose, [k for k, _, _ in keys], active)
        from cryptography.hazmat.primitives.asymmetric import ed25519

        self._private: dict[str, ed25519.Ed25519PrivateKey] = {}
        self._public: dict[str, ed25519.Ed25519PublicKey] = {}
        self._raw: dict[str, bytes] = {}
        for kid, seed, public in keys:
            try:
                pub = ed25519.Ed25519PublicKey.from_public_bytes(public)
                if seed is not None:
                    priv = ed25519.Ed25519PrivateKey.from_private_bytes(seed)
                    if priv.public_key().public_bytes_raw() != public:
                        raise KeyringError(f"{purpose}: key '{kid}': the public key does not belong to the private key")
                    self._private[kid] = priv
            except ValueError:
                raise KeyringError(f"{purpose}: key '{kid}' is not a valid Ed25519 key") from None
            self._public[kid] = pub
            self._raw[kid] = seed if seed is not None else public
        if active is not None and active not in self._private:
            raise KeyringError(f"{purpose}: the active key '{active}' has no private key here, so it cannot sign")

    @property
    def private_ids(self) -> tuple[str, ...]:
        """Ids this process could sign with (it holds the private key). Empty for a verify-only ring."""
        return tuple(k for k in self._ids if k in self._private)

    def material_for_checks(self) -> list[tuple[str, bytes]]:
        return list(self._raw.items())

    def public_key(self, kid: str) -> bytes:
        return self._public[kid].public_bytes_raw()

    def _sign(self, kid: str, data: bytes) -> str:
        priv = self._private.get(kid)
        if priv is None:
            raise KeyringError(f"{self.purpose}: no private key for '{kid}' here")
        return priv.sign(data).hex()

    def _verify(self, kid: str, data: bytes, signature: str) -> bool:
        from cryptography.exceptions import InvalidSignature

        try:
            self._public[kid].verify(bytes.fromhex(signature), data)
        except (InvalidSignature, ValueError):
            return False
        return True

    def mac(self, kid: str, data: bytes) -> str:
        raise KeyringError(f"{self.purpose}: a public-key ring signs and verifies; it has no shared-secret MAC")


def as_ring(key_or_ring: bytes | BaseRing, purpose: str = "legacy") -> BaseRing:
    return key_or_ring if isinstance(key_or_ring, BaseRing) else KeyRing.single(purpose, key_or_ring)


# ---- files provider -------------------------------------------------------------------------------------------------
def _decode(purpose: str, kid: str, text: str, *, exactly: int | None = None) -> bytes:
    try:
        raw = base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        raise KeyringError(f"{purpose}: key '{kid}' is not valid base64") from None
    if exactly is not None and len(raw) != exactly:
        raise KeyringError(f"{purpose}: key '{kid}' must be exactly {exactly} bytes")
    if exactly is None and len(raw) < MIN_KEY_BYTES:
        raise KeyringError(f"{purpose}: key '{kid}' is shorter than {MIN_KEY_BYTES} bytes")
    return raw


def _read(directory: Path, purpose: str, name: str, kid: str) -> str | None:
    try:
        return (directory / name).read_text(encoding="ascii")
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise KeyringError(f"{purpose}: cannot read the key file for '{kid}'") from None


def _manifest(directory: Path, purpose: str) -> tuple[list[str], str | None, str]:
    try:
        manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KeyringError(f"{purpose}: cannot read {purpose}/{MANIFEST}") from None
    ids = manifest.get("keys") if isinstance(manifest, dict) else None
    active = manifest.get("active") if isinstance(manifest, dict) else None
    algorithm = manifest.get("algorithm", "hmac-sha256") if isinstance(manifest, dict) else None
    ok_active = isinstance(active, str) or (active is None and algorithm == "ed25519")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids) or not ok_active:
        raise KeyringError(f"{purpose}: {MANIFEST} must hold 'active' (text) and 'keys' (a list of key ids)")
    if algorithm not in ALGORITHMS:
        raise KeyringError(f"{purpose}: {MANIFEST} 'algorithm' must be one of {', '.join(ALGORITHMS)}")
    for kid in ids:
        if not KEY_ID_PATTERN.match(kid):
            raise KeyringError(f"{purpose}: key id '{kid[:40]}' must be 1-32 letters, digits, '.', '_' or '-'")
    return ids, active, algorithm


def load_ring_dir(root: str | Path, purpose: str) -> BaseRing:
    directory = Path(root) / purpose
    ids, active, algorithm = _manifest(directory, purpose)
    if algorithm == "hmac-sha256":
        keys: list[tuple[str, bytes]] = []
        for kid in ids:
            text = _read(directory, purpose, f"{kid}.key", kid)
            if text is None:
                raise KeyringError(f"{purpose}: cannot read the key file for '{kid}'")
            keys.append((kid, _decode(purpose, kid, text)))
        return KeyRing(purpose, keys, active)
    from cryptography.hazmat.primitives.asymmetric import ed25519

    entries: list[tuple[str, bytes | None, bytes]] = []
    for kid in ids:
        private = _read(directory, purpose, f"{kid}.key", kid)
        public = _read(directory, purpose, f"{kid}.pub", kid)
        if private is None and public is None:
            raise KeyringError(f"{purpose}: cannot read the key file for '{kid}'")
        seed = _decode(purpose, kid, private, exactly=32) if private is not None else None
        if seed is not None:
            derived = ed25519.Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
        pub = _decode(purpose, kid, public, exactly=32) if public is not None else derived
        entries.append((kid, seed, pub))
    return Ed25519Ring(purpose, entries, active)


def load_rings_dir(root: str | Path, purposes: Sequence[str]) -> dict[str, BaseRing]:
    return {p: load_ring_dir(root, p) for p in purposes}


def dir_fingerprint(root: str | Path, purposes: Sequence[str]) -> tuple:
    """Cheap change detector for a keys folder: names, sizes and modification times of the files that make up each ring."""
    out = []
    for p in purposes:
        d = Path(root) / p
        try:
            for f in sorted(d.iterdir()):
                st = f.stat()
                out.append((p, f.name, st.st_size, st.st_mtime_ns))
        except OSError:
            out.append((p, "<unreadable>"))
    return tuple(out)


# ---- live rings: pick up a rotation without a restart ---------------------------------------------------------------
class KeyStore:
    """Holds the current rings and swaps them when the key files change (checked at most every `min_interval` seconds).

    A reload that fails to load, fails validation, changes a ring's algorithm, or (for the audit ring) drops a key that is
    still needed to verify history is REFUSED: the previous rings keep working and the problem is logged and kept in
    `last_error`. Nothing is half-applied."""

    def __init__(self, load: Callable[[], dict[str, BaseRing]], fingerprint: Callable[[], object] | None = None, *,
                 min_interval: float = 5.0, clock: Callable[[], float] = time.monotonic, keep_all: Sequence[str] = ("audit",)) -> None:
        self._load = load
        self._fingerprint = fingerprint
        self._min_interval = min_interval
        self._clock = clock
        self._keep_all = tuple(keep_all)
        self._lock = threading.Lock()
        self._rings = load()
        self._seen = fingerprint() if fingerprint else None
        self._checked = clock()
        self.generation = 0
        self.last_error: str | None = None

    def __getitem__(self, purpose: str) -> LiveRing:
        if purpose not in self._rings:
            raise KeyError(purpose)
        return LiveRing(self, purpose)

    def __contains__(self, purpose: object) -> bool:
        return purpose in self._rings

    def purposes(self) -> list[str]:
        return list(self._rings)

    def current(self, purpose: str) -> BaseRing:
        self.refresh()
        return self._rings[purpose]

    def refresh(self, force: bool = False) -> bool:
        """Reload if the files changed. Returns True when new rings were applied."""
        if self._fingerprint is None:
            return False
        now = self._clock()
        if not force and now - self._checked < self._min_interval:
            return False
        with self._lock:
            if not force and self._clock() - self._checked < self._min_interval:
                return False
            self._checked = self._clock()
            seen = self._fingerprint()
            if seen == self._seen and not force:
                return False
            try:
                new = self._load()
                self._accept(new)
            except (KeyringError, RuntimeError) as exc:
                self.last_error = str(exc)
                self._seen = seen  # do not re-log the same bad state every interval; a further change retries
                log.error("key reload refused; keeping the previous keys: %s", exc)
                return False
            self._rings, self._seen = new, seen
            self.generation += 1
            self.last_error = None
            log.info("key rings reloaded (generation %d)", self.generation)
            return True

    def _accept(self, new: Mapping[str, BaseRing]) -> None:
        if set(new) != set(self._rings):
            raise KeyringError("a reload cannot add or remove a whole ring; restart to change which rings exist")
        for purpose, old in self._rings.items():
            if new[purpose].algorithm != old.algorithm:
                raise KeyringError(f"{purpose}: a reload cannot change the ring's algorithm")
            if purpose in self._keep_all and not (set(old.ids) <= set(new[purpose].ids)):
                gone = sorted(set(old.ids) - set(new[purpose].ids))
                raise KeyringError(f"{purpose}: a reload cannot drop keys still needed to verify history: {', '.join(gone)}")


class LiveRing(BaseRing):
    """A ring that always delegates to the store's current ring, so holders of it see a rotation."""

    def __init__(self, store: KeyStore, purpose: str) -> None:
        self._store = store
        self.purpose = purpose

    def _ring(self) -> BaseRing:
        return self._store.current(self.purpose)

    @property
    def algorithm(self) -> str:  # type: ignore[override]
        return self._ring().algorithm

    @property
    def active_id(self) -> str:
        return self._ring().active_id

    @property
    def can_sign(self) -> bool:
        return self._ring().can_sign

    @property
    def ids(self) -> tuple[str, ...]:
        return self._ring().ids

    def knows(self, kid: str) -> bool:
        return self._ring().knows(kid)

    def rank(self, kid: str) -> int:
        return self._ring().rank(kid)

    def material_for_checks(self) -> list[tuple[str, bytes]]:
        return self._ring().material_for_checks()

    def sign(self, data: bytes) -> tuple[str, str]:
        return self._ring().sign(data)

    def verify(self, kid: str, data: bytes, signature: str) -> bool:
        return self._ring().verify(kid, data, signature)

    def mac(self, kid: str, data: bytes) -> str:
        return self._ring().mac(kid, data)

    def __repr__(self) -> str:
        return f"<LiveRing {self.purpose}>"


# ---- operator tooling -------------------------------------------------------------------------------------------------
def _read_manifest(directory: Path) -> dict:
    path = directory / MANIFEST
    if not path.exists():
        return {"active": "", "keys": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_manifest(directory: Path, manifest: dict) -> None:
    (directory / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _write_new(path: Path, text: str, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(text + "\n")


def _prepare(root: str | Path, purpose: str, kid: str, algorithm: str) -> tuple[Path, dict]:
    if purpose not in PURPOSES:
        raise KeyringError(f"purpose must be one of {', '.join(PURPOSES)}")
    if not KEY_ID_PATTERN.match(kid):
        raise KeyringError("key id must be 1-32 letters, digits, '.', '_' or '-'")
    directory = Path(root) / purpose
    directory.mkdir(parents=True, exist_ok=True)
    manifest = _read_manifest(directory)
    if kid in manifest["keys"] or (directory / f"{kid}.key").exists() or (directory / f"{kid}.pub").exists():
        raise KeyringError(f"{purpose}: key '{kid}' already exists; key ids are never reused")
    have = manifest.get("algorithm", "hmac-sha256")
    if manifest["keys"] and have != algorithm:
        raise KeyringError(f"{purpose}: this ring uses {have}; it cannot also hold {algorithm} keys")
    if algorithm != "hmac-sha256":
        manifest["algorithm"] = algorithm
    return directory, manifest


def add_key(root: str | Path, purpose: str, kid: str, *, activate: bool = False, algorithm: str = "hmac-sha256") -> None:
    """Generate a new random key and add it to the ring as verify-only (or active, for the very first key)."""
    if algorithm not in ALGORITHMS:
        raise KeyringError(f"algorithm must be one of {', '.join(ALGORITHMS)}")
    directory, manifest = _prepare(root, purpose, kid, algorithm)
    if algorithm == "hmac-sha256":
        _write_new(directory / f"{kid}.key", base64.b64encode(secrets.token_bytes(GENERATED_KEY_BYTES)).decode(), 0o600)
    else:
        from cryptography.hazmat.primitives.asymmetric import ed25519

        priv = ed25519.Ed25519PrivateKey.generate()
        seed = priv.private_bytes_raw()
        _write_new(directory / f"{kid}.key", base64.b64encode(seed).decode(), 0o600)
        _write_new(directory / f"{kid}.pub", base64.b64encode(priv.public_key().public_bytes_raw()).decode(), 0o644)
    manifest["keys"].append(kid)
    if activate or not manifest["active"]:
        manifest["active"] = kid
    _write_manifest(directory, manifest)


def add_public_key(root: str | Path, purpose: str, kid: str, public_file: str | Path) -> None:
    """Add a verify-only Ed25519 key from a `.pub` file produced where the private key lives. The ring cannot sign with it."""
    directory, manifest = _prepare(root, purpose, kid, "ed25519")
    text = Path(public_file).read_text(encoding="ascii")
    _decode(purpose, kid, text, exactly=32)  # validates shape before anything is written
    _write_new(directory / f"{kid}.pub", "".join(text.split()), 0o644)
    first = not manifest["keys"]
    manifest["keys"].append(kid)
    if first:
        manifest["active"] = None  # a ring made only of public keys never signs
    _write_manifest(directory, manifest)


def activate_key(root: str | Path, purpose: str, kid: str) -> None:
    directory = Path(root) / purpose
    manifest = _read_manifest(directory)
    if kid not in manifest["keys"]:
        raise KeyringError(f"{purpose}: key '{kid}' is not in the ring; add it first")
    if manifest.get("algorithm") == "ed25519" and not (directory / f"{kid}.key").exists():
        raise KeyringError(f"{purpose}: key '{kid}' has no private key here, so it cannot be made active")
    manifest["active"] = kid
    _write_manifest(directory, manifest)


def remove_key(root: str | Path, purpose: str, kid: str) -> None:
    directory = Path(root) / purpose
    manifest = _read_manifest(directory)
    if kid not in manifest["keys"]:
        raise KeyringError(f"{purpose}: key '{kid}' is not in the ring")
    if manifest["active"] == kid:
        raise KeyringError(f"{purpose}: key '{kid}' is the active key; activate another first")
    manifest["keys"].remove(kid)
    _write_manifest(directory, manifest)
    (directory / f"{kid}.key").unlink(missing_ok=True)
    (directory / f"{kid}.pub").unlink(missing_ok=True)


def describe(root: str | Path, purposes: Sequence[str] = PURPOSES) -> list[str]:
    """One line per ring: ids and which is active. Never prints key material."""
    lines = []
    for p in purposes:
        try:
            ring = load_ring_dir(root, p)
            line = f"{p}: active={ring._active if ring._active is not None else '-'} keys={','.join(ring.ids)}"
            if ring.algorithm != "hmac-sha256":
                line += f" algorithm={ring.algorithm} signing={'yes' if ring.can_sign else 'no'}"
            lines.append(line)
        except KeyringError as exc:
            lines.append(f"{p}: PROBLEM {exc}")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m homereach.security.keyring", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name in ("add", "activate", "remove"):
        p = sub.add_parser(name)
        p.add_argument("directory")
        p.add_argument("purpose", choices=PURPOSES)
        p.add_argument("key_id")
    sub.choices["add"].add_argument("--activate", action="store_true", help="make it the active key straight away")
    sub.choices["add"].add_argument("--algorithm", choices=ALGORITHMS, default="hmac-sha256")
    pub = sub.add_parser("add-public", help="add a verify-only Ed25519 public key (a .pub file) to a ring")
    pub.add_argument("directory")
    pub.add_argument("purpose", choices=PURPOSES)
    pub.add_argument("key_id")
    pub.add_argument("public_file")
    check = sub.add_parser("check", help="validate every ring and list key ids (never key material)")
    check.add_argument("directory")
    check.add_argument("--purpose", action="append", choices=PURPOSES)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "add":
            add_key(args.directory, args.purpose, args.key_id, activate=args.activate, algorithm=args.algorithm)
        elif args.cmd == "add-public":
            add_public_key(args.directory, args.purpose, args.key_id, args.public_file)
        elif args.cmd == "activate":
            activate_key(args.directory, args.purpose, args.key_id)
        elif args.cmd == "remove":
            remove_key(args.directory, args.purpose, args.key_id)
        else:
            lines = describe(args.directory, args.purpose or PURPOSES)
            print("\n".join(lines))
            return 1 if any("PROBLEM" in line for line in lines) else 0
    except (KeyringError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
