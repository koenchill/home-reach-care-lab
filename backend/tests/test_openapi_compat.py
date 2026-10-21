"""The breaking-change checker flags what it should and passes additive changes (synthetic fixtures only)."""

from __future__ import annotations

import copy
import json
from pathlib import Path

from homereach.api.openapi_compat import breaking_changes, main

SPEC = Path(__file__).resolve().parents[2] / "docs" / "openapi.json"


def base() -> dict:
    return {
        "paths": {
            "/a": {"get": {"parameters": [{"name": "q", "in": "query", "required": False}],
                           "responses": {"200": {}, "404": {}}},
                   "post": {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/AIn"}}}},
                            "responses": {"200": {}}}},
        },
        "components": {"schemas": {
            "AIn": {"properties": {"x": {"type": "string"}, "kind": {"type": "string", "enum": ["a", "b"]}}, "required": ["x"]},
            "Out": {"properties": {"id": {"type": "string"}}, "required": ["id"]},
        }},
    }


def test_identical_and_additive_changes_pass():
    old = base()
    assert breaking_changes(old, copy.deepcopy(old)) == []
    new = copy.deepcopy(old)
    new["paths"]["/b"] = {"get": {"responses": {"200": {}}}}
    new["paths"]["/a"]["get"]["responses"]["500"] = {}
    new["paths"]["/a"]["get"]["parameters"].append({"name": "opt", "in": "query", "required": False})
    new["components"]["schemas"]["AIn"]["properties"]["extra"] = {"type": "string"}
    new["components"]["schemas"]["AIn"]["properties"]["kind"]["enum"].append("c")
    new["components"]["schemas"]["Out"]["required"].append("later")  # response-only schema: not breaking
    assert breaking_changes(old, new) == []


def test_each_breaking_change_is_flagged():
    cases = {
        "removed operation: POST /a": lambda d: d["paths"]["/a"].pop("post"),
        "removed response 404: GET /a": lambda d: d["paths"]["/a"]["get"]["responses"].pop("404"),
        "new required parameter id (query): GET /a": lambda d: d["paths"]["/a"]["get"]["parameters"].append(
            {"name": "id", "in": "query", "required": True}),
        "parameter q became required: GET /a": lambda d: d["paths"]["/a"]["get"]["parameters"][0].update(required=True),
        "removed property: Out.id": lambda d: d["components"]["schemas"]["Out"]["properties"].pop("id"),
        "changed type: Out.id": lambda d: d["components"]["schemas"]["Out"]["properties"]["id"].update(type="integer"),
        "removed enum value 'b': AIn.kind": lambda d: d["components"]["schemas"]["AIn"]["properties"]["kind"]["enum"].remove("b"),
        "newly required request property: AIn.kind": lambda d: d["components"]["schemas"]["AIn"]["required"].append("kind"),
        "removed schema: Out": lambda d: d["components"]["schemas"].pop("Out"),
    }
    for expected, mutate in cases.items():
        new = base()
        mutate(new)
        assert expected in breaking_changes(base(), new), expected


def test_cli_exit_codes_and_the_committed_contract_is_compatible_with_itself(tmp_path, capsys):
    assert main(["x", str(SPEC), str(SPEC)]) == 0
    spec = json.loads(SPEC.read_text(encoding="utf-8"))
    path = next(iter(spec["paths"]))
    broken = copy.deepcopy(spec)
    broken["paths"].pop(path)
    f = tmp_path / "new.json"
    f.write_text(json.dumps(broken), encoding="utf-8")
    assert main(["x", str(SPEC), str(f)]) == 1
    assert "removed operation" in capsys.readouterr().out
    assert main(["x"]) == 2
