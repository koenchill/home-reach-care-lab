"""The staging shape named in the owner decisions (OPS-8).

This is a plan a person can review. It is not applied. There is no subscription id, and `stands_up` stays false until a signed
agreement and a real account exist (H2.1). Applying it is not a function of this module.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Component:
    name: str
    requirement: str


COMPONENTS: tuple[Component, ...] = (
    Component("network", "private"),
    Component("tls", "required"),
    Component("waf", "edge, in front of the api"),
    Component("secrets", "a managed store. not the environment and not this repository"),
    Component("database", "postgresql, private endpoint, eastus"),
    Component("recovery_copy", "westus, the paired region"),
    Component("logs", "azure monitor in eastus, redacted"),
    Component("compute", "containers for the api and the workers, same subscription"),
)


def view() -> dict:
    return {
        "applied": False,
        "reviewed": False,
        "stands_up": False,
        "subscription_id": None,
        "agreement_signed": False,
        "primary_region": "eastus",
        "recovery_region": "westus",
        "components": [{"name": c.name, "requirement": c.requirement} for c in COMPONENTS],
    }
