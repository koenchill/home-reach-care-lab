"""The eight decisions to start match docs/governance/first-eight.md, and the service cannot perform one."""

from __future__ import annotations

import re
from pathlib import Path

from homereach.domain.packets import PACKETS, is_signed, view

from .apihelp import Env

ROOT = Path(__file__).resolve().parents[2]
DOC = (ROOT / "docs" / "governance" / "first-eight.md").read_text(encoding="utf-8")
ROW = re.compile(r"^\| (\d+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$")


def document_rows() -> list[tuple[str, str, str, str, str, str, str]]:
    return [tuple(p.strip() for p in m.groups()) for line in DOC.splitlines() if (m := ROW.match(line))]


def test_the_packets_match_the_document_and_every_one_stays_open():
    rows = document_rows()
    assert [int(r[0]) for r in rows] == [p.order for p in PACKETS]
    assert len(PACKETS) == 8
    for row, packet in zip(rows, PACKETS, strict=True):
        order, gates, who, action, written, held, status = row
        assert packet.order == int(order)
        assert packet.gates == gates
        assert packet.who == who
        assert packet.action == action
        assert packet.written == written
        assert packet.held == held
        assert status == "Open"
        assert is_signed(packet.order) is False
    body = view()
    assert body["open_count"] == 8 and body["signed_count"] == 0
    assert [p["status"] for p in body["packets"]] == ["open"] * 8
    assert [p["order"] for p in body["packets"]] == list(range(1, 9))


def test_an_unknown_packet_is_not_treated_as_signed():
    try:
        is_signed(9)
    except KeyError:
        return
    raise AssertionError("an unknown packet must not count as signed")


def test_staff_can_read_the_packets_and_cannot_perform_one():
    env = Env()
    response = env.call("GET", "/system/decision-packets", "coord")
    assert response.status_code == 200
    body = response.json()
    assert body["signed_count"] == 0 and body["open_count"] == 8
    assert body["packets"][0]["gates"] == "H0.3, H2.1"
    assert body["packets"][-1]["gates"] == "H0.8"
    assert "does not create an account" in body["packets"][0]["held"]
    assert env.call("GET", "/system/decision-packets", "audit").status_code == 403
    assert env.call("POST", "/system/decision-packets", "coord", {}).status_code == 405


def test_the_application_exposes_no_write_route_for_the_packets():
    spec = Env().app.openapi()["paths"]["/api/v1/system/decision-packets"]
    assert set(spec) == {"get"}


def test_the_human_gate_document_is_still_the_only_status_record():
    gates = (ROOT / "docs" / "human-gates.md").read_text(encoding="utf-8")
    assert "| Open |" in gates
    assert "| Complete, Ezra Enchill, 2026-10-28 |" in gates
    assert "| Signed |" not in gates
