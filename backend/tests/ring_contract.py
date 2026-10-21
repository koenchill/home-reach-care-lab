"""The provider contract for key rings, as executable checks (docs/adr/0005-key-management.md, "Provider contract").

Anything that signs or verifies for this system, whether files on disk, a hardware module or a managed key service, is a `BaseRing`.
A provider is acceptable when `check_signing_ring` (and, for the verify-only side of a pair, `check_verify_only_ring`) pass for
it. Nothing here touches key material: the checks use only `sign`, `verify`, `knows`, `rank`, `ids` and `active_id`.
"""

from __future__ import annotations

import pytest

from homereach.security.keyring import BaseRing, KeyringError

DATA = b"the payload being protected"


def check_signing_ring(ring: BaseRing, older: str, active: str) -> None:
    """`ring` holds `older` then `active` (oldest first) and signs with `active`."""
    assert set(ring.ids) >= {older, active}
    assert ring.can_sign and ring.active_id == active
    assert ring.rank(older) < ring.rank(active)
    assert ring.knows(older) and ring.knows(active)
    assert not ring.knows("never-issued") and ring.rank("never-issued") == -1

    kid, signature = ring.sign(DATA)
    assert kid == active and isinstance(signature, str) and signature
    assert ring.verify(kid, DATA, signature)
    assert not ring.verify(kid, DATA + b"!", signature), "a changed payload must not verify"
    assert not ring.verify(kid, DATA, signature[:-1] + ("0" if signature[-1] != "0" else "1")), "a changed signature must not verify"
    assert not ring.verify(older, DATA, signature), "a signature belongs to the key that made it"
    assert not ring.verify("never-issued", DATA, signature), "an unknown key id fails closed"
    assert not ring.verify(kid, DATA, ""), "an empty signature must not verify"
    assert not ring.verify(kid, DATA, "not-hex"), "a malformed signature is a failure, not an exception"
    assert repr(ring) and signature not in repr(ring)


def check_verify_only_ring(verifier: BaseRing, signer: BaseRing) -> None:
    """`verifier` is the other side of a public-key pair: it accepts what `signer` signs and can never sign itself."""
    assert not verifier.can_sign
    with pytest.raises(KeyringError):
        verifier.sign(DATA)
    with pytest.raises(KeyringError):
        _ = verifier.active_id
    kid, signature = signer.sign(DATA)
    assert verifier.verify(kid, DATA, signature)
    assert not verifier.verify(kid, DATA + b"!", signature)
