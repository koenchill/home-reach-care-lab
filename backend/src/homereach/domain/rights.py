"""Patient-rights requests and information blocking (Appendix A #8).

A request can be opened. It cannot be fulfilled: no privacy officer is named, and this module does not send a copy of a
record. The service does not claim an information-blocking exception.
"""

from __future__ import annotations

from dataclasses import dataclass

from .errors import DomainError, ProblemCode

REQUEST_KINDS = ("access", "amendment", "accounting", "restriction", "confidential_communication")


@dataclass(frozen=True)
class RightsRequest:
    kind: str
    status: str


def open_request(kind: str) -> RightsRequest:
    if kind not in REQUEST_KINDS:
        raise DomainError(ProblemCode.VALIDATION_ERROR, "unknown rights request", {"kind": kind})
    return RightsRequest(kind, "open")


def fulfill(_request: RightsRequest) -> None:
    raise DomainError(
        ProblemCode.ACTOR_NOT_ALLOWED,
        "a rights request stays open. No privacy officer is named, and this service does not send the record.",
    )


def claim_information_blocking_exception() -> None:
    raise DomainError(
        ProblemCode.ACTOR_NOT_ALLOWED, "this service does not claim an information-blocking exception"
    )
