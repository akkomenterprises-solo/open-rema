"""The rain rule. The same code runs live and on past events.

A gauge reaches a level when, looking only at data we already had at that moment:
  * its rain over the last 24 hours is at or above the level's 24 h threshold, and
  * its strongest 10 minutes inside the intensity window are at or above the 10 min one.

A gauge that goes quiet while it was raining hard counts as a warning sign, not as
good news. In the storm of 23 December 2026 the mountain gauge near Mandra stopped
reporting in the middle of the downpour.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .model import Basin, Gauge, Level, Obs, Rules

DAY = timedelta(hours=24)


@dataclass(frozen=True)
class GaugeState:
    gauge: Gauge
    level: Level
    rain_24h_mm: float
    peak_10min_mm: float
    peak_is_minimum: bool  # reports longer than 10 minutes hide the real peak
    coverage: float  # share of the last 24 h we actually have data for
    last_end: datetime | None
    silent: bool
    silent_in_rain: bool


@dataclass(frozen=True)
class BasinState:
    at: datetime
    level: Level
    gauges: tuple[GaugeState, ...]

    @property
    def blind(self) -> tuple[Gauge, ...]:
        """Gauges we have no fresh data from."""
        return tuple(s.gauge for s in self.gauges if s.silent)


def ten_minute_rain(obs: Obs) -> float:
    """Rain in the strongest 10 minutes of a report, as a guaranteed minimum.

    A gauge that reports every 30 minutes hides its peak. The strongest 10 minutes
    cannot be weaker than the average, so the average is a safe lower bound.
    """
    if obs.minutes < 10:
        raise ValueError("Μετρήσεις κάτω από 10 λεπτά πρέπει πρώτα να αθροιστούν σε δεκάλεπτα.")
    return obs.rain_mm * 10 / obs.minutes


def gauge_state(gauge: Gauge, known: list[Obs], rules: Rules, now: datetime) -> GaugeState:
    """`known` holds this gauge's reports that were already available at `now`."""
    day = [o for o in known if now - DAY < o.end <= now]
    recent = [o for o in day if o.end > now - rules.intensity_window]
    rain = round(sum(o.rain_mm for o in day), 1)
    peak = round(max((ten_minute_rain(o) for o in recent), default=0.0), 1)

    last = max(known, key=lambda o: o.end, default=None)
    silent = True
    silent_in_rain = False
    if last is not None:
        quiet_since = last.end + rules.missed_reports * timedelta(minutes=last.minutes)
        silent = now >= quiet_since + rules.publish_delay
        silent_in_rain = (
            silent
            and ten_minute_rain(last) >= rules.watch.rain_10min_mm
            and now < last.end + rules.silence_alert
        )

    level = Level.NO_SIGNAL
    if rain >= rules.high.rain_24h_mm and peak >= rules.high.rain_10min_mm:
        level = Level.HIGH
    elif rain >= rules.watch.rain_24h_mm and peak >= rules.watch.rain_10min_mm:
        level = Level.WATCH
    elif silent_in_rain:
        level = Level.WATCH
    elif silent:
        level = Level.NO_VIEW

    return GaugeState(
        gauge=gauge,
        level=level,
        rain_24h_mm=rain,
        peak_10min_mm=peak,
        peak_is_minimum=any(o.minutes > 10 for o in recent),
        coverage=round(sum(o.minutes for o in day) / 1440, 2),
        last_end=last.end if last else None,
        silent=silent,
        silent_in_rain=silent_in_rain,
    )


def basin_state(basin: Basin, observations: Iterable[Obs], now: datetime) -> BasinState:
    """State of the whole basin at `now`, using only what was available by then."""
    delay = basin.rules.publish_delay
    known: dict[str, list[Obs]] = {gid: [] for gid in basin.gauges}
    for o in observations:
        if o.available_at(delay) <= now:
            known[o.gauge].append(o)
    states = tuple(
        gauge_state(gauge, known[gid], basin.rules, now) for gid, gauge in basin.gauges.items()
    )
    return BasinState(at=now, level=max((s.level for s in states), default=Level.NO_VIEW), gauges=states)
