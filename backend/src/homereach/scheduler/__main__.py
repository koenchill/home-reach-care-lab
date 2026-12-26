"""One pass of the jobs a host can run, then exit (OPS-6, INT-4).

    python -m homereach.scheduler

Off unless `HOMEREACH_SCHEDULER=on`. On reads one signed claim per file from `HOMEREACH_SCHEDULER_CLAIMS`. The issuer
wrote those files. This process does not sign claims and does not loop. The purge is always a dry run. Executing a
purge stays `python -m homereach.retention --execute`. Turning this on is not a hosted scheduler and does not close H2.1.

Exit status: 0 done (including off), 1 a claim was refused or a command failed, 2 misuse.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from homereach.domain.errors import DomainError


def main(argv: list[str] | None = None) -> int:
    """Run one tick, or report that the scheduler is off. `argv` is accepted so a test can call this; it is unused."""
    del argv
    from homereach.api.settings import Settings

    settings = Settings()
    try:
        settings.validate_for_production()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if settings.scheduler != "on":
        print("scheduler is off")
        return 0
    directory = Path(settings.scheduler_claims)
    if not settings.scheduler_claims or not directory.is_dir():
        print("HOMEREACH_SCHEDULER_CLAIMS must be a directory of claim files", file=sys.stderr)
        return 2
    try:
        claims = _load_claims(directory)
    except (DomainError, OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    report = _run(settings, claims)
    print(json.dumps(report, sort_keys=True))
    if any(row.get("status") in ("refused", "failed") for row in report.values()):
        return 1
    if report.get("audit.full_pass", {}).get("bad"):
        return 1
    return 0


def _load_claims(directory: Path) -> dict:
    from homereach.api.auth import decode_claim

    found: dict = {}
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        claim = decode_claim(path.read_text(encoding="utf-8").strip())
        if claim.command in found:
            raise ValueError(f"two claims for {claim.command}")
        found[claim.command] = claim
    tenants = {claim.tenant_id for claim in found.values()}
    if len(tenants) > 1:
        raise ValueError("claim files name more than one tenant")
    return found


def _run(settings, claims: dict) -> dict:
    from homereach.api.app import create_app
    from homereach.integration.jobs import JobContext
    from homereach.integration.tick import tick
    from homereach.retention.purge import RetentionPolicy

    app = create_app(settings)
    ctx = JobContext(
        app.state.session_factory,
        app.state.audit_sink,
        app.state.keys["job"],
        datetime.now(UTC),
        "scheduler",
        settings.recovery_epoch,
    )
    return tick(
        ctx,
        claims,
        policy=RetentionPolicy.from_env_value(settings.retention_days),
        audit_full_pass=settings.audit_full_pass,
    )


if __name__ == "__main__":
    sys.exit(main())
