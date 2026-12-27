"""Messages on their way to our own phone. Each one arrives once, and a try that failed is made again.

What we told and what still waits are kept next to the readings, so they survive a crash, a sleeping
computer and hours without a network.
"""
from __future__ import annotations

import sqlite3
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from . import alerts
from .alerts import Fact, News, Picture
from .model import Basin, shown
from .phone import Channel, Message, Sound
from .rules import DAY
from .store import Store

HOLD = timedelta(minutes=10)  # Windows stops a run that takes longer, so by then nobody is still sending
LATE = timedelta(minutes=10)  # our choice
SILENCE = timedelta(minutes=45)  # our choice: the recorder runs every quarter of an hour, and missed three
AGAIN = timedelta(minutes=10)  # our choice: of two runs that are three minutes apart, one is enough

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (
    key TEXT PRIMARY KEY,
    made_at TEXT NOT NULL,
    title TEXT NOT NULL,
    text TEXT NOT NULL,
    sound INTEGER NOT NULL,
    tries INTEGER NOT NULL DEFAULT 0,
    held_until TEXT,
    sent_at TEXT,
    error TEXT
);
CREATE TABLE IF NOT EXISTS told (
    about TEXT NOT NULL,
    height INTEGER NOT NULL,
    start TEXT NOT NULL,
    until TEXT NOT NULL,
    message TEXT NOT NULL REFERENCES messages (key)
);
CREATE TABLE IF NOT EXISTS silence (
    key TEXT NOT NULL,
    at TEXT NOT NULL,
    words TEXT NOT NULL
);
"""


def step(store: Store, basin: Basin, now: datetime, channel: Channel) -> list[str]:
    """Write down what is new, send all that waits, and put off the message that says we went silent.

    When any of it breaks, that last message is not put off. The channel then sends it by itself, so an
    error that nobody sees here still reaches the phone.
    """
    store.db.executescript(SCHEMA)
    _give_up(store.db, now - DAY)
    try:
        picture = alerts.look(store, basin, now)
        write(store.db, picture)
    finally:  # what was written before still has to go
        lines = send(store.db, now, channel)
    if store.db.execute("SELECT 1 FROM messages WHERE sent_at IS NULL LIMIT 1").fetchone():
        lines.append(f"{shown(now)}  κινητό: μένει μήνυμα που δεν έφυγε, οπότε το κανάλι θα πει ότι σωπάσαμε")
    else:
        _put_off(store.db, picture, channel)
    return lines


def _give_up(db: sqlite3.Connection, before: datetime) -> None:
    """A message that could not go for a whole day is out of date. What still holds of it becomes news again."""
    old = "SELECT key FROM messages WHERE sent_at IS NULL AND made_at <= ?"
    with db:
        db.execute(f"DELETE FROM told WHERE message IN ({old})", (_utc(before),))
        db.execute(f"DELETE FROM messages WHERE key IN ({old})", (_utc(before),))


def _put_off(db: sqlite3.Connection, p: Picture, channel: Channel) -> None:
    """Put off the message that says we went silent, unless another run has just done so with the same words.

    A channel takes only so many messages a day, and each time counts as one. Enough must be left for the signals.
    """
    key, at, words = _waiting(db, p.at)
    if p.at - at < AGAIN and words == alerts.silence(replace(p, at=at)).text:
        return
    message = alerts.silence(p)
    channel.postpone(key, message, p.at + SILENCE)
    with db:
        db.execute("UPDATE silence SET at = ?, words = ? WHERE key = ?", (_utc(p.at), message.text, key))


def _waiting(db: sqlite3.Connection, now: datetime) -> tuple[str, datetime, str]:
    """What waits at the channel: its key, when we last put it off, and its words. Once it has gone out, the key is new.

    A phone that still shows last night's silence would take one with the same key without a sound.
    """
    with db:
        db.execute("BEGIN IMMEDIATE")  # when this computer wakes up both tasks start together, and one message may wait
        if row := db.execute("SELECT key, at, words FROM silence WHERE at > ?", (_utc(now - SILENCE),)).fetchone():
            return str(row[0]), datetime.fromisoformat(row[1]), str(row[2])
        key = uuid.uuid4().hex
        db.execute("DELETE FROM silence")
        db.execute("INSERT INTO silence VALUES (?, ?, '')", (key, _utc(now)))  # no words before the channel has it
    return key, now, ""


def write(db: sqlite3.Connection, p: Picture) -> None:
    """Decide what is new and keep it. One kind of message that breaks does not hold back the others."""
    with db:
        db.executemany(
            "UPDATE told SET until = ? WHERE about = ? AND height = ? AND until >= ?",
            [(_utc(p.at), f.about, f.height, _utc(p.at - f.same)) for f in alerts.holding(p)],
        )
    wrong = None
    for part in alerts.PARTS:
        try:
            with db:
                db.execute("BEGIN IMMEDIATE")  # of two runs at the same time, the second one sees what the first told
                if one := part(p, _told(db, p.at - DAY)):
                    _keep(db, p.at, one)
        except Exception as error:  # noqa: BLE001
            wrong = wrong or error
    if wrong:
        raise wrong


def _told(db: sqlite3.Connection, since: datetime) -> list[Fact]:
    rows = db.execute("SELECT about, height, start, until FROM told WHERE until > ?", (_utc(since),))
    return [Fact(a, h, datetime.fromisoformat(start), datetime.fromisoformat(until)) for a, h, start, until in rows]


def _keep(db: sqlite3.Connection, at: datetime, one: News) -> None:
    key, m = uuid.uuid4().hex, one.message
    db.execute(
        "INSERT INTO messages (key, made_at, title, text, sound) VALUES (?, ?, ?, ?, ?)",
        (key, _utc(at), m.title, m.text, int(m.sound)),
    )
    db.executemany(
        "INSERT INTO told VALUES (?, ?, ?, ?, ?)", [(f.about, f.height, _utc(f.start), _utc(f.until), key) for f in one.facts]
    )


def send(db: sqlite3.Connection, now: datetime, channel: Channel) -> list[str]:
    """Send all that waits, the loudest first. One that fails does not hold back the others."""
    lines = []
    waiting = db.execute(
        "SELECT key, made_at, title, text, sound FROM messages WHERE sent_at IS NULL ORDER BY sound DESC, made_at"
    ).fetchall()
    for key, made_at, title, text, sound in waiting:
        if not _claim(db, key, now):
            continue
        made = datetime.fromisoformat(made_at)
        if now - made > LATE:
            text = f"ΑΡΓΗΣΕ: γράφτηκε {shown(made)}, έφυγε {shown(now)}.\n{text}"
        try:
            channel.send(key, Message(title, text, Sound(sound)))
        except Exception as error:  # noqa: BLE001
            with db:
                db.execute(
                    "UPDATE messages SET held_until = NULL, error = ? WHERE key = ?", (f"{type(error).__name__}: {error}", key)
                )
            lines.append(f"{shown(now)}  κινητό: ΑΠΟΤΥΧΙΑ, {error}. Θα ξαναπροσπαθήσει: {title}")
        else:
            with db:
                db.execute("UPDATE messages SET held_until = NULL, sent_at = ? WHERE key = ?", (_utc(now), key))
            lines.append(f"{shown(now)}  κινητό: έφυγε, {title}")
    return lines


def _claim(db: sqlite3.Connection, key: str, now: datetime) -> bool:
    """One run at a time sends a message. If it dies on the way, the message is free again after `HOLD`."""
    with db:
        taken = db.execute(
            "UPDATE messages SET held_until = ?, tries = tries + 1"
            " WHERE key = ? AND sent_at IS NULL AND (held_until IS NULL OR held_until <= ?)",
            (_utc(now + HOLD), key, _utc(now)),
        )
    return taken.rowcount == 1


def _utc(t: datetime) -> str:
    """All times in one form, so that the database can compare them."""
    return t.astimezone(timezone.utc).isoformat()
