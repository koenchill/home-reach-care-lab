"""Readiness checks behind `/readyz` (OPS-3).

`/healthz` answers "is the process alive" and never touches a dependency, so an orchestrator restarts a hung process but does not
restart a healthy one because the database is down. `/readyz` answers "should this instance receive traffic": it checks the
dependencies a request needs. Responses carry check names and ok/fail only. Reasons are logged server-side without payloads.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import text

from homereach.persistence import epoch
from homereach.persistence.schema_version import schema_status

log = logging.getLogger("homereach")

OK, FAIL, SKIPPED = "ok", "fail", "skipped"
# A key rotation was refused and the previous keys are still in use. The instance keeps serving (the old keys still work),
# but the check is visible so someone fixes the key folder before the old keys are retired.
STALE = "stale"
# The database holds a lower recovery epoch than this deployment has used (see `persistence/epoch.py`): it was probably restored and
# not yet fenced. The instance keeps serving, because the effective epoch is still the higher of the stored value and the floor, but
# the check is visible and alerted until an operator advances the epoch. Failing readiness would take away the API the operator needs.
BEHIND = "behind"


def run_checks(state: Any) -> dict[str, str]:
    """`state` is `app.state`. Dependent checks fail when the database does, so a down database is never reported as ready."""
    settings = state.settings
    checks: dict[str, str] = {}

    try:
        with state.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        checks["database"] = OK
    except Exception as exc:  # any failure means not ready
        log.error("readiness: database check failed (%s)", type(exc).__name__)
        checks["database"] = FAIL

    if checks["database"] == FAIL:
        checks["schema"] = checks["recovery_epoch"] = FAIL
    else:
        if state.engine.dialect.name == "sqlite":
            checks["schema"] = SKIPPED  # development and tests create the schema directly; there is no Alembic history
        else:
            status = schema_status(state.engine)
            if not status.ok:
                log.error("readiness: schema %s", status.describe())
            checks["schema"] = OK if status.ok else FAIL
        try:
            with state.session_factory() as session:
                status_ = epoch.check(state, epoch.stored_epoch(session))
            if status_.behind:
                log.error("readiness: the database recovery epoch is behind what this deployment has used; "
                          "if it was restored, advance the epoch (docs/runbooks/backup-restore.md)")
            checks["recovery_epoch"] = BEHIND if status_.behind else OK
        except Exception as exc:
            log.error("readiness: recovery epoch unreadable (%s)", type(exc).__name__)
            checks["recovery_epoch"] = FAIL

    keys = getattr(state, "keys", None)
    if hasattr(keys, "refresh"):
        keys.refresh()  # readiness is polled all the time, so it also drives the (throttled) check for a key rotation
    last_error = getattr(keys, "last_error", None)
    if last_error:
        log.error("readiness: key reload refused, still using the previous keys")
    checks["keys"] = STALE if last_error else OK

    if settings.enable_pilot_prediction:
        checks["model"] = OK if state.model is not None else FAIL
    else:
        checks["model"] = SKIPPED
    return checks


def is_ready(checks: dict[str, str]) -> bool:
    return all(v in (OK, SKIPPED, STALE, BEHIND) for v in checks.values())
