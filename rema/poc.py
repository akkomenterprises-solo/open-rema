"""Would the rule have lit in time before the big rises at Mandra, and how often without one?

config/mandra_poc.toml holds every definition. It was locked before the rule ran on these stations,
and this module only carries it out. Where the two disagree, this module is wrong.
"""
from __future__ import annotations

import tomllib
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from .history import DAY, Span, gaps
from .model import ATHENS, Basin, Gauge, Level, Obs, Rules, Thresholds
from .rules import BasinState, GaugeState, basin_state, ten_minute_rain
from .sources.openhi import Series, between

Look = tuple[datetime, BasinState | None]

MINUTE = timedelta(minutes=1)
TEN = 10 * MINUTE
BROKEN = ("fault", "noise", "dropout")  # stage readings that cannot be water. Still water can


@dataclass(frozen=True)
class Lock:
    basin: Basin  # the stations of the lock, with the limits and the delay written there
    first_look: datetime
    last_look: datetime
    look_every: timedelta
    sum_below: timedelta
    judge: str  # the station whose stage judges the rule
    big_m: float
    big_starts: tuple[datetime, ...]
    after: timedelta  # for how long after a HIGH went out the water may still prove it right
    join: timedelta
    high_due: datetime
    false_share: float
    data: dict[str, str]  # file, sha256


def load_lock(path: Path, basin: Basin) -> Lock:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    rule, limits, reading, false_high = raw["rule"], raw["rule"]["limits"], raw["reading"], raw["false_high"]

    def utc(t: datetime) -> datetime:
        return t.replace(tzinfo=ATHENS).astimezone(timezone.utc)

    def midnight(day: date) -> datetime:
        return utc(datetime.combine(day, time()))

    look_every = reading["look_every_minutes"] * MINUTE
    return Lock(
        basin=replace(
            basin,
            gauges={name: Gauge(name, name, True) for name in rule["stations"]},
            rules=Rules(
                watch=Thresholds(**limits["watch"]),
                high=Thresholds(**limits["high"]),
                intensity_window=limits["intensity_window_minutes"] * MINUTE,
                missed_reports=limits["missed_reports"],
                silence_alert=limits["silence_alert_minutes"] * MINUTE,
                publish_delay=rule["known_after_minutes"] * MINUTE,
            ),
        ),
        first_look=midnight(raw["first_day"]),
        last_look=midnight(raw["last_day"] + DAY) - look_every,
        look_every=look_every,
        sum_below=reading["sum_below_minutes"] * MINUTE,
        judge=raw["big_rise"]["station"],
        big_m=raw["big_rise"]["above_m"],
        big_starts=tuple(utc(t) for t in raw["big_rise"]["starts"]),
        after=timedelta(hours=false_high["hours_after"]),
        join=timedelta(hours=false_high["join_hours"]),
        high_due=utc(raw["fails_if"]["high_not_lit_at"]),
        false_share=raw["fails_if"]["false_share_above"],
        data=raw["data"],
    )


