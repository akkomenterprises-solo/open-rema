"""The rain rule, now, on the stations inside the basin that report live.

It is the same rule that replay.py runs on past storms. It sees only what had reached us by the
moment we ask about, and a station whose readings stopped coming has no view.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from .model import Basin, Gauge, Level, Obs, Rules, shown
from .replay import reason
from .rules import DAY, BasinState, GaugeState, basin_state
from .sources import openhi_live
from .sources.openhi import MINUTE, TEN, observations
from .sources.openhi_live import Reading
from .store import Store

Readings = dict[datetime, Reading]

COLLECT = "python -m rema collect --stations"
EVER = datetime(1970, 1, 1, tzinfo=timezone.utc)


def stations(basin: Basin) -> Basin:
    """The basin with only the gauges that report live."""
    return replace(basin, gauges={i: g for i, g in basin.gauges.items() if g.live})


def source(gauge: Gauge) -> str:
    return f"openhi-{gauge.id}"


def reach(rules: Rules) -> timedelta:
    """The rule adds up a whole day, as it was up to one window ago. The reading before that is needed too."""
    return DAY + rules.intensity_window + timedelta(hours=1)


def look(store: Store, gauge: Gauge, rules: Rules, now: datetime, get: Callable[[str], bytes]) -> bool:
    """Ask one station for what is new. Returns True when something was."""
    assert gauge.live is not None
    return openhi_live.record(store, source(gauge), gauge.live.path, reach(rules), now, get)


def rain(store: Store, basin: Basin, now: datetime) -> dict[str, Readings]:
    """What every station had given us by `now`, as far back as the rule looks."""
    since = now - reach(basin.rules)
    return {i: openhi_live.known(store.between(source(g), since, now)) for i, g in stations(basin).gauges.items()}


def reports(gauge: Gauge, have: Readings) -> list[Obs]:
    """The readings as the rule takes them, each known from the moment we had all of it."""
    found = observations(gauge.id, [(t, r.mm) for t, r in have.items()], TEN)
    return [
        replace(o, received_at=max(r.seen for t, r in have.items() if o.end - o.minutes * MINUTE < t <= o.end))
        for o in found
    ]


def state(basin: Basin, have: dict[str, Readings], now: datetime) -> BasinState:
    live = stations(basin)
    return basin_state(live, [o for i, g in live.gauges.items() for o in reports(g, have[i])], now)


def holes(times: list[datetime], every: timedelta) -> list[tuple[datetime, datetime]]:
    """The neighbours between which at least one reading is missing."""
    return [(a, b) for a, b in zip(times, times[1:]) if b - a > every]


def missing(times: list[datetime], every: timedelta, since: datetime) -> timedelta:
    """The time from `since` to the last reading that no reading covers."""
    points = [since, *(t for t in times if t > since)]
    return sum((b - a - every for a, b in holes(points, every)), timedelta())


def lasting(span: timedelta) -> str:
    minutes = span // MINUTE
    return f"{minutes} λεπτά" if minutes < 120 else f"{minutes / 60:.1f} ώρες"


def today(store: Store, basin: Basin, now: datetime) -> Iterator[str]:
    """The level of the rule, the reason, and what it knows of each station."""
    have = rain(store, basin, now)
    found = state(basin, have, now)
    blind = len(found.blind)
    without = f", {blind} από τους {len(found.gauges)} χωρίς εικόνα" if blind and found.level != Level.NO_VIEW else ""
    yield f"Ο κανόνας τώρα, από τους σταθμούς μέσα στη λεκάνη: {found.level.label}{without}"
    yield from (f"  {why}" for s in found.gauges if (why := reason(s)))
    if found.level == Level.NO_SIGNAL:
        yield "  Αυτό δεν σημαίνει ότι δεν υπάρχει κίνδυνος."
    for s in found.gauges:
        yield f"  {s.gauge.name}: {_no_view(store, s.gauge) if s.silent else _view(s, have[s.gauge.id], now)}"
    yield "  Ο κανόνας είναι σε δοκιμή. Δεν ξέρουμε πόσο συχνά πετυχαίνει."


def _no_view(store: Store, gauge: Gauge) -> str:
    looked, last = store.last_success(source(gauge)), store.latest(source(gauge))
    if not looked:
        return f"χωρίς εικόνα, δεν έχει πετύχει καμία λήψη. Τρέξε: {COLLECT}"
    newest = max(openhi_live.known([last]), default=None) if last else None
    reading = f"τελευταία μέτρηση {shown(newest)}" if newest else "καμία μέτρηση"
    return f"χωρίς εικόνα, {reading}, τελευταία λήψη {shown(looked)}"


def _view(s: GaugeState, have: Readings, now: datetime) -> str:
    assert s.gauge.live is not None
    doubts = []
    if lost := missing(list(have), s.gauge.live.every, now - DAY):
        doubts.append(f"λείπουν {lasting(lost)}")
    if rounded := sum(not r.exact for t, r in have.items() if t > now - DAY):
        doubts.append("μία μέτρηση χωρίς δεκαδικά" if rounded == 1 else f"{rounded} μετρήσεις χωρίς δεκαδικά")
    more = f" ({', '.join(doubts)}, μπορεί να έβρεξε περισσότερο)" if doubts else ""
    return f"{s.rain_24h_mm:g} mm σε 24 ώρες, ως {shown(max(have))}{more}"


def gaps(store: Store, gauge: Gauge, longer_than: timedelta, now: datetime) -> Iterator[str]:
    """What is missing from the readings themselves, however well the looks went."""
    assert gauge.live is not None
    times = list(openhi_live.known(store.between(source(gauge), EVER, now)))
    if not times:
        yield "καμία μέτρηση"
        return
    small = []
    for a, b in holes(times, gauge.live.every):
        if b - a > longer_than:
            yield f"λείπουν μετρήσεις από {shown(a)} ως {shown(b)}"
        else:
            small.append(b - a - gauge.live.every)
    if small:
        count = "ένα μικρό κενό" if len(small) == 1 else f"{len(small)} μικρά κενά"
        yield f"{count} στις μετρήσεις, {lasting(sum(small, timedelta()))}"
    if now - times[-1] > longer_than + gauge.live.publish_delay:
        yield f"λείπουν μετρήσεις από {shown(times[-1])} ως τώρα"
    else:
        yield f"τελευταία μέτρηση {shown(times[-1])}"
