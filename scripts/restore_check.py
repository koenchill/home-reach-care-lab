"""What `scripts/restore-drill.ps1` looks at in a database, run inside the API image so it uses the application's own code.

    python restore_check.py        prints one JSON line:
      audit_rows, audit_head (hash of the newest record), audit_ok (the whole chain verifies with the audit key),
      stored_epoch, schema_ok, tables_without_forced_rls (tenant tables where row-level security is not enabled and forced; PostgreSQL only)

Reads HOMEREACH_DATABASE_URL and the development keys from the environment. Synthetic data only. Read-only: it changes nothing.
"""

from __future__ import annotations

import json

from sqlalchemy import func, select, text
from sqlalchemy.orm import sessionmaker

from homereach.api.settings import Settings
from homereach.persistence import epoch
from homereach.persistence.audit_sink import SqlAuditSink
from homereach.persistence.db import make_engine
from homereach.persistence.models import TENANT_TABLES, AuditEventRow
from homereach.persistence.schema_version import schema_status


def main() -> int:
    settings = Settings()
    engine = make_engine(settings.database_url)
    audit_ring = settings.load_keyrings()["audit"]
    with sessionmaker(engine, expire_on_commit=False)() as session:
        head = session.execute(select(AuditEventRow).order_by(AuditEventRow.seq.desc()).limit(1)).scalars().first()
        rows = session.execute(select(func.count()).select_from(AuditEventRow)).scalar_one()
        result = {
            "audit_rows": rows,
            "audit_head": head.hash if head else None,
            "audit_ok": SqlAuditSink(audit_ring).verify(session) is None,
            "stored_epoch": epoch.stored_epoch(session),
            "schema_ok": schema_status(engine).ok,
        }
    weak: list[str] = []
    if engine.dialect.name == "postgresql":
        with engine.connect() as conn:
            found = {r[0]: (r[1], r[2]) for r in conn.execute(text(
                "SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = ANY(:names)"), {"names": list(TENANT_TABLES)})}
        weak = sorted(name for name in TENANT_TABLES if found.get(name) != (True, True))
    result["tables_without_forced_rls"] = weak
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
