"""Breaking-change check for the OpenAPI contract (Appendix A #44).

`python -m homereach.api.openapi_compat OLD.json NEW.json` exits 1 and lists every change that could break an existing client.
Policy: docs/governance/api-lifecycle.md. A deliberate breaking change should be a new versioned path, not an edit.

Flagged: a removed path, method or response status; a new required parameter; a removed or retyped property; a removed enum
value; a newly required property in a request body. Additions are never flagged. This is a conservative structural check, not a
proof of compatibility."""

from __future__ import annotations

import json
import sys
from typing import Any

METHODS = ("get", "put", "post", "delete", "patch", "options", "head")


def _ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def _request_schema_names(doc: dict) -> set[str]:
    """Component schemas reachable from any requestBody (where a newly required property would break callers)."""
    schemas = doc.get("components", {}).get("schemas", {})
    seen: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                name = _ref_name(ref)
                if name not in seen:
                    seen.add(name)
                    walk(schemas.get(name, {}))
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for item in doc.get("paths", {}).values():
        for m in METHODS:
            body = (item.get(m) or {}).get("requestBody")
            if body:
                walk(body)
    return seen


def _type_of(prop: dict) -> Any:
    if "$ref" in prop:
        return ("ref", _ref_name(prop["$ref"]))
    if "anyOf" in prop or "oneOf" in prop:
        return ("union", json.dumps(prop.get("anyOf") or prop.get("oneOf"), sort_keys=True))
    return (prop.get("type"), prop.get("format"), json.dumps(prop.get("items"), sort_keys=True) if "items" in prop else None)


def breaking_changes(old: dict, new: dict) -> list[str]:
    out: list[str] = []
    old_paths, new_paths = old.get("paths", {}), new.get("paths", {})
    for path, item in old_paths.items():
        for m in METHODS:
            if m not in item:
                continue
            where = f"{m.upper()} {path}"
            nitem = new_paths.get(path, {})
            if m not in nitem:
                out.append(f"removed operation: {where}")
                continue
            o, n = item[m], nitem[m]
            for code in o.get("responses", {}):
                if code not in n.get("responses", {}):
                    out.append(f"removed response {code}: {where}")
            old_req = {(p.get("name"), p.get("in")) for p in o.get("parameters", []) if p.get("required")}
            old_all = {(p.get("name"), p.get("in")) for p in o.get("parameters", [])}
            for p in n.get("parameters", []):
                key = (p.get("name"), p.get("in"))
                if not p.get("required"):
                    continue
                if key not in old_all:
                    out.append(f"new required parameter {p.get('name')} ({p.get('in')}): {where}")
                elif key not in old_req:
                    out.append(f"parameter {p.get('name')} became required: {where}")

    old_s, new_s = old.get("components", {}).get("schemas", {}), new.get("components", {}).get("schemas", {})
    request_names = _request_schema_names(new)
    for name, schema in old_s.items():
        if name not in new_s:
            out.append(f"removed schema: {name}")
            continue
        ns = new_s[name]
        oprops, nprops = schema.get("properties", {}), ns.get("properties", {})
        for prop, pdef in oprops.items():
            if prop not in nprops:
                out.append(f"removed property: {name}.{prop}")
                continue
            if _type_of(pdef) != _type_of(nprops[prop]):
                out.append(f"changed type: {name}.{prop}")
            oenum, nenum = pdef.get("enum"), nprops[prop].get("enum")
            if oenum and nenum is not None:
                for v in oenum:
                    if v not in nenum:
                        out.append(f"removed enum value {v!r}: {name}.{prop}")
        if name in request_names:
            for r in set(ns.get("required", [])) - set(schema.get("required", [])):
                out.append(f"newly required request property: {name}.{r}")
    return sorted(set(out))


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print("usage: python -m homereach.api.openapi_compat OLD.json NEW.json", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as f:
        old = json.load(f)
    with open(argv[2], encoding="utf-8") as f:
        new = json.load(f)
    found = breaking_changes(old, new)
    if found:
        print("Breaking API changes detected (see docs/governance/api-lifecycle.md):")
        for line in found:
            print(f"  - {line}")
        return 1
    print("No breaking API changes.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
