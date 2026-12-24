"""Append-only store in one SQLite file.

We keep the raw response, not only what we read out of it today, so that a better parser
can go back over old data. Every attempt is logged too: a gap we can explain is fine,
a gap we never noticed is not.
"""
from __future__ import annotations

import gzip
import hashlib
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    url TEXT NOT NULL,
    received_at TEXT NOT NULL,
    published_at TEXT,
    sha256 TEXT NOT NULL,
    body BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS raw_source ON raw (source, received_at);
CREATE TABLE IF NOT EXISTS attempts (
    source TEXT NOT NULL,
    at TEXT NOT NULL,
    ok INTEGER NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS attempts_source ON attempts (source, at);
"""


class Store:
    def __init__(self, path: Path | str) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    def save(
        self,
        source: str,
        url: str,
        body: bytes,
        received_at: datetime,
        published_at: datetime | None = None,
        fingerprint: bytes | None = None,
    ) -> bool:
        """Keep the body if it differs from the last one. Returns True when it was new.

        `fingerprint` is the part that decides "same or new", for sources whose response
        changes a little on every call without carrying new information.
        """
        sha = hashlib.sha256(fingerprint if fingerprint is not None else body).hexdigest()
        last = self.db.execute(
            "SELECT sha256 FROM raw WHERE source = ? ORDER BY id DESC LIMIT 1", (source,)
        ).fetchone()
        new = last is None or last[0] != sha
        with self.db:
            if new:
                self.db.execute(
                    "INSERT INTO raw (source, url, received_at, published_at, sha256, body)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        source,
                        url,
                        received_at.isoformat(),
                        published_at.isoformat() if published_at else None,
                        sha,
                        gzip.compress(body, mtime=0),
                    ),
                )
            self._attempt(source, received_at, True, "νέο" if new else "ίδιο")
        return new

    def failed(self, source: str, at: datetime, error: Exception) -> None:
        with self.db:
            self._attempt(source, at, False, f"{type(error).__name__}: {error}")

    def _attempt(self, source: str, at: datetime, ok: bool, detail: str) -> None:
        self.db.execute("INSERT INTO attempts VALUES (?, ?, ?, ?)", (source, at.isoformat(), int(ok), detail))

    def latest(self, source: str) -> tuple[datetime, bytes] | None:
        row = self.db.execute(
            "SELECT received_at, body FROM raw WHERE source = ? ORDER BY id DESC LIMIT 1", (source,)
        ).fetchone()
        return (datetime.fromisoformat(row[0]), gzip.decompress(row[1])) if row else None

    def sources(self) -> list[str]:
        return [r[0] for r in self.db.execute("SELECT DISTINCT source FROM attempts ORDER BY source")]

    def last_attempt(self, source: str) -> tuple[datetime, bool, str] | None:
        row = self.db.execute(
            "SELECT at, ok, detail FROM attempts WHERE source = ? ORDER BY at DESC LIMIT 1", (source,)
        ).fetchone()
        return (datetime.fromisoformat(row[0]), bool(row[1]), row[2]) if row else None

    def gaps(self, source: str, longer_than: timedelta, now: datetime) -> list[tuple[datetime, datetime]]:
        """Stretches without a single successful fetch."""
        times = [
            datetime.fromisoformat(r[0])
            for r in self.db.execute("SELECT at FROM attempts WHERE source = ? AND ok = 1 ORDER BY at", (source,))
        ]
        points = [*times, now] if times else []
        return [(a, b) for a, b in zip(points, points[1:]) if b - a > longer_than]
