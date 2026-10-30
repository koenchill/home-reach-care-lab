"""Partner field list (INT-1).

The FHIR-shaped mapper still accepts the scheduling fields this service defines. Those are candidates, not an approved
partner list. A field is stored as a partner field only when the agreement is signed and the permitted list names it.
Both are unset, so this returns nothing.
"""

from __future__ import annotations

from typing import Any

from homereach.domain.openwork import partner


def stored_partner_fields(body: dict[str, Any] | Any) -> dict[str, Any]:
    """The partner fields to keep. An unsigned or empty list keeps none, whatever the caller sent."""
    facts = partner()
    allowed = facts["permitted_fields"]
    if not facts["agreement_signed"] or not allowed or not isinstance(body, dict):
        return {}
    names = [name for name in allowed if isinstance(name, str)]
    return {name: body[name] for name in names if name in body}
