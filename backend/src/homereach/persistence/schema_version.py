"""Is the database at the schema version this code expects? (OPS-2)

Deploys run `alembic upgrade head` as a separate step. This module is the check that the step happened: the API refuses to
start in production on any other state, and `/readyz` reports it. It never changes the database and returns no data, only
revision names.

    python -m homereach.persistence.schema_version      # exit 0 when at head, 1 otherwise; for deploy pipelines
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine

# backend/src/homereach/persistence/schema_version.py -> backend/migrations in a source checkout
_SOURCE_CHECKOUT = Path(__file__).resolve().parents[3] / "migrations"


@dataclass(frozen=True)
class SchemaStatus:
    state: str  # ok | behind | ahead | not_migrated | unverifiable
    current: str | None
    head: str | None

    @property
    def ok(self) -> bool:
        return self.state == "ok"

    def describe(self) -> str:
        return f"{self.state} (database={self.current or 'none'}, code expects={self.head or 'unknown'})"


def migrations_dir() -> Path | None:
    """HOMEREACH_MIGRATIONS_DIR, then ./migrations (container working dir), then the source checkout."""
    candidates = []
    if os.environ.get("HOMEREACH_MIGRATIONS_DIR"):
        candidates.append(Path(os.environ["HOMEREACH_MIGRATIONS_DIR"]))
    candidates += [Path.cwd() / "migrations", _SOURCE_CHECKOUT]
    return next((c for c in candidates if (c / "versions").is_dir()), None)


def schema_status(engine: Engine, script_dir: Path | None = None) -> SchemaStatus:
    script_dir = script_dir or migrations_dir()
    if script_dir is None:
        return SchemaStatus("unverifiable", None, None)  # cannot find the migration scripts to compare against
    try:
        scripts = ScriptDirectory(str(script_dir))
        heads = scripts.get_heads()
        if len(heads) != 1:
            return SchemaStatus("unverifiable", None, None)
        head = heads[0]
        with engine.connect() as conn:
            current = MigrationContext.configure(conn).get_current_revision()
    except Exception:  # any failure to read means we cannot vouch for the schema
        return SchemaStatus("unverifiable", None, None)
    if current is None:
        return SchemaStatus("not_migrated", None, head)
    if current == head:
        return SchemaStatus("ok", current, head)
    try:
        scripts.get_revision(current)
    except Exception:
        return SchemaStatus("ahead", current, head)  # the database was migrated by newer code than this
    return SchemaStatus("behind", current, head)


def main() -> int:
    from .db import make_engine

    status = schema_status(make_engine())
    print(f"schema: {status.describe()}")
    return 0 if status.ok else 1


if __name__ == "__main__":
    sys.exit(main())
