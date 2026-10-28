"""A reconciliation owner records one outcome. Unknown stays open. A score cannot write it."""

from __future__ import annotations

from sqlalchemy import select

from homereach.integration.cdc import export_facts
from homereach.integration.jobs import run_publish
from homereach.persistence import models as M

from .apihelp import TENANT, Env
from .test_integration import claim, jc


def test_unknown_stays_open_until_the_reconciliation_owner_records_it():
    env = Env()
    env.init()
    booked = env.book("S-101", env.first_slot("S-101", "C-1"), key="outcome-book-01").json()["appointment"]
    appointment_id = booked["id"]
    score = env.call("GET", "/referrals/S-101/support-score", "coord")
    assert score.status_code != 200
    denied = env.call(
        "POST",
        f"/appointments/{appointment_id}/outcome",
        "coord",
        json={
            "command": "reconcile_patient_noncompletion",
            "rationale": "the source says the patient cancelled",
            "expected_version": 0,
            "source_ref": "src-visit-1",
            "cause": "patient_declined",
        },
    )
    assert denied.status_code == 403
    open_row = env.call("GET", f"/appointments/{appointment_id}/outcome", "recon")
    assert open_row.status_code == 200
    assert open_row.json() == {"appointment_id": appointment_id, "state": "open", "version": 0}
    cause = "patient declined the visit after the reminder"
    recorded = env.call(
        "POST",
        f"/appointments/{appointment_id}/outcome",
        "recon",
        json={
            "command": "reconcile_patient_noncompletion",
            "rationale": "the source confirmed the patient cancelled",
            "expected_version": 0,
            "source_ref": "src-visit-1",
            "cause": cause,
        },
    )
    assert recorded.status_code == 200, recorded.text
    assert recorded.json()["state"] == "not_completed_patient"
    assert recorded.json()["version"] == 1
    again = env.call(
        "POST",
        f"/appointments/{appointment_id}/outcome",
        "recon",
        json={
            "command": "reconcile_completed",
            "rationale": "trying to overwrite",
            "expected_version": 1,
            "encounter_reference": "enc-1",
            "authenticated_evidence": "ev-1",
        },
    )
    assert again.status_code == 409
    run_publish(jc(env), claim("job.publish_analytical"))
    with env.session() as s:
        blob = " ".join(str(row.payload) for row in s.execute(select(M.ChangeFeed)).scalars())
        facts = " ".join(str(row) for row in export_facts(s, TENANT))
    assert cause not in blob and cause not in facts
    assert "not_completed_patient" in blob
