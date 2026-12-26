"""What the station files can and cannot tell us, and when the water rose.

Nothing is corrected and nothing is filled in. A reading that cannot be water is marked, and
marked readings take no part in the search for rises.

The search reads the stage alone, never the rain. The list of rises will be used to judge the
rain rule, so it must not be able to favour it.
"""
from __future__ import annotations

import tomllib
from bisect import bisect_left
from collections import Counter, defaultdict, deque
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import groupby
from pathlib import Path

from .gate import load_gate
from .model import ATHENS
from .sources.openhi import AHEAD, Series, between

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


@dataclass(frozen=True)
class Station:
    id: int
    name: str
    slug: str  # its name in the files of data.climpact.gr
    place: str
    longitude: float
    fault_stage_m: tuple[float, ...]


@dataclass(frozen=True)
class RainChecks:
    weak_others_mm: float
    weak_share: float
    weak_reading_mm: float
    lone_day_mm: float
    lone_others_mm: float


@dataclass(frozen=True)
class StageChecks:
    high_m: float
    dry_m: float
    dropout_minutes: int
    bounce_m: float
    bounces_per_day: int
    noise_join_days: int
    still_hours: int
    still_m: float


@dataclass(frozen=True)
class RiseRule:
    height_m: float
    window_hours: int
    start_m: float
    stay_minutes: int
    rain_hours: int  # plays no part in the search, only in what we say about the rain gauges


@dataclass(frozen=True)
class Settings:
    summer_time_years: tuple[int, ...]
    built_the_rule: tuple[date, ...]  # days that shaped the rule and cannot judge it
    longest_gap: timedelta
    rain_checks: RainChecks
    stage_checks: StageChecks
    rises: RiseRule
    stations: tuple[Station, ...]


def load_settings(config: Path, basin: str) -> Settings:
    raw = tomllib.loads((config / f"{basin}_history.toml").read_text(encoding="utf-8"))
    return Settings(
        summer_time_years=tuple(raw["summer_time_years"]),
        built_the_rule=load_gate(config / "release_gate.toml").built_the_rule,
        longest_gap=timedelta(minutes=raw["gap_minutes"]),
        rain_checks=RainChecks(**raw["rain_checks"]),
        stage_checks=StageChecks(**raw["stage_checks"]),
        rises=RiseRule(**raw["rises"]),
        stations=tuple(Station(**{**s, "fault_stage_m": tuple(s["fault_stage_m"])}) for s in raw["stations"]),
    )


@dataclass(frozen=True)
class Span:
    kind: str  # rain: gap, sparse, whole, weak, lone. stage: gap, fault, dropout, noise, still
    start: datetime
    end: datetime


@dataclass(frozen=True)
class Rise:
    station: str
    calm_at: datetime  # last reading before the water went up
    risen_at: datetime  # first reading clearly above the level before
    peak_at: datetime
    peak_m: float
    before_m: float


@dataclass(frozen=True)
class Seen:
    """What one station saw of one flood.

    Says whether its rain gauge was writing, never how much. The amounts stay out of sight until
    the list and the limits of failure are locked.
    """

    station: Station
    rise: Rise | None  # None where the water stayed low
    highest: tuple[datetime, float] | None
    wet: bool  # at least one drop, from a few hours before the first rise to the last peak
    rain_missing: timedelta  # time without a rain reading, in the 24 hours before the start
    rain_doubtful: timedelta  # the gauge was weak, in the same 24 hours
    stage_missing: timedelta  # gaps in the stage while the water was rising


@dataclass(frozen=True)
class Flood:
    day: date
    counts: bool  # False for a day that shaped the rule
    main: Seen  # the station with the biggest rise
    seen: tuple[Seen, ...]


@dataclass(frozen=True)
class Readings:
    rain: Series
    stage: Series
    whole: Series  # the rain readings of which only the whole millimetres are known


@dataclass(frozen=True)
class Record:
    """One station: what its files hold, and what we marked in them."""

    station: Station
    rain: Series
    stage: Series
    usable: Series  # the stage without the marked readings
    rain_spans: tuple[Span, ...]
    stage_spans: tuple[Span, ...]


