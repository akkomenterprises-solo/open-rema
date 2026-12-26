"""Read station data of the OpenHI network, as system.openhi.net gives them.

One reading per line: "2026-12-23 19:50,0.12,". This module does not download anything. The past was
saved from the station pages, and openhi_live.py asks for the present.

The site declares UTC+2 for the whole year, and `series` believes it. In some summers the
clocks of the Mandra stations ran on Greek summer time instead, one hour ahead.
`on_summer_time` puts those years right. When the clocks went back in October, one hour was
written over the other, so that night is left with a gap of one hour.

The files keep rain in whole millimetres, although the gauges count 0.2 mm at a time. The chart
on the station page is drawn from the true values, and `decimals` reads them back from it.
"""
from __future__ import annotations

import csv
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from ..model import ATHENS, Obs

Series = list[tuple[datetime, float]]  # time in UTC, value

AHEAD = timedelta(hours=2)
CHART_BINS = 200  # the most that the site draws
MINUTE = timedelta(minutes=1)
TEN = 10 * MINUTE


@dataclass(frozen=True)
class Chart:
    """The numbers behind one chart, asked for the readings from `start` to `end`, both included."""

    start: datetime
    end: datetime
    bins: list[dict[str, float | None]]


def moment(stamp: str) -> datetime:
    """A time as the site writes it."""
    return datetime.fromisoformat(stamp).replace(tzinfo=timezone.utc) - AHEAD


def series(lines: Iterable[str]) -> Series:
    """The readings, without the times that have no value. The chart leaves those out too."""
    return [(moment(stamp), float(value)) for stamp, value, *_ in csv.reader(lines) if value]


def between(s: Series, start: datetime, end: datetime) -> Series:
    """The readings from `start` to `end`, both included."""
    return s[bisect_left(s, (start,)) : bisect_left(s, (end + timedelta(seconds=1),))]


def on_summer_time(s: Series, years: Collection[int]) -> Series:
    return [
        ((t + AHEAD).replace(tzinfo=ATHENS).astimezone(timezone.utc) if t.year in years else t, value)
        for t, value in s
    ]


def observations(gauge: str, rain: Series, sum_below: timedelta) -> list[Obs]:
    """The readings as the rule takes them. Each holds the rain since the reading before it.

    Readings closer together than `sum_below` are added up in the ten minutes of the clock in which
    they end. Any other one is spread over all the time since the one before, however long.
    config/mandra_poc.toml says why, and what comes out of it there is locked.
    """
    out: list[Obs] = []
    slots: dict[datetime, float] = defaultdict(float)
    for (before, _), (t, mm) in zip(rain, rain[1:]):
        if t - before < sum_below:
            slots[t + (datetime.min.replace(tzinfo=timezone.utc) - t) % TEN] += mm
        else:
            out.append(Obs(gauge, t, (t - before) // MINUTE, mm))
    return sorted([*out, *(Obs(gauge, end, 10, mm) for end, mm in slots.items())], key=lambda o: o.end)


def chart_bins(times: list[datetime]) -> list[tuple[float, range]]:
    """The middle of every bin of a chart, in seconds since 1970, and the readings inside it.

    The site runs Enhydris, whose code is public (enhydris/api/views.py). It cuts the time from the
    first to the last reading into as many equal bins as there are readings, 200 at most. A reading
    on a boundary counts in both bins. The width is cut to whole nanoseconds, which can leave one
    more bin at the end.
    """
    if len(times) < 2:
        return []
    first = times[0].timestamp()
    at = [round(t.timestamp() - first) * 10**9 for t in times]
    width = at[-1] // min(CHART_BINS, len(times))
    return [
        (first + (left + width / 2) / 1e9, range(bisect_left(at, left), bisect_right(at, left + width)))
        for left in range(0, at[-1], width)
    ]


def decimals(whole: Series, charts: Iterable[Chart]) -> dict[datetime, float]:
    """The readings whose true value we know: alone in a bin, or in a bin where all are the same.

    Every bin must agree with the file after rounding, and with every other chart. If one does not,
    we have not understood the source, and it is better to stop.
    """
    known: dict[datetime, float] = {}
    for chart in charts:
        inside = between(whole, chart.start, chart.end)
        bins = chart_bins([t for t, _ in inside])
        if len(bins) != len(chart.bins):
            raise ValueError(f"chart from {chart.start}: {len(chart.bins)} bins, the file gives {len(bins)}")
        for (middle, readings), drawn in zip(bins, chart.bins):
            low, high, stamp = drawn["min"], drawn["max"], drawn["timestamp"]
            values = [inside[i][1] for i in readings]
            where = f"chart from {chart.start}, bin at {datetime.fromtimestamp(middle, timezone.utc):%Y-%m-%d %H:%M}"
            if stamp is None or abs(middle - stamp) > 1.01:
                raise ValueError(f"{where}: out of place")
            if low is None or high is None or not values:
                if low is not None or values:
                    raise ValueError(f"{where}: readings are missing in the chart or in the file")
                continue
            if (int(low + 0.5), int(high + 0.5)) != (min(values), max(values)):
                raise ValueError(f"{where}: {low:g} to {high:g} mm, the file has {min(values):g} to {max(values):g}")
            if low == high:
                for i in readings:
                    if known.setdefault(inside[i][0], low) != low:
                        raise ValueError(f"{where}: another chart says {known[inside[i][0]]:g} mm, not {low:g}")
    return known
