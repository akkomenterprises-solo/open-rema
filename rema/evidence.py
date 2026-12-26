"""How we know what the station files mean: their clock, their rain number, their gaps, their delay.

The files explain nothing themselves. These checks answer four questions from the data:
  * is the clock really UTC+2? The sun is highest at a time we can calculate.
  * is a rain reading the depth since the previous one, or a moving total?
  * is the rain of a gap lost, or does the next reading hold it?
  * how old is a reading when it appears on the station page?
"""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from itertools import accumulate
from statistics import median

from .history import steps
from .model import ATHENS
from .sources.openhi import AHEAD, Series, between

MINUTE = timedelta(minutes=1)
QUARTER = 15 * MINUTE
HIDDEN_MM = 0.6  # three tips of a gauge


def solar_noon(day: datetime, longitude: float) -> datetime:
    """When the sun is highest, in UTC. Good to about a minute (equation of time)."""
    b = 2 * math.pi * (day.timetuple().tm_yday - 81) / 364
    equation = 9.87 * math.sin(2 * b) - 7.53 * math.cos(b) - 1.5 * math.sin(b)
    midnight = datetime.combine(day.date(), time(), timezone.utc)
    return midnight + timedelta(minutes=720 - 4 * longitude - equation)


def clock_ahead(solar: Series, longitude: float) -> dict[tuple[int, str], int]:
    """Minutes by which the middle of the sunlit day comes after true noon, by year and season.

    About 0 means the clock is right, about 60 that it runs one hour ahead. "summer" is the part
    of the year in which Greece keeps summer time.
    """
    days: dict[datetime, list[tuple[datetime, float]]] = defaultdict(list)
    for t, watts in solar:
        days[datetime.combine(t.date(), time(12), timezone.utc)].append((t, watts))
    found: dict[tuple[int, str], list[float]] = defaultdict(list)
    for day, rows in days.items():
        top = max(watts for _, watts in rows)
        if len(rows) < 40 or top < 150:  # half a day of data, or too dark to tell
            continue
        lit = [t for t, watts in rows if watts >= 0.1 * top]
        middle = lit[0] + (lit[-1] - lit[0]) / 2
        season = "summer" if day.astimezone(ATHENS).dst() else "winter"
        found[(day.year, season)].append((middle - solar_noon(day, longitude)) / timedelta(minutes=1))
    return {k: round(median(v)) for k, v in sorted(found.items()) if len(v) >= 10}


@dataclass(frozen=True)
class RainMeaning:
    """A moving total longer than the step can never show a lone reading of 2 mm between dry ones.

    The stations send an extra reading 5 minutes after a wet quarter. In steady rain, `extra`
    and `after` should be 1/3 and 2/3 of `quarter` if a reading is the depth since the previous
    one, 1/3 and 3/3 if the regular reading repeats the extra one, and 3/3 and 3/3 if every
    reading is the last 15 minutes.
    """

    lone: int
    extras: int
    quarter_mm: float
    extra_mm: float
    after_mm: float
    extra_above_after: int


def rain_meaning(rain: Series) -> RainMeaning:
    lone = 0
    trio = []
    for a, b, c in zip(rain, rain[1:], rain[2:]):
        lone += a[1] == 0 == c[1] and b[1] >= 2 and b[0] - a[0] == c[0] - b[0]
        if a[0].minute % 15 == 0 and c[0] - a[0] == QUARTER and b[0] - a[0] == QUARTER / 3 and a[1] >= 5:
            trio.append((a[1], b[1], c[1]))
    quarter, extra, after = (sum(x[k] for x in trio) for k in range(3))
    return RainMeaning(lone, len(trio), quarter, extra, after, sum(e > n for _, e, n in trio))


class _Neighbour:
    """What another gauge caught between any two moments.

    The gauges report every 5, 15 or 30 minutes, so its running total is read between two readings
    with a straight line.
    """

    def __init__(self, rain: Series) -> None:
        self.times = [t for t, _ in rain]
        self.total = list(accumulate(mm for _, mm in rain))
        self.usual = steps(rain)

    def _until(self, moment: datetime) -> float:
        i = bisect_left(self.times, moment)
        if self.times[i] == moment:
            return self.total[i]
        part = (moment - self.times[i - 1]) / (self.times[i] - self.times[i - 1])
        return self.total[i - 1] + part * (self.total[i] - self.total[i - 1])

    def caught(self, start: datetime, end: datetime) -> float | None:
        """None where a reading is missing."""
        i, j = bisect_right(self.times, start) - 1, bisect_left(self.times, end)
        if i < 0 or j == len(self.times):
            return None
        around = self.times[i : j + 1]
        if any(b - a > 1.1 * self.usual[(b + AHEAD).year] * MINUTE for a, b in zip(around, around[1:])):
            return None
        return self._until(end) - self._until(start)


def lost_in_short_gaps(rain: Series, others: list[Series], longest: timedelta) -> tuple[int, int]:
    """How many gaps of up to `longest` had rain in them, and in how many of those it was lost.

    The other gauges tell whether it rained before the last usual step of the gap. The rain is lost
    when the next reading is closer to what they caught in that last step alone than to all they
    caught since the previous reading.
    """
    usual = steps(rain)
    neighbours = [_Neighbour(o) for o in others if o]
    wet = lost = 0
    for (before, _), (t, mm) in zip(rain, rain[1:]):
        step = usual[(t + AHEAD).year] * MINUTE
        if not 1.9 * step <= t - before <= longest:
            continue
        both = [(n.caught(before, t), n.caught(t - step, t)) for n in neighbours]
        seen = [(since, last) for since, last in both if since is not None and last is not None]
        if not seen:
            continue
        since, last = (sum(x) / len(seen) for x in zip(*seen))
        if since - last >= HIDDEN_MM:
            wet += 1
            lost += abs(mm - last) < abs(mm - since)
    return wet, lost


def first_after_gaps(
    rain: Series, gaps: Iterable[tuple[datetime, datetime]], others: list[Series], others_mm: float
) -> list[float]:
    """The first reading after every gap in which each of the other gauges caught `others_mm`.

    Large numbers would mean that the rain of a gap is added to the next reading. Small ones mean
    that it is lost, and that every total which includes the gap is too low.
    """
    return [
        between(rain, end, end)[0][1]
        for start, end in gaps
        if all(sum(mm for t, mm in between(o, start, end) if t > start) >= others_mm for o in others)
    ]


def publish_delays(looks: Iterable[tuple[datetime, datetime]]) -> list[tuple[timedelta, timedelta]]:
    """How old each new reading was when it appeared, as a range.

    `looks` says when we looked at the station page and which reading was then the newest. The
    reading appeared some time after our last look without it and before our first look with it.
    """
    out = []
    before: tuple[datetime, datetime] | None = None
    for looked, newest in looks:
        if before and before[1] < newest:
            out.append((before[0] - newest, looked - newest))
        before = (looked, newest)
    return out
