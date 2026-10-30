"""The seventeen Appendix A scaffolds: the in-repo behavior is tested, and no human gate is signed."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from homereach.api.settings import Settings
from homereach.domain.caregap import owners_assigned
from homereach.domain.clinical_review import assert_in_scope, population_scope
from homereach.domain.degraded import recovery_targets
from homereach.domain.device import policy
from homereach.domain.errors import DomainError
from homereach.domain.evv import (
    EvvRecordReference,
    evv_applies,
    state_confirmation_recorded,
    submission_allowed,
)
from homereach.domain.rights import claim_information_blocking_exception, fulfill, open_request
from homereach.domain.safety import drill_recorded
from homereach.infra.plan import view as plan_view
from homereach.integration.ingest import match_policy
from homereach.integration.system_auth import accept_partner
from homereach.retention.purge import STANDARD_DAYS
from homereach.scoring.experiment import ethics_determination
from homereach.scoring.provenance import record

from .apihelp import Env
from .test_scoring import new_exp

ROOT = Path(__file__).resolve().parents[2]


def test_patient_rights_stay_open_and_no_information_blocking_exception_is_claimed():
    request = open_request("access")
    assert request.status == "open"
    with pytest.raises(DomainError, match="privacy officer"):
        fulfill(request)
    with pytest.raises(DomainError, match="information-blocking"):
        claim_information_blocking_exception()
    with pytest.raises(DomainError):
        open_request("export_everything")


def test_evv_is_not_submitted_and_minors_are_out_of_scope():
    assert state_confirmation_recorded() is False
    record = EvvRecordReference(
        "a1",
        None,
        {
            "service_type": "pcs",
            "individual_receiving": "p",
            "date": "2026-10-27",
            "location": "home",
            "individual_providing": "c",
            "start_end_time": "09-10",
        },
    )
    assert record.complete
    assert evv_applies("Medicaid", "PCS", True, True) is False
    assert submission_allowed(record, "Medicaid", "PCS", True) is False
    assert population_scope() == {"minors": None, "proxies": None}
    assert_in_scope(is_minor=False, acting_through_proxy=False)
    with pytest.raises(DomainError, match="H0.2"):
        assert_in_scope(is_minor=True, acting_through_proxy=False)


def test_drills_are_not_recorded_and_recovery_targets_are_not_met():
    assert drill_recorded() is False
    targets = recovery_targets()
    assert targets["rpo_hours"] == 1 and targets["rto_hours"] == 4 and targets["met"] is False


def test_partner_auth_identity_match_device_and_care_gap_owners():
    assert accept_partner("caller-supplied-secret")["accepted"] is False
    assert accept_partner(None)["configured"] is False
    assert match_policy()["automatic"] is False and match_policy()["thresholds_approved"] is False
    device = policy()
    assert device["shared_device_supported"] is False and device["session_survives_reload"] is False
    assert device["mdm_enrolled"] is False
    assert owners_assigned() is False


def test_idempotency_retention_and_provenance_name_what_is_not_connected():
    assert Settings().idempotency_ttl_hours == 48
    assert STANDARD_DAYS["idempotency_receipt"] == 30
    assert plan_view()["applied"] is False
    facts = record()
    assert facts["kms_connected"] is False and "dev-signed" in facts["committed_model"]
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pip-audit" in workflow and "cyclonedx-py" in workflow and "npm sbom" in workflow


def test_production_does_not_start_an_experiment_and_a_reference_is_not_ethics():
    assert ethics_determination() == {"decided": False, "kind": None}
    env = Env()
    env.init()
    created = new_exp(env)
    assert created["ethics_determined"] is False
    env.app.state.settings = dataclasses.replace(env.app.state.settings, env="production")
    refused = env.call(
        "POST", f"/experiments/{created['id']}/start", "sci", json={"approval_ref": "GOV-2026-014"}
    )
    assert refused.status_code == 422
    assert "H6.1" in refused.json()["error"]["message"]
