"""Helpers: key-ring directories in the layout the files provider reads (ID-2). Keys are random per call."""

from __future__ import annotations

import base64
import json
import tempfile
from pathlib import Path

from homereach.security.keyring import PURPOSES, add_key, add_public_key

# Production settings need an absolute path in an existing directory; "/tmp/..." is neither on Windows.
EPOCH_SEEN_FILE = str(Path(tempfile.gettempdir()) / "homereach-epoch-seen")


def issuer_dir(root: Path) -> Path:
    """Where the claim issuer's private key lives for a production-shaped key directory (never inside `root`)."""
    return root.parent / f"{root.name}-issuer"


def make_key_dir(root: Path, kid: str = "k1", purposes: tuple[str, ...] = PURPOSES, *, production: bool = False) -> Path:
    """`production=True` builds what production requires: job and artifact rings of public keys only (the signer keeps the private key)."""
    for purpose in purposes:
        if production and purpose in ("job", "artifact"):  # signed by someone else; this process only verifies
            add_key(issuer_dir(root), purpose, kid, algorithm="ed25519")
            add_public_key(root, purpose, kid, issuer_dir(root) / purpose / f"{kid}.pub")
        else:
            add_key(root, purpose, kid)
    return root


def manifest(root: Path, purpose: str) -> dict:
    return json.loads((root / purpose / "keyring.json").read_text(encoding="utf-8"))


def key_text(root: Path, purpose: str, kid: str) -> str:
    return (root / purpose / f"{kid}.key").read_text(encoding="ascii")


_SHARED: Path | None = None


def shared_key_dir() -> str:
    """One throwaway directory of valid key rings for tests that only need production settings to be valid."""
    global _SHARED
    if _SHARED is None:
        _SHARED = make_key_dir(Path(tempfile.mkdtemp(prefix="homereach-keys-")), production=True)
    return str(_SHARED)


def write_ring(root: Path, purpose: str, kid: str, material: bytes) -> None:
    """A ring holding exactly this key (for tests that need a particular key, such as the development artifact key)."""
    directory = root / purpose
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{kid}.key").write_text(base64.b64encode(material).decode(), encoding="ascii")
    (directory / "keyring.json").write_text(json.dumps({"active": kid, "keys": [kid]}), encoding="utf-8")
