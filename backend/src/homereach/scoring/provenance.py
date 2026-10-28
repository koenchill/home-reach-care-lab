"""What this repository records about artifact provenance (Appendix A #43).

CI publishes a CycloneDX SBOM per component and runs pip-audit on the lockfiles. Keys come from mounted files. No
managed key service is connected, and the committed model is signed with the development key, which production refuses.
"""

from __future__ import annotations


def record() -> dict:
    return {
        "sbom": "cyclonedx per component in CI",
        "vulnerability_scan": "pip-audit on the lockfile in CI",
        "key_source": "mounted files",
        "kms_connected": False,
        "committed_model": "dev-signed; production refuses it",
    }
