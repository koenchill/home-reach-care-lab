"""Write or verify the committed OpenAPI artifact (docs/openapi.json).

CI fails when the generated schema differs from the committed one, so every contract change is reviewed in a PR.
Run `python -m homereach.api.export_openapi ../docs/openapi.json` to update; use `--check` in CI."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy.pool import StaticPool

from .app import create_app
from .settings import Settings


def build_schema() -> dict:
    from sqlalchemy import create_engine

    engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    app = create_app(Settings(env="dev", database_url="sqlite+pysqlite://"), engine=engine)
    return app.openapi()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    text = json.dumps(build_schema(), indent=2, sort_keys=True) + "\n"
    p = Path(args.path)
    if args.check:
        if not p.exists() or p.read_text(encoding="utf-8").replace("\r\n", "\n") != text:
            print(f"{p} is out of date. Run: python -m homereach.api.export_openapi {p}", file=sys.stderr)
            return 1
        print("openapi up to date")
        return 0
    p.write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
