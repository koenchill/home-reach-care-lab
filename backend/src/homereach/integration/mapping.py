"""Source event -> internal referral mapping. The wire shape is FHIR-ServiceRequest-like but deliberately minimal
(data minimization): only the fields scheduling needs are accepted. Direct identifiers, free text and unknown fields are not
mapped; the whole event is quarantined instead (only its hash and the offending key names are retained)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homereach.api.guards import FORBIDDEN_KEYS
from homereach.observability.redaction import contains_phi_like

EVENT_TYPES = ("referral.created", "referral.updated", "referral.cancelled")
_COMMON = {"event_type", "resourceType", "id", "version"}
_FULL = _COMMON | {
    "subject", "code", "priority", "region", "language", "interpreter_ok", "duration_minutes", "equipment",
    "requires_authorization", "windows", "patient_state", "sensitivity", "authored_on",
}
_CANCEL = _COMMON | {"reason_code"}
TOKEN = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
SLUG = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
REF = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
MATERIAL = ("service", "language", "interpreter_ok", "duration_minutes", "equipment", "windows", "requires_authorization")


class MappingError(Exception):
    def __init__(self, reason: str, keys: tuple[str, ...] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.keys = keys


@dataclass(frozen=True)
class ParsedEvent:
    event_type: str
    source_ref: str
    source_version: int
    fields: dict[str, Any]  # normalized, minimum-necessary
    identifier_token: str | None = None
    demographic_token: str | None = None


def payload_hash(body: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def _find_forbidden(value: Any, found: list[str]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if FORBIDDEN_KEYS.match(str(k)):
                found.append(str(k))
            _find_forbidden(v, found)
    elif isinstance(value, list):
        for v in value:
            _find_forbidden(v, found)


def _aware(s: Any) -> datetime:
    if not isinstance(s, str):
        raise MappingError("timestamp must be an ISO-8601 string")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        raise MappingError("timestamp is not ISO-8601") from None
    if d.tzinfo is None:
        raise MappingError("timestamp must carry an offset")
    return d


def parse_event(body: Any) -> ParsedEvent:
    if not isinstance(body, dict):
        raise MappingError("event is not an object")
    forbidden: list[str] = []
    _find_forbidden(body, forbidden)
    if forbidden:
        raise MappingError("event contains direct-identifier or free-text fields", tuple(sorted(set(forbidden))))
    et = body.get("event_type")
    if et not in EVENT_TYPES:
        raise MappingError("unknown event type")
    allowed = _CANCEL if et == "referral.cancelled" else _FULL
    extra = sorted(set(body) - allowed)
    if extra:
        raise MappingError("unexpected fields", tuple(extra))
    if body.get("resourceType") != "ServiceRequest":
        raise MappingError("unsupported resource type")
    ref, ver = body.get("id"), body.get("version")
    if not isinstance(ref, str) or not REF.match(ref):
        raise MappingError("invalid source id")
    if not isinstance(ver, int) or isinstance(ver, bool) or ver < 1:
        raise MappingError("invalid source version")
    if et == "referral.cancelled":
        return ParsedEvent(et, ref, ver, {"reason_code": str(body.get("reason_code", "withdrawn"))[:40]})

    subj = body.get("subject")
    if not isinstance(subj, dict) or set(subj) != {"identifier_token", "demographic_token"}:
        raise MappingError("subject must carry exactly identifier_token and demographic_token")
    itok, dtok = subj["identifier_token"], subj["demographic_token"]
    if not (isinstance(itok, str) and TOKEN.match(itok) and isinstance(dtok, str) and TOKEN.match(dtok)):
        raise MappingError("subject tokens are malformed")
    for v in (itok, dtok):
        if contains_phi_like(v):
            raise MappingError("subject token looks like a direct identifier")

    code = body.get("code")
    if not isinstance(code, str) or not SLUG.match(code):
        raise MappingError("invalid service code")
    region = body.get("region")
    if not isinstance(region, str) or not SLUG.match(region):
        raise MappingError("invalid region")
    lang = body.get("language", "en")
    if not isinstance(lang, str) or not re.match(r"^[a-z]{2}$", lang):
        raise MappingError("invalid language")
    prio = body.get("priority", 3)
    if not isinstance(prio, int) or isinstance(prio, bool) or not 1 <= prio <= 5:
        raise MappingError("priority must be an integer 1-5 assigned by the source")
    dur = body.get("duration_minutes", 60)
    if not isinstance(dur, int) or isinstance(dur, bool) or not 15 <= dur <= 240 or dur % 5:
        raise MappingError("invalid duration")
    equip = body.get("equipment", [])
    if not isinstance(equip, list) or len(equip) > 10 or not all(isinstance(e, str) and SLUG.match(e) for e in equip):
        raise MappingError("invalid equipment list")
    windows_in = body.get("windows")
    if not isinstance(windows_in, list) or not 1 <= len(windows_in) <= 20:
        raise MappingError("at least one patient availability window is required")
    windows: list[list[str]] = []
    for w in windows_in:
        if not (isinstance(w, list) and len(w) == 2):
            raise MappingError("window must be [start, end]")
        a, b = _aware(w[0]), _aware(w[1])
        if b <= a:
            raise MappingError("window end must be after start")
        windows.append([a.isoformat(), b.isoformat()])
    state = body.get("patient_state", "NY")
    if not isinstance(state, str) or not re.match(r"^[A-Z]{2}$", state):
        raise MappingError("invalid patient state")
    sens = body.get("sensitivity", "standard")
    if sens not in ("standard", "restricted", "specially_protected"):
        raise MappingError("invalid sensitivity")
    authored = _aware(body["authored_on"]).isoformat() if body.get("authored_on") else None
    fields = {
        "service": code, "region": region, "language": lang, "service_priority": prio,
        "interpreter_ok": bool(body.get("interpreter_ok", False)), "duration_minutes": dur, "equipment": sorted(equip),
        "requires_authorization": bool(body.get("requires_authorization", False)), "windows": windows,
        "patient_state": state, "sensitivity": sens, "authored_on": authored,
    }
    return ParsedEvent(et, ref, ver, fields, itok, dtok)
