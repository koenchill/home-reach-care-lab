"""Shared-device and accessibility facts (Appendix A #23).

The product does not keep a session across a reload or a handoff. MDM enrollment is an organizational decision and is
not recorded here. The English screens are checked with axe in CI.
"""

from __future__ import annotations


def policy() -> dict:
    return {
        "shared_device_supported": False,
        "session_survives_reload": False,
        "mdm_enrolled": False,
        "wcag_checks": "axe on the English screens in CI",
    }
