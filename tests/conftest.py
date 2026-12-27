import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from rema import phone
from rema.model import Basin, Obs, load_basin

ROOT = Path(__file__).resolve().parent.parent
T0 = datetime(2030, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def nothing_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever is set up on this computer, no test reaches our own phone or any site."""
    find = socket.getaddrinfo

    def only_here(host, *rest, **more):  # type: ignore[no-untyped-def]
        if host != "127.0.0.1":
            raise OSError(f"ένα test πήγε να βγει στο δίκτυο: {host}")
        return find(host, *rest, **more)

    monkeypatch.setattr(socket, "getaddrinfo", only_here)
    monkeypatch.setattr(phone, "KEY", Path("no such folder/ntfy.txt"))


@pytest.fixture
def basin() -> Basin:
    return load_basin(ROOT / "config" / "mandra.toml")


def rain(gauge: str, amounts: list[float], minutes: int = 10, start: datetime = T0) -> list[Obs]:
    """Made-up reports, one after the other. The first one ends one interval after `start`."""
    return [Obs(gauge, start + timedelta(minutes=minutes * (i + 1)), minutes, mm) for i, mm in enumerate(amounts)]