def observations(gauge: str, rain: Series, sum_below: timedelta) -> list[Obs]:
    """The readings as the rule takes them. Each holds the rain since the reading before it.

    Readings closer together than `sum_below` are added up in the ten minutes of the clock in which
    they end. Any other one is spread over all the time since the one before, however long.
    """
    out: list[Obs] = []
    slots: dict[datetime, float] = defaultdict(float)
    for (before, _), (t, mm) in zip(rain, rain[1:]):
        if t - before < sum_below:
            slots[t + (datetime.min.replace(tzinfo=timezone.utc) - t) % TEN] += mm
        else:
            out.append(Obs(gauge, t, (t - before) // MINUTE, mm))
    return sorted([*out, *(Obs(gauge, end, 10, mm) for end, mm in slots.items())], key=lambda o: o.end)


class Past:
    """The rain of the past, handed to the rule only as it became known."""

    def __init__(self, lock: Lock, rain: dict[str, Series]) -> None:
        self.lock = lock
        rules = lock.basin.rules
        self.readings = {n: observations(n, rain[n], lock.sum_below) for n in lock.basin.gauges}
        self.ends = {n: [o.end for o in obs] for n, obs in self.readings.items()}
        self.reach = max(DAY, rules.silence_alert)
        self.strong = sorted(
            o.end
            for obs in self.readings.values()
            for o in obs
            if round(ten_minute_rain(o), 1) >= rules.watch.rain_10min_mm
        )

    def state(self, now: datetime) -> BasinState:
        """The rule gets the readings of the last 24 hours and always the newest one. It uses no other."""
        known: list[Obs] = []
        for name, obs in self.readings.items():
            upto = bisect_right(self.ends[name], now - self.lock.basin.rules.publish_delay)
            since = bisect_right(self.ends[name], now - DAY)
            known += obs[max(0, min(since, upto - 1)) : upto]
        return basin_state(self.lock.basin, known, now)

    def can_light(self, now: datetime) -> bool:
        """Both ways to light need a strong reading: enough rain, and silence after strong rain."""
        return bisect_right(self.strong, now) > bisect_right(self.strong, now - self.reach)

    def looks(self) -> Iterator[Look]:
        """The rule at every look of the period. A run of looks that cannot light is given once, as None."""
        now, dark = self.lock.first_look, False
        while now <= self.lock.last_look:
            if self.can_light(now):
                yield now, self.state(now)
                dark = False
            elif not dark:
                yield now, None
                dark = True
            now += self.lock.look_every


@dataclass(frozen=True)
class Lit:
    """One time that a level was on, from the first look with it to the first look without it."""

    start: datetime
    end: datetime | None  # None: still on when the period ended
    by: tuple[GaugeState, ...]  # the stations that had it at the first look
    silence_only: bool  # never from enough rain, only because a station went quiet in strong rain


def from_silence(s: GaugeState, rules: Rules) -> bool:
    """The rule asks for enough rain first, and only then for silence."""
    enough = s.rain_24h_mm >= rules.watch.rain_24h_mm and s.peak_10min_mm >= rules.watch.rain_10min_mm
    return s.level == Level.WATCH and not enough


def lit(looks: Iterable[Look], level: Level, rules: Rules) -> list[Lit]:
    """Every time the basin was at `level` or above."""
    out: list[Lit] = []
    on: Lit | None = None
    for now, state in looks:
        by = tuple(s for s in state.gauges if s.level >= level) if state else ()
        if by:
            silence = all(from_silence(s, rules) for s in by)
            on = replace(on, silence_only=on.silence_only and silence) if on else Lit(now, None, by, silence)
        elif on:
            out.append(replace(on, end=now))
            on = None
    return [*out, on] if on else out


def joined(times: list[Lit], apart: timedelta) -> list[Lit]:
    """Two with less than `apart` between them count as one, from the first lighting to the last going out."""
    out: list[Lit] = []
    for x in times:
        last = out[-1] if out else None
        if last and last.end and x.start - last.end < apart:
            out[-1] = replace(last, end=x.end, silence_only=last.silence_only and x.silence_only)
        else:
            out.append(x)
    return out


def is_on(times: list[Lit], at: datetime) -> bool:
    return any(x.start <= at and (x.end is None or at < x.end) for x in times)


@dataclass(frozen=True)
class Stage:
    """The water that judges the rule."""

    good: Series
    broken: tuple[Span, ...]  # gaps, and readings that cannot be water


def no_water(every: Series, marks: Iterable[Span], longest_gap: timedelta, lock: Lock) -> tuple[Span, ...]:
    """Where the stage is missing or broken. `every` holds all its readings, also the marked ones."""
    first, last = lock.first_look, lock.last_look + lock.after
    late = [(first, 0.0)] if not every or every[0][0] > first else []
    early = [(last, 0.0)] if not every or every[-1][0] < last else []
    return (*gaps([*late, *every, *early], longest_gap), *(m for m in marks if m.kind in BROKEN))


def inside(s: Span, start: datetime, end: datetime) -> bool:
    """A gap lies between its two readings. A mark holds its first and last reading, and noise whole days."""
    if s.kind == "gap":
        return s.start < end and s.end > start
    return s.start <= end and (s.end > start if s.kind == "noise" else s.end >= start)


@dataclass(frozen=True)
class Judged:
    """One HIGH against the water, until some hours after it went out."""

    high: Lit
    highest: tuple[datetime, float] | None  # of the good stage readings
    false: bool | None  # None: it cannot be judged
    broken: tuple[Span, ...]  # why


def judge(high: Lit, stage: Stage, lock: Lock) -> Judged:
    until = (high.end or lock.last_look) + lock.after
    highest = max(between(stage.good, high.start, until), key=lambda r: r[1], default=None)
    broken = tuple(s for s in stage.broken if inside(s, high.start, until))
    false: bool | None = True
    if high.end is None:
        false = None
    elif highest and highest[1] > lock.big_m:
        false = False
    elif broken or not highest:
        false = None
    return Judged(high, highest, false, broken)


@dataclass(frozen=True)
class Rise:
    """One line of the locked list, at the station that judges."""

    number: int
    start: datetime
    peak: datetime
    before_m: float
    peak_m: float
    above: datetime | None  # the first good reading above the big mark. None where the water stayed below it
    missing: dict[str, float]  # station, hours without a rain reading in the 24 hours before the start
    doubtful: dict[str, float]  # station, hours with suspiciously little rain in the same 24 hours


@dataclass(frozen=True)
class Signal:
    """What one level did before one rise."""

    on: Lit | None  # the one still on at the start, or else the first one until the peak
    earlier: tuple[Lit, ...]  # on and out again in the 24 hours before the start


def signal(times: list[Lit], rise: Rise) -> Signal:
    on = next((x for x in times if x.start <= rise.peak and (x.end is None or x.end > rise.start)), None)
    return Signal(on, tuple(x for x in times if x.end and rise.start - DAY < x.end <= rise.start))


@dataclass(frozen=True)
class Result:
    watch: list[Lit]  # one by one, not joined
    high: list[Lit]
    judged: list[Judged]  # the HIGHs, joined
    watches: list[Lit]  # joined


def run(lock: Lock, past: Past, stage: Stage) -> Result:
    """The rule over the whole period."""
    looks = list(past.looks())
    watch, high = (lit(looks, level, lock.basin.rules) for level in (Level.WATCH, Level.HIGH))
    return Result(watch, high, [judge(x, stage, lock) for x in joined(high, lock.join)], joined(watch, lock.join))


def fails(lock: Lock, result: Result) -> tuple[bool, bool, bool]:
    """Which of the three limits of failure hold. One is enough."""
    counted = [j.false for j in result.judged if j.false is not None]
    return (
        not is_on(result.high, lock.high_due),
        not all(is_on(result.watch, start) for start in lock.big_starts),
        sum(counted) > lock.false_share * len(counted),
    )
