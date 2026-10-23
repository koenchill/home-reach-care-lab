"""Tiny HTTP client for scripts/rotation-drill.ps1. Runs inside the API image (so it can mint development tokens with the image's own
code) on the drill's Docker network. Synthetic data only. Prints one short line per command so the drill script can compare it.

    python drill_client.py init               POST /workspace/initialize                -> HTTP status
    python drill_client.py lease              POST /offline/leases                      -> the lease token
    python drill_client.py sync TOKEN         POST /offline-sync with that lease        -> HTTP status
    python drill_client.py ready              GET  /readyz                              -> "<status> keys=<ok|stale|...>"

Used by scripts/restore-drill.ps1 as well (set DRILL_URL to that drill's API):

    python drill_client.py check NAME         GET  /readyz                              -> "<status> NAME=<value of that readiness check>"
    python drill_client.py epoch              GET  /system/recovery-epoch               -> "<status> stored=N floor=N behind=<true|false>"
    python drill_client.py advance EXPECTED   POST /system/recovery-epoch/advance       -> "<status> stored=N behind=<true|false>"
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from homereach.api.auth import mint_token

BASE = os.environ.get("DRILL_URL", "http://hr-drill-api:8000")
AUTH = os.environ.get("DRILL_AUTH_KEY", "dev-only-auth-key").encode()


def call(method: str, path: str, sub: str | None = None, roles: list[str] | None = None, body: dict | None = None) -> tuple[int, str]:
    headers = {"content-type": "application/json"}
    if sub:
        headers["authorization"] = "Bearer " + mint_token(AUTH, sub, "t1", roles or [])
    req = urllib.request.Request(BASE + path, method=method, headers=headers, data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()


def main() -> int:
    cmd = sys.argv[1]
    now = datetime.now(UTC)
    if cmd == "init":
        print(call("POST", "/api/v1/workspace/initialize", "coord-1", ["coordinator"], {})[0])
    elif cmd == "lease":
        status, text = call("POST", "/api/v1/offline/leases", "clin-1", ["field_clinician"],
                            {"device_id": "device-001", "shift_end": (now + timedelta(hours=6)).isoformat()})
        print(json.loads(text)["lease_token"] if status == 201 else f"ERROR {status}")
    elif cmd == "sync":
        print(call("POST", "/api/v1/offline-sync", "clin-1", ["field_clinician"], {
            "lease_token": sys.argv[2], "device_id": "device-001",
            "events": [{"client_event_id": "evt-drill-" + now.strftime("%H%M%S%f"), "action": "check_in", "appointment_id": "apt-missing",
                        "occurred_at": (now + timedelta(minutes=1)).isoformat()}]})[0])
    elif cmd == "ready":
        status, text = call("GET", "/readyz")
        print(f"{status} keys={json.loads(text).get('checks', {}).get('keys', '?')}")
    elif cmd == "check":
        status, text = call("GET", "/readyz")
        print(f"{status} {sys.argv[2]}={json.loads(text).get('checks', {}).get(sys.argv[2], '?')}")
    elif cmd == "epoch":
        status, text = call("GET", "/api/v1/system/recovery-epoch", "ops-1", ["platform_admin"])
        body = json.loads(text)
        print(f"{status} stored={body.get('stored')} floor={body.get('configured_floor')} behind={str(body.get('behind')).lower()}")
    elif cmd == "advance":
        status, text = call("POST", "/api/v1/system/recovery-epoch/advance", "ops-1", ["platform_admin"],
                            {"expected_epoch": int(sys.argv[2]), "rationale": "restore drill"})
        body = json.loads(text)
        print(f"{status} stored={body.get('stored')} behind={str(body.get('behind')).lower()}")
    else:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