def steps(s: Series) -> dict[int, int]:
    """The most common distance between readings, in minutes, for each year."""
    by_year: dict[int, Counter[timedelta]] = defaultdict(Counter)
    for (a, _), (b, _) in zip(s, s[1:]):
        by_year[(b + AHEAD).year][b - a] += 1
    return {year: c.most_common(1)[0][0] // timedelta(minutes=1) for year, c in by_year.items()}


def gaps(s: Series, longest: timedelta) -> list[Span]:
    return [Span("gap", a, b) for (a, _), (b, _) in zip(s, s[1:]) if b - a > longest]


def unseen(s: Series, start: datetime, end: datetime) -> timedelta:
    """The time from `start` to `end` that no reading speaks for.

    A reading holds the rain of one usual step. After a missing reading, what fell before that step
    is lost. The usual step is the most common one of the month around.
    """
    near = [t for t, _ in between(s, start - 15 * DAY, end + 15 * DAY)]
    usual = Counter(b - a for a, b in zip(near, near[1:])).most_common(1)
    step = usual[0][0] if usual else timedelta()
    missing, seen_to = timedelta(), start
    for t in near:
        if t > start:
            missing += max(timedelta(), min(t - step, end) - seen_to)
            seen_to = min(t, end)
    return missing + (end - seen_to)


def regular_part(s: Series, longest: timedelta) -> Series:
    """The series from its first full day without a gap. Before that there are only scattered tests."""
    first = 0
    for i, ((a, _), (b, _)) in enumerate(zip(s, s[1:]), 1):
        if b - a > longest:
            first = i
        elif b - s[first][0] >= DAY:
            break
    return s[first:]


def _spans(kind: str, times: list[datetime], join: timedelta) -> list[Span]:
    """Marked readings no more than `join` apart become one span."""
    out: list[Span] = []
    for t in times:
        if out and t - out[-1].end <= join:
            out[-1] = Span(kind, out[-1].start, t)
        else:
            out.append(Span(kind, t, t))
    return out


def without_decimals(rain: Series, whole: Collection[datetime]) -> list[Span]:
    """From where to where only whole millimetres are known, straight across the gaps."""
    runs = ([t for t, _ in run] for rough, run in groupby(rain, key=lambda r: r[0] in whole) if rough)
    return [Span("whole", run[0], run[-1]) for run in runs]


def _dropouts(s: Series, c: StageChecks) -> set[int]:
    """Dry readings squeezed between high ones. Water does not leave and return within the hour."""
    found: set[int] = set()
    i = 1
    while i < len(s):
        if s[i][1] <= c.dry_m and s[i - 1][1] >= c.high_m:
            before = i - 1
            while i < len(s) and s[i][1] <= c.dry_m:
                i += 1
            if i < len(s) and s[i][1] >= c.high_m and s[i][0] - s[before][0] <= timedelta(minutes=c.dropout_minutes):
                found.update(range(before + 1, i))
        i += 1
    return found


def _day(kind: str, day: date) -> Span:
    """A whole day in Athens."""
    start, end = (datetime.combine(d, time(), ATHENS).astimezone(timezone.utc) for d in (day, day + DAY))
    return Span(kind, start, end)


def sparse_days(s: Series) -> list[Span]:
    """Days on which the station wrote half as often as in the months before and after, joined into periods.

    No gap is long enough to show, but every second reading is missing, and its rain with it.
    """
    months: dict[int, Counter[timedelta]] = defaultdict(Counter)
    days: dict[date, Counter[timedelta]] = defaultdict(Counter)
    for (a, _), (b, _) in zip(s, s[1:]):
        day = b.astimezone(ATHENS).date()
        days[day][b - a] += 1
        months[12 * day.year + day.month][b - a] += 1
    usual = {m: c.most_common(1)[0][0] for m, c in months.items()}
    out: list[Span] = []
    for day in sorted(days):
        m = 12 * day.year + day.month
        if m - 1 not in usual or m + 1 not in usual:
            continue  # nothing to compare with
        if days[day].most_common(1)[0][0] >= 1.9 * max(usual[m - 1], usual[m + 1]):
            whole = _day("sparse", day)
            if out and out[-1].end == whole.start:
                whole = Span("sparse", out.pop().start, whole.end)
            out.append(whole)
    return out


def _noise(s: Series, c: StageChecks) -> list[Span]:
    """Days on which the stage keeps jumping away from both its neighbours, joined into periods."""
    jumps: Counter[date] = Counter()
    for (ta, a), (tb, b), (tc, d) in zip(s, s[1:], s[2:]):
        up, down = b - a, b - d
        if (min(up, down) >= c.bounce_m or max(up, down) <= -c.bounce_m) and tc - ta <= 1.25 * HOUR:
            jumps[tb.astimezone(ATHENS).date()] += 1
    out: list[Span] = []
    for day in (_day("noise", d) for d in sorted(jumps) if jumps[d] >= c.bounces_per_day):
        if out and day.start - out[-1].end < timedelta(days=c.noise_join_days):
            out[-1] = Span("noise", out[-1].start, day.end)
        else:
            out.append(day)
    return out


def _still(s: Series, c: StageChecks) -> list[Span]:
    """High water that does not move for a day: a pool, or a sensor that is stuck. We cannot tell."""
    out: list[Span] = []
    i = 0
    while i < len(s):
        lo = hi = s[i][1]
        j = i
        while j < len(s) and s[j][1] >= c.high_m and max(hi, s[j][1]) - min(lo, s[j][1]) <= c.still_m + 1e-9:
            lo, hi = min(lo, s[j][1]), max(hi, s[j][1])
            j += 1
        if j > i and s[j - 1][0] - s[i][0] >= c.still_hours * HOUR:
            if out and s[i][0] - out[-1].end <= DAY:
                out[-1] = Span("still", out[-1].start, s[j - 1][0])
            else:
                out.append(Span("still", s[i][0], s[j - 1][0]))
            i = j
        else:
            i += 1
    return out


def check_stage(s: Series, c: StageChecks, fault_values: Collection[float]) -> tuple[list[Span], Series]:
    """Everything suspicious in a stage series, and the readings that are left for the search."""
    kept = [r for r in s if r[1] not in fault_values]
    noise = _noise(kept, c)
    noisy = {i for n in noise for i in range(bisect_left(kept, (n.start,)), bisect_left(kept, (n.end,)))}
    dropped = _dropouts(kept, c) - noisy
    spans = [
        *_spans("fault", [t for t, v in s if v in fault_values], DAY),
        *_spans("dropout", [kept[i][0] for i in sorted(dropped)], HOUR),
        *noise,
        *_still(kept, c),
    ]
    usable = [r for i, r in enumerate(kept) if i not in dropped and i not in noisy]
    return sorted(spans, key=lambda x: x.start), usable


def hourly(s: Series) -> dict[datetime, float]:
    total: dict[datetime, float] = defaultdict(float)
    for t, mm in s:
        total[t.replace(minute=0)] += mm
    return total


def check_rain(name: str, rain: dict[str, Series], c: RainChecks) -> list[Span]:
    """Where a gauge disagrees with both others: weak while they caught rain, or wet all alone.

    A blocked gauge lets the water through drop by drop. It never shows a strong reading, and its
    total stays far below the others. The three gauges stand within 6 km, so this is a warning
    sign and not a proof. A shower can be that small. Give it exact readings only: a whole 0 can
    be 0.4 mm, and a good gauge would look blocked.
    """
    own, *others = (hourly(rain[n]) for n in sorted(rain, key=lambda n: n != name))
    strong = {t.replace(minute=0) for t, mm in rain[name] if mm > c.weak_reading_mm}
    hours = sorted(own)
    out: list[Span] = []
    first = 0
    for i in range(len(hours) + 1):
        if i < len(hours) and hours[i] not in strong:
            continue
        quiet = hours[first:i]
        caught = sum(own[h] for h in quiet)
        beside = [sum(o.get(h, 0.0) for h in quiet) for o in others]
        if quiet and all(mm >= c.weak_others_mm and caught <= c.weak_share * mm for mm in beside):
            out.append(Span("weak", quiet[0], quiet[-1] + HOUR))
        first = i + 1
    days: dict[date, list[datetime]] = defaultdict(list)
    for h in hours:
        days[h.astimezone(ATHENS).date()].append(h)
    for day, inside in days.items():
        reported = all(sum(h in o for h in inside) >= 0.9 * len(inside) for o in others)
        alone = all(sum(o.get(h, 0.0) for h in inside) <= c.lone_others_mm for o in others)
        if reported and alone and sum(own[h] for h in inside) >= c.lone_day_mm:
            out.append(_day("lone", day))
    return sorted(out, key=lambda x: x.start)


def _lowest(s: Series, window: timedelta) -> list[float]:
    """The lowest reading of the last `window`, for every reading."""
    lows: deque[tuple[datetime, float]] = deque()
    out = []
    for t, v in s:
        while lows and lows[0][0] < t - window:
            lows.popleft()
        while lows and lows[-1][1] >= v:
            lows.pop()
        lows.append((t, v))
        out.append(lows[0][1])
    return out


def find_rises(station: str, stage: Series, rule: RiseRule) -> list[Rise]:
    """Every time the stage went up by at least `height_m` within the window and stayed up.

    The peak is the highest reading until a whole window passes without a higher one. The level
    before is the lowest reading of the window that ends at the peak.
    """
    window = timedelta(hours=rule.window_hours)
    lowest = _lowest(stage, window)
    found: list[Rise] = []
    i = 0
    while i < len(stage):
        if stage[i][1] - lowest[i] < rule.height_m - 1e-9:
            i += 1
            continue
        top = end = i
        while end < len(stage) and stage[end][0] - stage[top][0] <= window:
            if stage[end][1] > stage[top][1]:
                top = end
            end += 1
        before = lowest[top]
        half = before + (stage[top][1] - before) / 2
        first = last = risen = top
        while first > 0 and stage[first - 1][1] >= half:
            first -= 1
        while last + 1 < len(stage) and stage[last + 1][1] >= half:
            last += 1
        while risen > 1 and stage[risen - 1][1] > before + rule.start_m + 1e-9:
            risen -= 1
        if stage[last][0] - stage[first][0] >= timedelta(minutes=rule.stay_minutes):
            found.append(Rise(station, stage[risen - 1][0], stage[risen][0], *stage[top], before))
            i = end
        else:
            i = last + 1  # a wrong value must not hide a flood that follows it
    return found


def overlap(kind: str, spans: Iterable[Span], start: datetime, end: datetime) -> timedelta:
    nothing = timedelta()
    return sum((max(nothing, min(s.end, end) - max(s.start, start)) for s in spans if s.kind == kind), nothing)


def check(settings: Settings, readings: dict[str, Readings]) -> list[Record]:
    """Mark everything suspicious in the rain and the stage of every station."""
    longest = settings.longest_gap
    rain = {name: regular_part(x.rain, longest) for name, x in readings.items()}
    rough = {name: {t for t, _ in x.whole} for name, x in readings.items()}
    exact = {name: [r for r in s if r[0] not in rough[name]] for name, s in rain.items()}
    records = []
    for s in settings.stations:
        own, stage = rain[s.name], regular_part(readings[s.name].stage, longest)
        marks, usable = check_stage(stage, settings.stage_checks, s.fault_stage_m)
        spans = (
            gaps(own, longest)
            + sparse_days(own)
            + without_decimals(own, rough[s.name])
            + check_rain(s.name, exact, settings.rain_checks),
            gaps(stage, longest) + marks,
        )
        ordered = [tuple(sorted(x, key=lambda x: (x.start, x.kind))) for x in spans]
        records.append(Record(s, own, stage, usable, *ordered))
    return records


def find_floods(records: list[Record], settings: Settings) -> list[Flood]:
    """Rises of different stations that overlap in time are one flood."""
    rule = settings.rises
    groups: list[list[Rise]] = []
    rises = (x for r in records for x in find_rises(r.station.name, r.usable, rule))
    for x in sorted(rises, key=lambda x: x.calm_at):
        if groups and x.calm_at <= max(y.peak_at for y in groups[-1]):
            groups[-1].append(x)
        else:
            groups.append([x])
    out = []
    for group in groups:
        biggest = max(group, key=lambda x: x.peak_m - x.before_m)
        start, end = min(x.calm_at for x in group), max(x.peak_at for x in group)
        seen = []
        for r in records:
            rise = next((x for x in group if x.station == r.station.name), None)
            water = between(r.usable, start - rule.window_hours * HOUR, end + rule.window_hours * HOUR)
            seen.append(
                Seen(
                    station=r.station,
                    rise=rise,
                    highest=(rise.peak_at, rise.peak_m) if rise else max(water, key=lambda x: x[1], default=None),
                    wet=any(mm > 0 for _, mm in between(r.rain, start - rule.rain_hours * HOUR, end)),
                    rain_missing=unseen(r.rain, biggest.risen_at - DAY, biggest.risen_at),
                    rain_doubtful=overlap("weak", r.rain_spans, biggest.risen_at - DAY, biggest.risen_at),
                    stage_missing=overlap("gap", r.stage_spans, start, end),
                )
            )
        day = biggest.peak_at.astimezone(ATHENS).date()
        main = next(s for s in seen if s.rise is biggest)
        out.append(Flood(day, day not in settings.built_the_rule, main, tuple(seen)))
    return out
