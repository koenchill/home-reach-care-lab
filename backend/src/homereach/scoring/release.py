"""Release signing for model artifacts (GOV-7).

Training produces an artifact signed only with the development key, marked `synthetic_demo_only`. Serving in production accepts one
thing: an artifact whose approval record is complete and whose digest is signed by the release pipeline's Ed25519 private key,
checked by a ring that holds public keys only and cannot sign (`Settings.ring_problems`). The key that signs never reaches the API.

This tool is the release pipeline's step. It does not approve anything: it refuses to sign an artifact that claims `approved`
without who approved it and when, and it records every signature in a hash-chained log. The independent review itself (GOV-7) is a
human act that produces the approval record; a signature here only says the release pipeline's key holder released this exact
content.

    python -m homereach.scoring.release sign   --keys RELEASE_DIR --artifact in.json --out out.json --log signed.jsonl --operator NAME
    python -m homereach.scoring.release verify --keys API_DIR --artifact out.json
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from homereach.security import chainlog
from homereach.security.keyring import BaseRing, KeyringError, load_ring_dir

from .artifact import SIGNATURE_ALGS, ModelLoadError, canonical_digest, check_content, verify

NAME = r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$"


class ReleaseError(Exception):
    """The artifact was not signed."""


def sign_artifact(artifact: dict, ring: BaseRing, *, recompute_digest: bool = False) -> dict:
    """A copy of `artifact` signed with the ring's active Ed25519 key. Refuses anything the serving side would refuse."""
    if ring.algorithm != "ed25519" or not ring.can_sign:
        raise ReleaseError("release signing needs an Ed25519 ring that holds a private key (the release pipeline's ring)")
    body = {k: v for k, v in artifact.items() if k not in ("digest_sha256", "signature")}
    if recompute_digest:
        artifact = {**body, "digest_sha256": canonical_digest(body)}
    else:
        artifact = {**body, "digest_sha256": artifact.get("digest_sha256")}
    try:
        digest = check_content(artifact)
    except ModelLoadError as exc:
        raise ReleaseError(f"{exc}; not signed") from None
    approval = artifact.get("approval", {})
    if approval.get("status") == "approved" and not (approval.get("approved_by") and approval.get("approved_at")):
        raise ReleaseError("an approved model needs approval.approved_by and approval.approved_at; not signed")
    if approval.get("status") not in ("approved", "synthetic_demo_only"):
        raise ReleaseError(f"approval status '{approval.get('status')}' is not servable; not signed")
    kid, sig = ring.sign(digest.encode())
    return {**artifact, "signature": {"alg": SIGNATURE_ALGS["ed25519"], "key_id": kid, "value": sig}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m homereach.scoring.release", description="Sign and check model artifacts.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sign = sub.add_parser("sign", help="sign an artifact with the release pipeline's private key and log it")
    sign.add_argument("--keys", required=True, help="the release folder (an artifact ring with a private key)")
    sign.add_argument("--artifact", required=True)
    sign.add_argument("--out", required=True)
    sign.add_argument("--log", required=True)
    sign.add_argument("--operator", required=True)
    sign.add_argument("--recompute-digest", action="store_true",
                      help="the content was edited on purpose (for example the approval record was filled in); sign what is in the file now")
    check = sub.add_parser("verify", help="check an artifact against an API-side key folder (what serving would do)")
    check.add_argument("--keys", required=True)
    check.add_argument("--artifact", required=True)
    vlog = sub.add_parser("verify-log", help="check the signing log's hash chain")
    vlog.add_argument("path")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "sign":
            import re

            if not re.match(NAME, args.operator):
                raise ReleaseError("operator must be 1-64 letters, digits or . _ : @ -")
            artifact = json.loads(Path(args.artifact).read_text(encoding="utf-8"))
            signed = sign_artifact(artifact, load_ring_dir(args.keys, "artifact"), recompute_digest=args.recompute_digest)
            chainlog.append(args.log, {"at": datetime.now(UTC).isoformat(), "operator": args.operator, "model": signed["model_version"],
                                       "digest": signed["digest_sha256"], "status": signed["approval"]["status"],
                                       "kid": signed["signature"]["key_id"]})  # logged before the signed file exists
            Path(args.out).write_text(json.dumps(signed, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(f"signed {signed['model_version']} digest={signed['digest_sha256'][:16]}... key={signed['signature']['key_id']} "
                  f"status={signed['approval']['status']}")
        elif args.cmd == "verify":
            artifact = json.loads(Path(args.artifact).read_text(encoding="utf-8"))
            verify(artifact, load_ring_dir(args.keys, "artifact"))
            print(f"valid: {artifact['model_version']} key={artifact['signature']['key_id']} status={artifact['approval']['status']}")
        else:
            print(f"ok: {chainlog.verify(args.path)} records chain")
    except (KeyringError, ReleaseError, chainlog.ChainLogError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ModelLoadError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())