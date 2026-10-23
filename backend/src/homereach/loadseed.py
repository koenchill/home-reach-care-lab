"""Synthetic volume for load tests (OPS-10): many fictional referrals and clinicians, so a load run measures a system of a realistic size
instead of the ten referrals `workspace/initialize` plants.

    python -m homereach.loadseed --tenant t1 --referrals 2000 --clinicians 40
    python -m homereach.loadseed --tenant t1 --referrals 2000 --staging        # a staging system runs with HOMEREACH_ENV=production

FICTIONAL DATA ONLY. Everything written has `source_system = "synthetic"`, ids starting `L-` and `lc-`, and opaque hashed patient
references. Safe by construction:

- **Never on top of real data.** It refuses a tenant that holds any referral whose source system is not `synthetic`. Real data is
  ingested under its source's name, so a mistyped tenant or database cannot receive fake volume.
- **Production settings need `--staging`.** `configuration.md` says to run staging with `HOMEREACH_ENV=production`, so the flag is how
  a person says "this is staging, not production". The data check above still applies either way.
- **Once.** It refuses if its own rows already exist; `POST /workspace/reset` (not available in production) clears them with the rest.
- **Repeatable.** The same `--seed` gives the same rows, so two runs measure the same data.

It does not call `workspace/initialize`: it adds to whatever the tenant has and marks the tenant initialised if it was not.
Exit status: 0 done, 1 refused or failed, 2 misuse. The report is counts only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from homereach.persistence.models import Clinician, Referral, ResourcePool, Tenant, Verification
from homereach.persistence.services import (
    _local_iv,  # the seed's own helper: a local-time interval as UTC strings
)

SOURCE = "synthetic"
REFERRAL_PREFIX = "L-"
CLINICIAN_PREFIX = "lc-"
MAX_REFERRALS = 200_000
MAX_CLINICIANS = 2_000
REGIONS = ("north", "south", "east", "west")
SERVICES = (("skilled_visit", 75), ("wound_care", 25))  # the two services the seeded clinicians are scoped for
# (state, weight): most of a queue is ready or waiting on paperwork; a few are held or need clinical review
STATES = (("ready", 55), ("validation_pending", 25), ("on_hold", 8), ("needs_clinical_review", 12))
VERIFICATION_KINDS = ("order", "eligibility", "agreement", "supporting_data")
CHUNK = 500


class SeedRefused(Exception):
    """A safety refusal. The message is safe to print."""


def _pick(rng: random.Random, weighted: tuple[tuple[str, int], ...]) -> str:
    return rng.choices([v for v, _ in weighted], weights=[w for _, w in weighted], k=1)[0]


def _check_safe(session: Session, tenant_id: str) -> None:
    other = session.execute(
        select(func.count()).select_from(Referral).where(Referral.tenant_id == tenant_id, Referral.source_system != SOURCE)).scalar_one()
    if other:
        raise SeedRefused("this tenant holds referrals from a real source system; volume is never added on top of real data")
    ours = session.execute(
        select(func.count()).select_from(Referral).where(Referral.tenant_id == tenant_id, Referral.id.like(f"{REFERRAL_PREFIX}%"))).scalar_one()
    if ours:
        raise SeedRefused("volume rows already exist for this tenant; reset the workspace first (not available in production)")


def seed_volume(session: Session, tenant_id: str, *, referrals: int, clinicians: int, now: datetime, owner: str = "coord-1",
                seed: int = 1) -> dict[str, int]:
    """Add fictional clinicians and referrals. Returns counts. The caller commits."""
    if not 0 <= referrals <= MAX_REFERRALS or not 0 <= clinicians <= MAX_CLINICIANS:
        raise SeedRefused(f"--referrals must be 0 to {MAX_REFERRALS} and --clinicians 0 to {MAX_CLINICIANS}")
    tenant = session.get(Tenant, tenant_id)
    if tenant is None:
        tenant = Tenant(id=tenant_id, name="Synthetic Home Care Org")
        session.add(tenant)
        session.flush()
    _check_safe(session, tenant_id)
    rng = random.Random(seed)
    base = (now.astimezone(UTC) + timedelta(days=1)).date()
    days = [base + timedelta(days=i) for i in range(7)]
    shifts = [_local_iv(d, 9, 17) for d in days if d.weekday() < 5] or [_local_iv(days[0], 9, 17)]
    team = sorted({owner, "coord-1", "rev-1"})
    far = now + timedelta(days=60)

    clinician_rows = []
    for i in range(clinicians):
        cid = f"{CLINICIAN_PREFIX}{i + 1:04d}"
        clinician_rows.append(Clinician(
            id=cid, tenant_id=tenant_id, user_subject=f"clin-{cid}", languages=["en", "es"] if rng.random() < 0.25 else ["en"],
            service_areas=rng.sample(REGIONS, k=rng.choice((1, 2, 2, 3))), scope=["skilled_visit", "wound_care"][: rng.choice((1, 2))],
            license_state="NY", license_ref=f"pv-{cid}", license_expires=date(2027, 12, 31), license_verified=now.date() - timedelta(days=30),
            shifts=shifts, home_base="depot"))
    session.add_all(clinician_rows)
    if clinicians and session.get(ResourcePool, "interp-es") is None:
        session.add(ResourcePool(id="interp-es", tenant_id=tenant_id, kind="interpreter", capacity=max(1, clinicians // 10)))

    added_verifications = 0
    for start in range(0, referrals, CHUNK):
        batch: list[Any] = []
        for i in range(start, min(start + CHUNK, referrals)):
            rid = f"{REFERRAL_PREFIX}{i + 1:06d}"
            state = _pick(rng, STATES)
            service = _pick(rng, SERVICES)
            lang = "es" if rng.random() < 0.12 else "en"
            age = rng.randint(0, 14)
            d = days[rng.randrange(len(days))]
            h1 = rng.choice((9, 10, 12, 13))
            batch.append(Referral(
                id=rid, tenant_id=tenant_id, source_system=SOURCE, source_ref=f"syn-{rid}",
                patient_ref=f"pt-{hashlib.sha1(rid.encode()).hexdigest()[:10]}", state=state, service=service,
                service_priority=rng.choice((1, 2, 2, 3, 3, 3)), region=rng.choice(REGIONS), language=lang, interpreter_ok=lang != "en",
                patient_location=f"loc-{rid}", patient_windows=[_local_iv(d, h1, 17)], equipment=[], assigned_to=team,
                hold_reason="awaiting patient callback" if state == "on_hold" else None,
                received_at=now - timedelta(days=age), state_entered_at=now - timedelta(days=age), version=1))
            if state in ("ready", "needs_clinical_review", "on_hold"):
                for kind in VERIFICATION_KINDS:
                    batch.append(Verification(
                        id=f"ver-{rid}-{kind[:3]}", tenant_id=tenant_id, referral_id=rid, kind=kind, verified_at=now - timedelta(days=age),
                        effective_from=now - timedelta(days=age), expires_at=far, source_ref=f"syn-ver-{rid}-{kind}",
                        verified_by="coord-1", rationale="synthetic volume"))
                    added_verifications += 1
        session.add_all(batch)
        session.flush()  # keep memory flat for a large run; parents are written before their children in each chunk
    if tenant.initialized_at is None:
        tenant.initialized_at = now
    return {"referrals": referrals, "clinicians": clinicians, "verifications": added_verifications}


def main(argv: list[str] | None = None, *, out: Any = None, err: Any = None) -> int:
    out, err = out or sys.stdout, err or sys.stderr
    p = argparse.ArgumentParser(prog="python -m homereach.loadseed", description="Add fictional referrals and clinicians for load tests.")
    p.add_argument("--tenant", required=True)
    p.add_argument("--referrals", type=int, default=2000)
    p.add_argument("--clinicians", type=int, default=40)
    p.add_argument("--seed", type=int, default=1, help="the same seed gives the same rows")
    p.add_argument("--staging", action="store_true", help="required when HOMEREACH_ENV=production (staging runs with production settings)")
    try:
        a = p.parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2

    from homereach.api.settings import Settings
    from homereach.persistence.db import make_engine, session_factory, tenant_session

    try:
        settings = Settings()
        if settings.env == "production" and not a.staging:
            print("error: HOMEREACH_ENV=production; pass --staging only if this is a staging system holding no real data", file=err)
            return 2
        factory = session_factory(make_engine(settings.database_url))
        with tenant_session(factory, a.tenant) as s:
            report = seed_volume(s, a.tenant, referrals=a.referrals, clinicians=a.clinicians, now=datetime.now(UTC), seed=a.seed)
    except SeedRefused as exc:
        print(f"refused: {exc}", file=err)
        return 1
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=err)
        return 1
    print(json.dumps({"tenant": a.tenant, "seed": a.seed, **report}, sort_keys=True), file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
