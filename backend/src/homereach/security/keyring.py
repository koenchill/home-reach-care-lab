"""Key rings (ID-2): every signing or MAC key has an id, so keys can be rotated without invalidating what they already signed.

Callers never handle key bytes. They ask a ring to `sign` (which uses the active key and reports its id), `mac`, or `verify`
a value against the key id that came with it. That is the shape a managed key service needs: a future provider whose keys
never leave the service implements the same four methods, and no call site changes.

Rotation is three steps (docs/runbooks/key-rotation.md): add the new key everywhere (verify-only), make it active, then remove
the old key once nothing signed with it can still be presented. The audit ring is the exception: old keys must stay so the
history keeps verifying.

Files layout read by `load_ring_dir` (the interim provider until a key service is chosen, human gate H2.1):

    <dir>/<purpose>/keyring.json   {"active": "2026-10", "keys": ["2026-04", "2026-10"]}   (oldest first)
    <dir>/<purpose>/<id>.key       the key, base64 text, at least 32 bytes once decoded

Messages here name key ids and purposes, never key material.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path

PURPOSES = ("audit", "lease", "job", "artifact")
KEY_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
MIN_KEY_BYTES = 32
MANIFEST = "keyring.json"
LEGACY_ID = "legacy"
GENERATED_KEY_BYTES = 48


class KeyringError(Exception):
    """A ring could not be built or a key id is not usable."""


class KeyRing:
    def __init__(self, purpose: str, keys: Sequence[tuple[str, bytes]], active: str, *, legacy: bool = False) -> None:
        if not keys:
            raise KeyringError(f"{purpose}: a key ring needs at least one key")
        ids = [k for k, _ in keys]
        if len(set(ids)) != len(ids):
            raise KeyringError(f"{purpose}: key ids must be unique")
        for kid, material in keys:
            if not legacy and not KEY_ID_PATTERN.match(kid):
                raise KeyringError(f"{purpose}: key id '{kid[:40]}' must be 1-32 letters, digits, '.', '_' or '-'")
            if not material:
                raise KeyringError(f"{purpose}: key '{kid}' is empty")
        if active not in ids:
            raise KeyringError(f"{purpose}: the active key '{active}' is not in the ring")
        self.purpose = purpose
        self._ids = tuple(ids)
        self._keys = dict(keys)
        self._active = active
        self._legacy = legacy and len(keys) == 1

    # -- construction -------------------------------------------------------------------------
    @classmethod
    def single(cls, purpose: str, key: bytes) -> KeyRing:
        """One key with no id: the development and test arrangement, and what signed data without ids was made with."""
        return cls(purpose, [("", key)], "", legacy=True)

    # -- reading ------------------------------------------------------------------------------
    @property
    def active_id(self) -> str:
        return self._active

    @property
    def ids(self) -> tuple[str, ...]:
        return self._ids

    def _resolve(self, kid: str) -> str | None:
        """The ring's own id for a value's key id, or None. Data signed before ids existed carries an empty id; a ring can
        take it over by holding a key named 'legacy' (the old key, carried forward so existing history keeps verifying)."""
        if kid in self._keys:
            return kid
        if self._legacy:
            return ""  # a single unnamed key verifies whatever id the value carries (it is the only key there is)
        if kid == "" and LEGACY_ID in self._keys:
            return LEGACY_ID
        return None

    def _material(self, kid: str) -> bytes | None:
        found = self._resolve(kid)
        return None if found is None else self._keys[found]

    def knows(self, kid: str) -> bool:
        return self._resolve(kid) is not None

    def rank(self, kid: str) -> int:
        """Position in the ring, oldest first; -1 when unknown. The audit chain uses it so a chain can only move forward."""
        found = self._resolve(kid)
        return -1 if found is None else self._ids.index(found)
    def material_for_checks(self) -> list[tuple[str, bytes]]:
        """For startup validation only (length, distinctness). Not for signing."""
        return list(self._keys.items())

    # -- using --------------------------------------------------------------------------------
    def mac(self, kid: str, data: bytes) -> str:
        material = self._material(kid)
        if material is None:
            raise KeyringError(f"{self.purpose}: unknown key id '{kid[:40]}'")
        return hmac.new(material, data, hashlib.sha256).hexdigest()

    def sign(self, data: bytes) -> tuple[str, str]:
        """Sign with the active key. Returns (key id, hex MAC)."""
        return self._active, self.mac(self._active, data)

    def verify(self, kid: str, data: bytes, signature: str) -> bool:
        material = self._material(kid)
        if material is None:
            return False
        return hmac.compare_digest(hmac.new(material, data, hashlib.sha256).hexdigest(), signature)


def as_ring(key_or_ring: bytes | KeyRing, purpose: str = "legacy") -> KeyRing:
    return key_or_ring if isinstance(key_or_ring, KeyRing) else KeyRing.single(purpose, key_or_ring)


# ---- files provider -------------------------------------------------------------------------------
def _decode_key(purpose: str, kid: str, text: str) -> bytes:
    try:
        raw = base64.b64decode("".join(text.split()), validate=True)
    except (binascii.Error, ValueError):
        raise KeyringError(f"{purpose}: key '{kid}' is not valid base64") from None
    if len(raw) < MIN_KEY_BYTES:
        raise KeyringError(f"{purpose}: key '{kid}' is shorter than {MIN_KEY_BYTES} bytes")
    return raw

def load_ring_dir(root: str | Path, purpose: str) -> KeyRing:
    directory = Path(root) / purpose
    try:
        manifest = json.loads((directory / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise KeyringError(f"{purpose}: cannot read {purpose}/{MANIFEST}") from None
    ids = manifest.get("keys") if isinstance(manifest, dict) else None
    active = manifest.get("active") if isinstance(manifest, dict) else None
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) for i in ids) or not isinstance(active, str):
        raise KeyringError(f"{purpose}: {MANIFEST} must hold 'active' (text) and 'keys' (a list of key ids)")
    keys: list[tuple[str, bytes]] = []
    for kid in ids:
        if not KEY_ID_PATTERN.match(kid):
            raise KeyringError(f"{purpose}: key id '{kid[:40]}' must be 1-32 letters, digits, '.', '_' or '-'")
        try:
            text = (directory / f"{kid}.key").read_text(encoding="ascii")
        except (OSError, ValueError):
            raise KeyringError(f"{purpose}: cannot read the key file for '{kid}'") from None
        keys.append((kid, _decode_key(purpose, kid, text)))
    return KeyRing(purpose, keys, active)


def load_rings_dir(root: str | Path, purposes: Sequence[str]) -> dict[str, KeyRing]:
    return {p: load_ring_dir(root, p) for p in purposes}


# ---- operator tooling -------------------------------------------------------------------------------
def _read_manifest(directory: Path) -> dict:
    path = directory / MANIFEST
    if not path.exists():
        return {"active": "", "keys": []}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_manifest(directory: Path, manifest: dict) -> None:
    (directory / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def add_key(root: str | Path, purpose: str, kid: str, *, activate: bool = False) -> None:
    """Generate a new random key and add it to the ring as verify-only (or active, for the very first key)."""
    if purpose not in PURPOSES:
        raise KeyringError(f"purpose must be one of {', '.join(PURPOSES)}")
    if not KEY_ID_PATTERN.match(kid):
        raise KeyringError("key id must be 1-32 letters, digits, '.', '_' or '-'")
    directory = Path(root) / purpose
    directory.mkdir(parents=True, exist_ok=True)
    manifest = _read_manifest(directory)
    if kid in manifest["keys"] or (directory / f"{kid}.key").exists():
        raise KeyringError(f"{purpose}: key '{kid}' already exists; key ids are never reused")
    path = directory / f"{kid}.key"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as fh:
        fh.write(base64.b64encode(secrets.token_bytes(GENERATED_KEY_BYTES)).decode() + "\n")
    manifest["keys"].append(kid)
    if activate or not manifest["active"]:
        manifest["active"] = kid
    _write_manifest(directory, manifest)


def activate_key(root: str | Path, purpose: str, kid: str) -> None:
    directory = Path(root) / purpose
    manifest = _read_manifest(directory)
    if kid not in manifest["keys"]:
        raise KeyringError(f"{purpose}: key '{kid}' is not in the ring; add it first")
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


def describe(root: str | Path, purposes: Sequence[str] = PURPOSES) -> list[str]:
    """One line per ring: ids and which is active. Never prints key material."""
    lines = []
    for p in purposes:
        try:
            ring = load_ring_dir(root, p)
            lines.append(f"{p}: active={ring.active_id} keys={','.join(ring.ids)}")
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
    check = sub.add_parser("check", help="validate every ring and list key ids (never key material)")
    check.add_argument("directory")
    check.add_argument("--purpose", action="append", choices=PURPOSES)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "add":
            add_key(args.directory, args.purpose, args.key_id, activate=args.activate)
        elif args.cmd == "activate":
            activate_key(args.directory, args.purpose, args.key_id)
        elif args.cmd == "remove":
            remove_key(args.directory, args.purpose, args.key_id)
        else:
            lines = describe(args.directory, args.purpose or PURPOSES)
            print("\n".join(lines))
            return 1 if any("PROBLEM" in line for line in lines) else 0
    except KeyringError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
