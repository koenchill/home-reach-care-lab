"""Reproduce the experiment.

    python -m homereach_science.run --out artifacts/tmp --verify-against artifacts/registry/booking_model.json
    python -m homereach_science.run --freeze     # rewrite the committed dataset, artifact, report and model card

`--verify-against` regenerates everything and fails if the frozen artifact's digest or signature no longer reproduces."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .experiment import run_experiment
from .generate import generate
from .modelcard import render
from .registry import build_artifact, canonical, verify_artifact

SCIENCE = Path(__file__).resolve().parents[2]
ROOT = SCIENCE.parents[1]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))  # LF on every platform so digests agree


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, help="write outputs under this directory")
    ap.add_argument("--freeze", action="store_true", help="write the committed artifacts (dataset, registry, docs/evaluation)")
    ap.add_argument("--verify-against", type=Path, help="committed artifact whose digest must reproduce")
    args = ap.parse_args(argv)
    if not (args.out or args.freeze or args.verify_against):
        ap.error("choose --out, --freeze or --verify-against")

    ds = generate()
    result = run_experiment(ds)
    artifact = build_artifact(result)
    verify_artifact(artifact)
    report_text = json.dumps(json.loads(canonical(result.report)), indent=2, sort_keys=True) + "\n"
    artifact_text = json.dumps(artifact, indent=2, sort_keys=True) + "\n"
    card = render(json.loads(canonical(result.report)), artifact)

    targets: list[tuple[Path, str]] = []
    if args.out:
        o = args.out
        targets += [(o / "data" / "synthetic_bookings.csv", ds.csv_text), (o / "data" / "synthetic_bookings.sha256", ds.digest + "\n"),
                    (o / "registry" / "booking_model.json", artifact_text), (o / "report.json", report_text),
                    (o / "model_card.md", card)]
    if args.freeze:
        a = SCIENCE / "artifacts"
        targets += [(a / "data" / "synthetic_bookings.csv", ds.csv_text), (a / "data" / "synthetic_bookings.sha256", ds.digest + "\n"),
                    (a / "registry" / "booking_model.json", artifact_text),
                    (ROOT / "docs" / "evaluation" / "report.json", report_text), (ROOT / "docs" / "evaluation" / "model_card.md", card)]
    for p, text in targets:
        _write(p, text)
        print(f"wrote {p}")

    if args.verify_against:
        committed = json.loads(args.verify_against.read_text(encoding="utf-8"))
        try:
            verify_artifact(committed)
        except ValueError as e:
            print(f"FAIL: committed artifact is not valid: {e}", file=sys.stderr)
            return 1
        if committed["digest_sha256"] != artifact["digest_sha256"]:
            diffs = sorted(k for k in artifact if artifact.get(k) != committed.get(k))
            print(f"FAIL: regenerated artifact digest differs from the frozen one; changed fields: {diffs}", file=sys.stderr)
            return 1
        print(f"OK: frozen artifact digest reproduces ({artifact['digest_sha256'][:16]}...)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
