"""Rain scenarios from Open-Meteo's ensemble API.

Free for non-commercial use, up to 10,000 calls a day, data under CC BY 4.0:
https://open-meteo.com/en/terms

Use this to raise attention a day or two ahead, never to say "all clear". On 22 December
2026 seven weather models gave 1 to 6 mm for the next day at a gauge near Mandra; by
early evening the press was already reporting 77.8 mm there.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from ..model import ATHENS, Basin

NAME = "openmeteo_ensemble"
MODELS = ("icon_eu_eps", "ecmwf_ifs025_ensemble", "ncep_gefs025", "icon_global_eps")


@dataclass(frozen=True)
class Chance:
    day: date
    scenarios: int
    reaching: int

    @property
    def share(self) -> float:
        return self.reaching / self.scenarios if self.scenarios else 0.0


def url(basin: Basin) -> str:
    """Yesterday is included because the answer comes in UTC days, and a day in Athens
    starts at 21:00 or 22:00 UTC of the day before. Without it today is never complete.
    """
    lat, lon = basin.center
    return (
        "https://ensemble-api.open-meteo.com/v1/ensemble"
        f"?latitude={lat}&longitude={lon}&hourly=precipitation"
        f"&models={','.join(MODELS)}&past_days=1&forecast_days=3&timezone=GMT"
    )


def fingerprint(body: bytes) -> bytes:
    """The response carries its own generation time; ignore it when checking for news."""
    data = json.loads(body)
    data.pop("generationtime_ms", None)
    return json.dumps(data, sort_keys=True).encode()


def daily_totals(body: bytes, day: date) -> list[float]:
    """Rain of one Athens calendar day in every scenario that covers the whole day.

    Each hourly value is the rain of the hour before its timestamp, so the day runs from
    01:00 to 24:00 local time.
    """
    hourly = json.loads(body)["hourly"]
    start = datetime(day.year, day.month, day.day, tzinfo=ATHENS).astimezone(timezone.utc)
    nxt = day + timedelta(days=1)
    end = datetime(nxt.year, nxt.month, nxt.day, tzinfo=ATHENS).astimezone(timezone.utc)
    times = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in hourly["time"]]
    inside = [i for i, t in enumerate(times) if start < t <= end]
    if len(inside) < (end - start) / timedelta(hours=1):
        return []
    totals = []
    for name, values in hourly.items():
        if name == "time":
            continue
        rain = [values[i] for i in inside]
        if None not in rain:
            totals.append(sum(rain))
    return totals


def chance(body: bytes, day: date, threshold_mm: float) -> Chance:
    totals = daily_totals(body, day)
    return Chance(day, len(totals), sum(t >= threshold_mm for t in totals))
