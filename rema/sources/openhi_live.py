"""Live rain of OpenHI stations, from the public API of system.openhi.net.

The API gives rain in whole millimetres. The true values are only in the chart of the same readings,
so one look asks for both: the readings since the last one whose decimals we have, and their chart.
The two answers are kept together, as they came.

A look that fails loses nothing, because the next one asks from the same reading on. A reading that
the station did not send stays lost: the site only ever adds newer ones.

Open data, CC BY-SA 4.0. The site does not say how often one may ask. We ask every 15 minutes, as
often as new readings appear, with at most two requests for each station and never a second try.
"""
from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from ..model import ATHENS
from ..store import Store
from .openhi import AHEAD, Chart, Series, between, chart_bins, decimals, moment, series

API = "https://system.openhi.net/api/"


@dataclass(frozen=True)
class Reading:
    """Rain since the reading before it."""

    mm: float
    exact: bool  # False: we only have it in whole millimetres, where a 0 may be 0.4
    seen: datetime  # when we first had it


@dataclass(frozen=True)
class Answer:
    """What one look brought."""

    whole: Series  # in whole millimetres
    exact: dict[datetime, float]  # the true values, where the chart gave them
    no_decimals: str  # what went wrong with the chart, if anything did


def address(path: str, what: str, start: datetime, end: datetime | None = None) -> str:
    """`path` leads to one series of the site: stations/8424/timeseriesgroups/907/timeseries/10305"""
    asked = f"start_date={start + AHEAD:%Y-%m-%dT%H:%M}" + (f"&end_date={end + AHEAD:%Y-%m-%dT%H:%M}" if end else "")
    return f"{API}{path}/{what}/?{asked}"


def true_values(whole: Series, chart: Chart) -> dict[datetime, float]:
    """The decimals of every reading that has a bin alone or shares it with one other.

    Of two in a bin, one is its smallest value and the other its largest. When both round to the same
    millimetre and nothing else tells them apart, we take the first as the smaller one. The rule adds
    readings up, and the sum is right either way.
    """
    found = decimals(whole, [chart])  # refuses a chart that does not agree with the whole millimetres
    inside = between(whole, chart.start, chart.end)
    for (_, readings), drawn in zip(chart_bins([t for t, _ in inside]), chart.bins):
        low, high = drawn["min"], drawn["max"]
        if len(readings) == 2 and low is not None and high is not None:
            less, more = (t for t, _ in sorted((inside[i] for i in readings), key=lambda r: r[1]))
            if found.get(less) == high or found.get(more) == low:
                less, more = more, less
            found.setdefault(less, low)
            found.setdefault(more, high)
    return found


def readable(times: list[datetime]) -> list[datetime]:
    """The longest stretch, from the first reading on, whose chart has no more than two in a bin.

    All bins of a chart are equally long, so long gaps crowd the readings between them. What does
    not fit is left for the next look.
    """
    for n in range(len(times), 2, -1):
        if all(len(inside) <= 2 for _, inside in chart_bins(times[:n])):
            return times[:n]
    return times[:2]


def read(body: bytes) -> Answer:
    kept = json.loads(body)
    whole, wrong = series(kept["data"].splitlines()), kept.get("no_decimals", "")
    if wrong or "chart" not in kept:
        return Answer(whole, {}, wrong)
    asked = parse_qs(urlsplit(kept["chart_url"]).query)
    chart = Chart(moment(asked["start_date"][0]), moment(asked["end_date"][0]), json.loads(kept["chart"]))
    return Answer(whole, true_values(whole, chart), "")


def known(answers: Iterable[tuple[datetime, bytes]]) -> dict[datetime, Reading]:
    """Every reading in these answers, in order. What cannot be rain, such as -6999, counts as missing."""
    have: dict[datetime, Reading] = {}
    for received, body in answers:
        answer = read(body)
        for t, mm in answer.whole:
            before = have.get(t)
            seen = before.seen if before else received
            if t in answer.exact:
                have[t] = Reading(answer.exact[t], True, seen)
            elif not (before and before.exact):
                have[t] = Reading(mm, False, seen)
    return {t: r for t, r in sorted(have.items()) if 0 <= r.mm < math.inf}


def ask_from(have: dict[datetime, Reading], earliest: datetime) -> datetime:
    """The last reading before the first one that still lacks its decimals."""
    since = earliest
    for t, r in have.items():
        if t >= earliest:
            if not r.exact:
                break
            since = t
    return since


def look(
    path: str, have: dict[datetime, Reading], earliest: datetime, now: datetime, get: Callable[[str], bytes]
) -> tuple[str, bytes]:
    """Ask once for what we do not `have` yet. Returns the address, and both answers in one body."""
    url = address(path, "data", ask_from(have, earliest))
    kept = {"data": get(url).decode("utf-8-sig")}
    times = [t for t, _ in series(kept["data"].splitlines())]
    if times and times[-1] > now:
        last = times[-1].astimezone(ATHENS)
        raise ValueError(f"μέτρηση από το μέλλον, {last:%d/%m %H:%M}. Πάει λάθος το ρολόι του σταθμού ή αυτού του υπολογιστή")
    if len(times) > 2 and (first := have.get(times[0])) and first.exact:
        times = times[1:]  # a gap after the last reading that we have would only crowd the new ones
    asked = readable(times)
    if len(asked) > 1:  # the site draws no chart of a single reading
        kept["chart_url"] = address(path, "chart", asked[0], asked[-1])
        try:
            kept["chart"] = get(kept["chart_url"]).decode()
            read(json.dumps(kept).encode())
        except Exception as error:  # noqa: BLE001 - the readings are worth keeping without their decimals
            kept["no_decimals"] = f"{type(error).__name__}: {error}"
    return url, json.dumps(kept, ensure_ascii=False).encode()


def record(store: Store, source: str, path: str, reach: timedelta, now: datetime, get: Callable[[str], bytes]) -> bool:
    """One look at one station, `reach` back at most. Returns True when it brought something new."""
    answers = store.between(source, now - reach, now)
    have = known(answers)
    url, body = look(path, have, now - reach, now, get)
    wrong = read(body).no_decimals
    note = f"χωρίς δεκαδικά, {wrong}" if wrong else ""
    if known([*answers, (now, body)]) == have:
        store.nothing_new(source, now, note)
        return False
    return store.save(source, url, body, received_at=now, note=note)
