"""What would go to our own phone, on the screen. Nothing is sent and nothing is written.

It takes the same step as the recorder, on a copy of the database in memory.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from . import live, outbox
from .model import Basin, shown
from .phone import Message
from .rules import DAY
from .sources.openhi import AHEAD
from .store import Store


class Screen:
    """In place of the phone."""

    def __init__(self) -> None:
        self.now: list[str] = []
        self.later: list[str] = []

    def send(self, key: str, message: Message) -> None:
        self.now += [f"Θα έφευγε τώρα στο κινητό, {message.sound.label}:", *self._lines(message)]

    def postpone(self, key: str, message: Message, until: datetime) -> None:
        self.later = [f"Αν σωπάσει ο υπολογιστής, θα φύγει μόνο του στις {shown(until)}, {message.sound.label}:", *self._lines(message)]

    @staticmethod
    def _lines(message: Message) -> list[str]:
        return ["", *(f"  {line}".rstrip() for line in [message.title, *message.text.splitlines()]), ""]


def show(store: Store, basin: Basin, now: datetime) -> list[str]:
    copy, screen = Store(":memory:"), Screen()
    store.db.backup(copy.db)
    copy.db.execute("DROP TABLE IF EXISTS silence")  # if the recorder has just put it off, we would not see it
    outbox.step(copy, basin, now, screen)
    nothing = ["Δεν υπάρχει κάτι νέο για το κινητό. Αυτό δεν σημαίνει ότι δεν υπάρχει κίνδυνος.", ""]
    return [*(screen.now or nothing), *screen.later]


def made_up_high(basin: Basin, now: datetime) -> Store:
    """As if the stations had just answered: 48 mm in three hours at the first one, and a dry day at the others."""
    store, last = Store(":memory:"), now - timedelta(minutes=now.minute % 15 + 15, seconds=now.second)
    for n, gauge in enumerate(live.stations(basin).gauges.values()):
        assert gauge.live is not None
        times = [last - i * gauge.live.every for i in range(DAY // gauge.live.every)]
        rows = [f"{t + AHEAD:%Y-%m-%d %H:%M},{4 if n == 0 and i < 12 else 0}," for i, t in enumerate(times)]
        store.save(live.source(gauge), "φτιαχτό", json.dumps({"data": "\n".join(reversed(rows))}).encode(), now)
    return store
