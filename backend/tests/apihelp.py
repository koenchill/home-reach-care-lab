from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from homereach.api.app import create_app
from homereach.api.auth import HmacIdentity, mint_token
from homereach.api.settings import Settings
from homereach.persistence import models as M
from homereach.persistence import services as svc

NOW = datetime(2026, 10, 19, 14, 0, tzinfo=UTC)
TENANT = "t1"
KEY = b"test-auth-key"
JOB_KEY = b"test-job-key"
USERS = {
    "coord": ("coord-1", ["coordinator"]),
    "sched": ("sched-1", ["scheduler"]),
    "rev": ("rev-1", ["clinical_reviewer"]),
    "clin1": ("clin-1", ["field_clinician"]),
    "clin2": ("clin-2", ["field_clinician"]),
    "sci": ("sci-1", ["applied_scientist"]),
    "ops": ("ops-1", ["operations_leader"]),
    "oncall": ("oncall-1", ["on_call_supervisor"]),
    "audit": ("aud-1", ["auditor"]),
    "priv": ("priv-1", ["privacy_officer"]),
    "admin": ("admin-1", ["platform_admin"]),
    "recon": ("recon-1", ["reconciliation_owner"]),
    "tadmin": ("tadm-1", ["tenant_admin"]),
    "opspriv": ("opspriv-1", ["operations_leader", "privacy_officer"]),  # can take break-glass and could review it (not their own)
    "other_tenant": ("coord-9", ["coordinator"]),
}


class Env:
    def __init__(self, url: str | None = None, clock_now: datetime = NOW, mono=None, **settings_kwargs) -> None:
        if url is None:
            engine = create_engine("sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        else:
            from homereach.persistence.db import make_engine
            engine = make_engine(url)
        self.settings = Settings(env="dev", database_url=url or "sqlite+pysqlite://", auth_key=KEY,
                                 audit_key=b"test-audit-key", lease_key=b"test-lease-key", job_key=JOB_KEY, **settings_kwargs)
        self.identity = HmacIdentity(KEY)
        self.now = clock_now
        kwargs = {"monotonic": mono} if mono else {}
        self.app = create_app(self.settings, engine=engine, identity=self.identity, clock=lambda: self.now, **kwargs)
        self.client = TestClient(self.app, raise_server_exceptions=False)

    def token(self, who: str, tenant: str | None = None) -> str:
        sub, roles = USERS[who]
        tenant = tenant or ("t2" if who == "other_tenant" else TENANT)
        return mint_token(KEY, sub, tenant, roles)

    def call(self, method: str, path: str, who: str = "coord", json=None, headers=None, **kw):
        h = {"authorization": f"Bearer {self.token(who)}", **(headers or {})}
        return self.client.request(method, f"/api/v1{path}" if path.startswith("/") and not path.startswith("/api") else path,
                                   json=json, headers=h, **kw)

    def init(self, who: str = "coord"):
        r = self.call("POST", "/workspace/initialize", who, json={})
        assert r.status_code == 200, r.text
        return r

    def session(self):
        return self.app.state.session_factory()

    def first_slot(self, referral_id: str, clinician: str | None = None) -> dict:
        r = self.call("GET", f"/referrals/{referral_id}/slots")
        assert r.status_code == 200, r.text
        slots = [s for s in r.json()["slots"] if clinician in (None, s["clinician_id"])]
        assert slots, r.json()
        return slots[0]

    def book(self, referral_id: str, slot: dict, version: int | None = None, key: str | None = None, who: str = "coord"):
        if version is None:
            version = self.call("GET", f"/referrals/{referral_id}").json()["version"]
        return self.call("POST", "/appointments", who, json={
            "referral_id": referral_id, "clinician_id": slot["clinician_id"], "start": slot["start"],
            "expected_referral_version": version, "rationale": "Patient selected a feasible slot."},
            headers={"idempotency-key": key or f"key-{uuid.uuid4().hex[:16]}"})

    def add_ready_referral(self, rid: str, like: str = "S-101") -> None:
        with self.session() as s:
            base = s.get(M.Referral, like)
            s.add(M.Referral(
                id=rid, tenant_id=TENANT, source_ref=f"syn-{rid}", patient_ref=f"pt-{rid}", state="ready", service=base.service,
                service_priority=base.service_priority, region=base.region, language=base.language, patient_location=f"loc-{rid}",
                patient_windows=base.patient_windows, assigned_to=base.assigned_to, received_at=NOW - timedelta(days=2),
                state_entered_at=NOW - timedelta(days=2), version=1))
            for k in ("order", "eligibility", "agreement", "supporting_data"):
                s.add(M.Verification(id=svc.new_id("ver"), tenant_id=TENANT, referral_id=rid, kind=k, verified_at=NOW,
                                     effective_from=NOW - timedelta(days=1), expires_at=NOW + timedelta(days=60),
                                     source_ref="syn", verified_by="coord-1", rationale="seed"))
            s.commit()

    def confirm(self, appt_id: str, ext: str = "EXT-1") -> None:
        """Simulate the worker acknowledging the booking at the authoritative scheduler."""
        with self.session() as s:
            a = s.get(M.Appointment, appt_id)
            svc.apply_appointment_command(s, a, "confirm", "system", "worker", NOW, "source acknowledged",
                                          {"external_id": ext, "source_version": 1}, "corr-test")
            s.commit()
