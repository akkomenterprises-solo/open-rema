from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rema.model import Basin, Obs, load_basin

ROOT = Path(__file__).resolve().parent.parent
T0 = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def basin() -> Basin:
    return load_basin(ROOT / "config" / "mandra.toml")


def rain(gauge: str, amounts: list[float], minutes: int = 10, start: datetime = T0) -> list[Obs]:
    """Made-up reports, one after the other. The first one ends one interval after `start`."""
    return [Obs(gauge, start + timedelta(minutes=minutes * (i + 1)), minutes, mm) for i, mm in enumerate(amounts)]
