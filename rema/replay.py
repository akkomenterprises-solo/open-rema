"""Play a past event as if it were happening now.

The clock moves forward and the rule sees only the reports that had been published by
then. This is how we find out how early we would have warned, without cheating.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .model import ATHENS, Basin, Level, Obs
from .rules import BasinState, GaugeState, basin_state

STEP = timedelta(minutes=10)


@dataclass(frozen=True)
class Change:
    state: BasinState
    reasons: tuple[str, ...]


def local(t: datetime) -> str:
    return t.astimezone(ATHENS).strftime("%H:%M")


def reason(s: GaugeState) -> str | None:
    if s.level < Level.WATCH:
        return None
    where = s.gauge.name + ("" if s.gauge.in_basin else " (εκτός λεκάνης)")
    if s.silent_in_rain and s.last_end is not None:
        return f"{where}: σιωπή από τις {local(s.last_end)}, ενώ έβρεχε δυνατά ({s.rain_24h_mm:g} mm ως τότε)"
    if s.fills_stream:
        hours = "1 ώρα" if s.fills_stream.hours == 1 else f"{s.fills_stream.hours} ώρες"
        return f"{where}: {s.fills_stream.mm:g} mm σε {hours}, που μπορεί να γεμίσουν το ρέμα αν το έδαφος είναι βρεγμένο"
    at_least = "τουλάχιστον " if s.peak_is_minimum else ""
    return f"{where}: {s.rain_24h_mm:g} mm σε 24 ώρες, δυνατότερο δεκάλεπτο {at_least}{s.peak_10min_mm:g} mm"


def replay(basin: Basin, observations: list[Obs], tail: timedelta = timedelta(hours=12)) -> list[Change]:
    """Every moment the picture changed: a new level, or a gauge that starts or stops signalling."""
    if not observations:
        return []
    delay = basin.rules.publish_delay
    now = min(o.available_at(delay) for o in observations)
    end = max(o.available_at(delay) for o in observations) + tail
    changes: list[Change] = []
    before: tuple[object, ...] | None = None
    while now <= end:
        state = basin_state(basin, observations, now)
        loud = [s for s in state.gauges if s.level >= Level.WATCH]
        picture = (state.level, *((s.gauge.id, s.level, s.silent_in_rain) for s in loud))
        if picture != before:
            changes.append(Change(state, tuple(r for s in state.gauges if (r := reason(s)))))
            before = picture
        now += STEP
    return changes


def first_reach(changes: list[Change], level: Level) -> datetime | None:
    """When the basin first reached `level`."""
    return next((c.state.at for c in changes if c.state.level >= level), None)
