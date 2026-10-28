"""Wire messages that are not the FHIR-shaped JSON adapter (INT-3).

No partner has supplied a message type, so this module does not parse HL7 v2 or X12. It names the family when the text starts
like one, and it returns no fields. An unknown segment is rejected, not guessed.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RejectedMessage:
    code: str
    family: str
    parsed: None = None


def ingest(raw: str) -> RejectedMessage:
    """Refuse the text. `parsed` is always None."""
    text = raw.lstrip("\ufeff \t\r\n")
    if text.startswith("MSH"):
        family = "hl7v2"
    elif text.startswith("ISA"):
        family = "x12"
    elif not text:
        family = "empty"
    else:
        family = "unknown"
    return RejectedMessage("unsupported_message", family, None)
