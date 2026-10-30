"""The ten previously unstarted roadmap rows now have a tested repo-side fact, and none of them is closed."""

from __future__ import annotations

import re
from pathlib import Path

from homereach.api.settings import Settings
from homereach.domain.openwork import (
    CANDIDATE_FIELDS,
    CHARTER_TASKS,
    ROWS,
    baseline,
    charter,
    exercise,
    partner,
    production_display_problem,
    scope,
    sizing,
    view,
)
from homereach.infra.plan import view as plan_view
from homereach.integration.messages import ingest

from .apihelp import Env

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "governance" / "open-work.md").read_text(encoding="utf-8")
ROW = re.compile(r"^\| ([A-Z]+-\d+) \| ([^|]+) \| ([^|]+) \|$")


def document_rows() -> list[tuple[str, str, str]]:
    return [tuple(p.strip() for p in m.groups()) for line in DOC.splitlines() if (m := ROW.match(line))]


def test_the_rows_match_the_document_and_every_one_stays_open():
    rows = document_rows()
    assert [r[0] for r in rows] == [r.id for r in ROWS]
    assert len(ROWS) == 10
    for doc, row in zip(rows, ROWS, strict=True):
        assert doc == (row.id, row.repo_does, row.stays_open)
    body = view()
    assert body["open_count"] == 10 and body["signed_count"] == 0
    assert [r["status"] for r in body["rows"]] == ["open"] * 10


def test_the_staging_plan_names_the_decided_shape_and_is_not_applied():
    body = plan_view()
    assert body["applied"] is False and body["reviewed"] is False and body["stands_up"] is False
    assert body["subscription_id"] is None and body["agreement_signed"] is False
    assert body["primary_region"] == "eastus" and body["recovery_region"] == "westus"
    assert [c["name"] for c in body["components"]] == [
        "network",
        "tls",
        "waf",
        "secrets",
        "database",
        "recovery_copy",
        "logs",
        "compute",
    ]
    assert all(c["requirement"] for c in body["components"])


def test_hl7_and_x12_are_refused_without_a_parsed_field():
    assert ingest("MSH|^~\\&|X").parsed is None and ingest("MSH|^~\\&|X").family == "hl7v2"
    assert ingest("ISA*00*").family == "x12" and ingest("ISA*00*").parsed is None
    assert ingest("PID|1").family == "unknown" and ingest("").family == "empty"
    assert ingest("  MSH|PID|PV1").parsed is None
    for raw in ("MSH|a", "ISA*b", "whatever", ""):
        assert ingest(raw).code == "unsupported_message"


def test_a_partner_field_is_kept_only_when_the_list_names_it(monkeypatch):
    from homereach.integration.permissions import stored_partner_fields

    assert stored_partner_fields({"language": "en", "note": "x"}) == {}
    monkeypatch.setattr(
        "homereach.integration.permissions.partner",
        lambda: {"agreement_signed": True, "permitted_fields": ["language"], "approved": True, "candidates": []},
    )
    assert stored_partner_fields({"language": "en", "note": "x"}) == {"language": "en"}
    monkeypatch.setattr(
        "homereach.integration.permissions.partner",
        lambda: {"agreement_signed": False, "permitted_fields": ["language"], "approved": False, "candidates": []},
    )
    assert stored_partner_fields({"language": "en"}) == {}


def test_the_partner_field_list_is_empty_and_ezra_enchill_owns_the_charter():
    fields = partner()
    assert (
        fields["agreement_signed"] is False
        and fields["approved"] is False
        and fields["permitted_fields"] == []
    )
    assert "language" in fields["candidates"] and fields["candidates"] == list(CANDIDATE_FIELDS)
    text = (ROOT / "docs" / "decision-charter.md").read_text(encoding="utf-8")
    names = [
        line.split("|")[1].strip()
        for line in text.splitlines()
        if line.startswith("| ") and not line.startswith("| Task") and not line.startswith("| ---")
    ]
    assert names == list(CHARTER_TASKS)
    owners = charter()
    assert owners["intended_use_approved"] is False
    assert [t["owner"] for t in owners["tasks"]] == ["Ezra Enchill, percythedragonslayer@gmail.com"] * len(CHARTER_TASKS)
    assert "Ezra Enchill, percythedragonslayer@gmail.com" in text


def test_scope_baseline_exercise_and_sizing_stay_unaccepted():
    assert scope() == {
        "payer_mix": None,
        "evv_switched_on": False,
        "minors": None,
        "proxy_scope": None,
        "retention_longer_than_working": None,
    }
    assert baseline()["captured"] is False and baseline()["reference"] == "synthetic"
    assert baseline()["subgroup_attributes_approved"] is False
    walked = exercise()
    assert walked["run"] is False and walked["findings_closed"] == 0 and walked["h71_closed"] is False
    assert len(walked["steps"]) == 6
    targets = sizing()
    assert (
        targets["rpo_hours"] == 1 and targets["rto_hours"] == 4 and targets["pilot_requests_per_second"] == 10
    )
    assert targets["accepted"] is False and targets["final_acceptance"] is False


def test_production_refuses_display_while_the_review_is_unsigned():
    assert production_display_problem("shadow") is None
    assert "H0.6" in production_display_problem("display")
    shadow = Settings(env="production", score_display_mode="shadow")
    shown = Settings(env="production", score_display_mode="display")
    try:
        shadow.validate_for_production()
    except RuntimeError as exc:
        assert "FDA CDS" not in str(exc)
    else:
        raise AssertionError("a bare production settings object still fails the other production checks")
    try:
        shown.validate_for_production()
    except RuntimeError as exc:
        assert "FDA CDS" in str(exc)
    else:
        raise AssertionError("display mode must not start in production")


def test_staff_can_read_the_rows_and_cannot_close_one():
    env = Env()
    response = env.call("GET", "/system/open-work", "coord")
    assert response.status_code == 200
    body = response.json()
    assert body["signed_count"] == 0 and body["open_count"] == 10
    assert body["rows"][0]["id"] == "OPS-8" and body["rows"][-1]["id"] == "GOV-10"
    assert body["plan"]["applied"] is False and body["plan"]["stands_up"] is False
    assert body["sample_refusal"]["parsed"] is None and body["sample_refusal"]["family"] == "hl7v2"
    assert body["partner"]["permitted_fields"] == []
    assert body["sizing"]["accepted"] is False
    assert env.call("GET", "/system/open-work", "audit").status_code == 403
    assert env.call("POST", "/system/open-work", "coord", {}).status_code == 405
    spec = env.app.openapi()["paths"]["/api/v1/system/open-work"]
    assert set(spec) == {"get"}


def test_the_human_gate_document_is_still_all_open():
    gates = (ROOT / "docs" / "human-gates.md").read_text(encoding="utf-8")
    assert re.search(r"^\| H0\.1 \|.*\| Complete, Ezra Enchill, 2026-10-28 \|$", gates, re.M)
    assert re.search(r"^\| H0\.3 \|.*\| Complete, Ezra Enchill, 2026-10-28 \|$", gates, re.M)
    assert re.search(r"^\| H0\.6 \|.*\| Open \|$", gates, re.M)
    assert re.search(r"^\| H7\.1 \|.*\| Open \|$", gates, re.M)
