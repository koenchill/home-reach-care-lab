"""The human-gate catalog matches docs/human-gates.md, and the service cannot sign one."""

from __future__ import annotations

import re
from pathlib import Path

from homereach.domain.gates import GATES, is_signed, view

from .apihelp import Env

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "human-gates.md").read_text(encoding="utf-8")
ROW = re.compile(r"^\| (H\d+\.\d+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$")


def document_rows() -> list[tuple[str, str, str, str, str]]:
    return [tuple(p.strip() for p in m.groups()) for line in DOC.splitlines() if (m := ROW.match(line))]


def test_the_catalog_matches_the_document_and_h01_and_h03_are_signed():
    rows = document_rows()
    assert [r[0] for r in rows] == [g.id for g in GATES]
    assert len(GATES) == 18
    for row, gate in zip(rows, GATES, strict=True):
        gate_id, title, phase, role, status = row
        assert gate.id == gate_id
        assert gate.title == title
        assert gate.phase == phase
        assert gate.accountable_role == role
        if gate_id in ("H0.1", "H0.3"):
            assert status == "Complete, Ezra Enchill, 2026-10-28"
            assert is_signed(gate_id) is True
        else:
            assert status == "Open"
            assert is_signed(gate_id) is False
    body = view()
    assert body["open_count"] == 16 and body["signed_count"] == 2
    signed = {g["id"]: g["status"] for g in body["gates"]}
    assert signed["H0.1"] == signed["H0.3"] == "Complete, Ezra Enchill, 2026-10-28"
    assert sum(status == "open" for status in signed.values()) == 16
    assert [g["id"] for g in body["gates"]] == [g.id for g in GATES]


def test_an_unknown_gate_is_not_treated_as_signed():
    try:
        is_signed("H9.9")
    except KeyError:
        return
    raise AssertionError("an unknown gate must not count as signed")


def test_staff_can_read_the_gates_and_cannot_sign_one():
    env = Env()
    response = env.call("GET", "/system/human-gates", "coord")
    assert response.status_code == 200
    body = response.json()
    assert body["signed_count"] == 2 and body["open_count"] == 16
    by_id = {g["id"]: g for g in body["gates"]}
    assert by_id["H0.1"]["status"] == by_id["H0.3"]["status"] == "Complete, Ezra Enchill, 2026-10-28"
    assert "does not approve an intended use" in by_id["H0.1"]["held"]
    assert "does not sign an agreement" in by_id["H0.3"]["held"]
    assert body["gates"][0]["id"] == "H0.1" and body["gates"][-1]["id"] == "H7.1"
    assert env.call("GET", "/system/human-gates", "audit").status_code == 403
    assert env.call("POST", "/system/human-gates", "coord", {}).status_code == 405


def test_the_application_exposes_no_write_route_for_the_gates():
    spec = Env().app.openapi()["paths"]["/api/v1/system/human-gates"]
    assert set(spec) == {"get"}
