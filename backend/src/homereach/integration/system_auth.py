"""Partner system authentication (Appendix A #20).

No partner credential is configured. A value presented by a caller is not accepted as one: accepting it would invent a
partner. HL7 and X12 parsing stays in `integration.messages`, which returns no fields.
"""

from __future__ import annotations


def configured_credential() -> None:
    return None


def accept_partner(presented: str | None) -> dict:
    """Refuse. `presented` is ignored so a caller cannot supply the missing credential."""
    del presented
    return {"accepted": False, "configured": configured_credential() is not None,
            "reason": "no partner system credential is configured"}
