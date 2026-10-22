"""Release documents stay in step with the code (OPS-11): every migration has a rollback row, the changelog follows its format and
names the migrations, and what the changelog says about rolling back agrees with the table."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RELEASES = (ROOT / "docs" / "governance" / "releases.md").read_text(encoding="utf-8")
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
REVISIONS = sorted(re.match(r"(\d{4})_", p.name).group(1) for p in (ROOT / "backend" / "migrations" / "versions").glob("*.py"))


def table_rows() -> dict[str, str]:
    return {m.group(1): m.group(0) for m in re.finditer(r"^\| (\d{4}) \|.*$", RELEASES, re.M)}


def test_every_migration_has_a_rollback_row_and_no_row_is_for_a_migration_that_does_not_exist():
    rows = table_rows()
    assert sorted(rows) == REVISIONS, "update the table in docs/governance/releases.md"
    for rev, row in rows.items():
        assert len([c for c in row.split("|") if c.strip()]) == 4, f"{rev}: a row needs four columns"


def test_every_migration_is_in_the_changelog():
    for rev in REVISIONS:
        assert re.search(rf"[Mm]igration {rev}\b", CHANGELOG), f"migration {rev} is not mentioned in CHANGELOG.md"


def test_changelog_has_the_conventional_sections_and_says_nothing_is_approved():
    assert CHANGELOG.lstrip().startswith("# Changelog")
    assert "## [Unreleased]" in CHANGELOG and "### Added" in CHANGELOG
    assert "No version of this system is approved for real patients" in CHANGELOG


def test_the_changelog_rollback_warnings_name_migrations_that_the_table_marks_dangerous():
    rows = table_rows()
    for rev in ("0007", "0009"):
        assert rev in CHANGELOG, rev
    assert "suspended person can sign in again" in rows["0007"]
    assert "no longer recorded" in rows["0009"]


def test_the_release_procedure_points_at_documents_that_exist():
    for rel in re.findall(r"`((?:runbooks|governance)/[\w-]+\.md|configuration\.md|human-gates\.md|repo-settings\.md)`", RELEASES):
        candidates = [ROOT / "docs" / rel, ROOT / "docs" / "governance" / rel]
        assert any(c.is_file() for c in candidates), f"releases.md refers to {rel}, which does not exist"
