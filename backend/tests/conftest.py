from __future__ import annotations

from datetime import UTC, datetime

import pytest

NOW = datetime(2026, 10, 19, 14, 0, tzinfo=UTC)


@pytest.fixture
def now() -> datetime:
    return NOW


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)
