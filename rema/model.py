"""Core types and configuration.

All times inside the program are timezone-aware UTC. Local (Athens) time is used
only when reading files people wrote by hand and when printing.
"""
from __future__ import annotations

import csv
import tomllib
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import IntEnum
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ATHENS = ZoneInfo("Europe/Athens")


class Level(IntEnum):
    """What we can say about a basin. There is deliberately no "safe" level."""

    NO_VIEW = 0  # no fresh data: we cannot say anything
    NO_SIGNAL = 1  # fresh data, below every threshold
    WATCH = 2
    HIGH = 3

    @property
    def label(self) -> str:
        return {
            Level.NO_VIEW: "ΧΩΡΙΣ ΕΙΚΟΝΑ",
            Level.NO_SIGNAL: "κανένα σήμα",
            Level.WATCH: "ΠΡΟΣΟΧΗ",
            Level.HIGH: "ΥΨΗΛΟ",
        }[self]


@dataclass(frozen=True)
class Obs:
    """Rain that fell in the `minutes` before `end`."""

    gauge: str
    end: datetime
    minutes: int
    rain_mm: float
    received_at: datetime | None = None

    def available_at(self, publish_delay: timedelta) -> datetime:
        """When we could have known this. Falls back to an assumed delay."""
        return self.received_at or self.end + publish_delay


@dataclass(frozen=True)
class Live:
    """How the rain of a gauge reaches us while it falls."""

    path: str  # of its series, under https://system.openhi.net/api/
    every: timedelta  # from one reading to the next
    publish_delay: timedelta


@dataclass(frozen=True)
class Gauge:
    id: str
    name: str
    in_basin: bool
    live: Live | None = None  # None: its readings come only from files


@dataclass(frozen=True)
class Thresholds:
    rain_24h_mm: float
    rain_10min_mm: float


@dataclass(frozen=True)
class RainOver:
    """Rain that fell within so many hours."""

    hours: int
    mm: float


@dataclass(frozen=True)
class Rules:
    watch: Thresholds
    high: Thresholds
    intensity_window: timedelta
    missed_reports: int
    silence_alert: timedelta
    publish_delay: timedelta
    fills_stream: tuple[RainOver, ...] = ()  # any one of these is HIGH too. The rule locked in poc.py has none

    def delay_of(self, gauge: Gauge) -> timedelta:
        """From a reading to the moment we see it."""
        return gauge.live.publish_delay if gauge.live else self.publish_delay


@dataclass(frozen=True)
class Basin:
    name: str
    center: tuple[float, float]
    warning_area: str
    gauges: dict[str, Gauge]
    rules: Rules

    def gauge_named(self, text: str) -> Gauge:
        """Find a gauge by id or by the name used in data files."""
        for g in self.gauges.values():
            if text.strip() in (g.id, g.name):
                return g
        raise KeyError(f"Άγνωστος σταθμός: {text!r}. Πρόσθεσέ τον στο αρχείο της λεκάνης.")


def load_basin(path: Path) -> Basin:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    r = raw["rules"]
    fills = r["fills_stream"]

    def minutes(key: str) -> timedelta:
        return timedelta(minutes=r[key])

    def live(g: dict[str, Any]) -> Live | None:
        if "openhi" not in g:
            return None
        return Live(g["openhi"], timedelta(minutes=g["every_minutes"]), timedelta(minutes=g["publish_delay_minutes"]))

    lat, lon = raw["center"]
    return Basin(
        name=raw["name"],
        center=(float(lat), float(lon)),
        warning_area=raw["warning_area"],
        gauges={g["id"]: Gauge(g["id"], g["name"], g["in_basin"], live(g)) for g in raw["gauges"]},
        rules=Rules(
            watch=Thresholds(**r["watch"]),
            high=Thresholds(**r["high"]),
            intensity_window=minutes("intensity_window_minutes"),
            missed_reports=r["missed_reports"],
            silence_alert=minutes("silence_alert_minutes"),
            publish_delay=minutes("publish_delay_minutes"),
            fills_stream=tuple(RainOver(h, least) for h, (least, _) in zip(fills["hours"], fills["wet_mm"], strict=True)),
        ),
    )


def from_athens(text: str) -> datetime:
    """'2026-12-23 17:30' in Athens time -> UTC."""
    return datetime.fromisoformat(text).replace(tzinfo=ATHENS).astimezone(timezone.utc)


def shown(t: datetime) -> str:
    """UTC -> '23/12 17:30' in Athens time."""
    return t.astimezone(ATHENS).strftime("%d/%m %H:%M")


def load_rain_csv(path: Path, basin: Basin) -> list[Obs]:
    """Columns used: station, interval_end_local, interval_minutes, rain_mm."""
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = [
            Obs(
                gauge=basin.gauge_named(row["station"]).id,
                end=from_athens(row["interval_end_local"]),
                minutes=int(row["interval_minutes"]),
                rain_mm=float(row["rain_mm"]),
            )
            for row in csv.DictReader(f)
        ]
    return sorted(rows, key=lambda o: o.end)
