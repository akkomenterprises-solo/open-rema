"""Live rain of the stations, from a made-up site that answers like system.openhi.net."""
import json
import math
import random
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest

from rema.sources import openhi, openhi_live
from rema.sources.openhi import AHEAD, moment
from rema.sources.openhi_live import Reading
from rema.store import Store
from tests.conftest import T0
from tests.test_history import DRIZZLE, drawn, water

HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
QUARTER = 15 * MINUTE
REACH = 28 * HOUR
NAME, PATH = "openhi-x", "stations/1/timeseriesgroups/2/timeseries/3"


def whole_mm(mm: float) -> int:
    return math.floor(mm + 0.5)


class Site:
    """One series. Whole millimetres as text, and the true values only as a chart."""

    def __init__(self, true: openhi.Series, path: str = PATH) -> None:
        self.true, self.path, self.now = true, path, T0
        self.asked: list[str] = []
        self.instead: dict[str, bytes | Exception] = {}  # "data" or "chart": what it answers when something is wrong

    @staticmethod
    def appears(t: datetime) -> datetime:
        """A station sends what it has every quarter of an hour, and the site shows it 14 minutes later."""
        return t + (T0 - t) % QUARTER + 14 * MINUTE

    def shown(self, start: datetime, end: datetime) -> openhi.Series:
        return [(t, mm) for t, mm in self.true if start <= t <= end and self.appears(t) <= self.now]

    def __call__(self, url: str) -> bytes:
        self.asked.append(url)
        parts, asked = urlsplit(url), parse_qs(urlsplit(url).query)
        what = parts.path.removeprefix(f"/api/{self.path}/").strip("/")
        assert what in ("data", "chart")
        if (wrong := self.instead.get(what)) is not None:
            if isinstance(wrong, Exception):
                raise wrong
            return wrong
        end = moment(asked["end_date"][0]) if "end_date" in asked else T0 + 10_000 * HOUR
        found = self.shown(moment(asked["start_date"][0]), end)
        if what == "data":
            return "".join(f"{t + AHEAD:%Y-%m-%d %H:%M},{whole_mm(mm)},\r\n" for t, mm in found).encode()
        return json.dumps(drawn(found).bins if len(found) > 1 else []).encode()


def look(site: Site, store: Store, now: datetime) -> bool:
    """One look. It never costs more than two requests."""
    site.now = now
    before = len(site.asked)
    try:
        return openhi_live.record(store, NAME, PATH, REACH, now, site)
    finally:
        assert len(site.asked) - before <= 2


def have(store: Store, now: datetime) -> dict[datetime, Reading]:
    found = openhi_live.known(store.between(NAME, now - REACH, now))
    return {t: r for t, r in found.items() if t >= now - REACH}


def amounts(store: Store, now: datetime) -> dict[datetime, tuple[float, bool]]:
    return {t: (r.mm, r.exact) for t, r in have(store, now).items()}


def truth(site: Site) -> dict[datetime, tuple[float, bool]]:
    return {t: (mm, True) for t, mm in site.shown(site.now - REACH, site.now)}


def days(minutes: int) -> openhi.Series:
    """Drizzle from 40 hours before T0 to 40 hours after it."""
    return water((DRIZZLE * 500)[: 80 * 60 // minutes], minutes, T0 - 40 * HOUR)


def asked_from(url: str) -> datetime:
    return moment(parse_qs(urlsplit(url).query)["start_date"][0])


@pytest.mark.parametrize("minutes", [15, 5])
def test_the_first_look_goes_back_a_day_and_the_next_ones_only_to_the_last_reading(minutes):
    site, store = Site(days(minutes)), Store(":memory:")
    assert look(site, store, T0 + 3 * MINUTE)
    assert asked_from(site.asked[0]) == T0 + 3 * MINUTE - REACH
    assert set(have(store, site.now)) == set(truth(site)) and max(have(store, site.now)) == T0 - QUARTER
    assert all(r.exact for r in have(store, site.now).values())

    for later in (18, 33, 48):
        site.asked.clear()
        assert look(site, store, T0 + later * MINUTE)
        assert asked_from(site.asked[0]) == T0 + (later - 33) * MINUTE
        assert store.last_attempt(NAME) == (site.now, True, "νέο")
        new = {t: r for t, r in amounts(store, site.now).items() if t > asked_from(site.asked[0])}
        assert new == {t: r for t, r in truth(site).items() if t in new} and len(new) == 15 // minutes


def test_two_readings_in_one_bin_keep_their_sum():
    site, store = Site(days(5)), Store(":memory:")  # 28 hours of them are 336, and a chart has 200 bins
    look(site, store, T0 + 3 * MINUTE)
    got, true = amounts(store, site.now), truth(site)
    assert all(whole_mm(got[t][0]) == whole_mm(true[t][0]) for t in true)
    assert sum(mm for mm, _ in got.values()) == pytest.approx(sum(mm for mm, _ in true.values()), abs=0.5)


def test_a_reading_that_is_known_from_the_next_bin_tells_the_other_one():
    # 0, 5 and 15 minutes: the first bin ends exactly on the second reading, which also has a bin alone
    true = [(T0, 2.2), (T0 + 5 * MINUTE, 1.8), (T0 + 15 * MINUTE, 0.4)]
    assert openhi_live.true_values([(t, float(whole_mm(mm))) for t, mm in true], drawn(true)) == dict(true)


def test_a_look_without_news_is_logged_and_keeps_nothing():
    site, store = Site(days(15)), Store(":memory:")
    look(site, store, T0 + 3 * MINUTE)
    assert not look(site, store, T0 + 10 * MINUTE)
    assert len(site.asked) == 3  # no chart for a reading we already have
    assert store.last_attempt(NAME) == (T0 + 10 * MINUTE, True, "ίδιο")
    assert store.db.execute("SELECT COUNT(*) FROM raw").fetchone() == (1,)


def test_a_failed_look_loses_nothing():
    site, store = Site(days(15)), Store(":memory:")
    look(site, store, T0 + 3 * MINUTE)
    site.instead["data"] = OSError("κάτω")
    for minutes in (18, 33, 48):
        with pytest.raises(OSError):
            look(site, store, T0 + minutes * MINUTE)
    site.instead.clear()
    look(site, store, T0 + 63 * MINUTE)
    assert amounts(store, site.now) == truth(site)


@pytest.mark.parametrize(
    "answer", [OSError("κάτω"), b"<html>maintenance</html>", b"[]", b'[{"timestamp": 1, "min": 0, "max": 0}]', b'{"detail": "no"}']
)
def test_without_the_chart_the_whole_millimetres_are_kept_and_the_log_says_so(answer):
    site, store = Site(days(15)), Store(":memory:")
    look(site, store, T0 + 3 * MINUTE)
    site.instead["chart"] = answer
    look(site, store, T0 + 18 * MINUTE)
    look(site, store, T0 + 33 * MINUTE)
    _, worked, detail = store.last_attempt(NAME)
    assert worked and detail.startswith("νέο, χωρίς δεκαδικά, ")
    rounded = {t: (float(whole_mm(mm)), False) for t, mm in site.shown(T0, site.now)}
    assert len(rounded) == 2 and {t: r for t, r in amounts(store, site.now).items() if t >= T0} == rounded

    site.instead.clear()
    look(site, store, T0 + 48 * MINUTE)  # the decimals of all three come with the next chart
    assert amounts(store, site.now) == truth(site)
    assert have(store, site.now)[T0].seen == T0 + 18 * MINUTE  # we knew of it since then


@pytest.mark.parametrize("page", [b"<html>maintenance</html>", b'{"detail": "Not found."}', b"\x89PNG\r\n"])
def test_a_changed_format_is_a_failure(page):
    site, store = Site(days(15)), Store(":memory:")
    site.instead["data"] = page
    with pytest.raises(ValueError):
        look(site, store, T0)
    assert store.latest(NAME) is None


def test_a_clock_that_runs_ahead_is_a_failure_that_says_so():
    site, store = Site([(t + HOUR, mm) for t, mm in days(15)]), Store(":memory:")
    site.appears = lambda t: t - HOUR + 14 * MINUTE
    with pytest.raises(ValueError, match="από το μέλλον, 01/01 14:45. Πάει λάθος το ρολόι"):
        look(site, store, T0 + 3 * MINUTE)


def test_what_cannot_be_rain_counts_as_missing():
    data = "2030-01-01 13:15,1,\r\n2030-01-01 13:30,,\r\n2030-01-01 13:45,-6999,\r\n2030-01-01 14:00,nan,\r\n2030-01-01 14:15,2,\r\n"
    found = openhi_live.known([(T0, json.dumps({"data": data}).encode())])
    assert [r.mm for r in found.values()] == [1.0, 2.0]


def test_a_station_that_was_quiet_for_days_gives_an_empty_answer():
    site, store = Site([]), Store(":memory:")
    assert not look(site, store, T0)
    assert len(site.asked) == 1 and store.last_attempt(NAME) == (T0, True, "ίδιο")
    site.true = [(T0, 1.4)]
    assert look(site, store, T0 + 18 * MINUTE)
    assert amounts(store, site.now) == {T0: (1.0, False)}  # the site draws no chart of one reading
    site.true = [(T0, 1.4), (T0 + QUARTER, 0.4)]
    assert look(site, store, T0 + 33 * MINUTE)
    assert amounts(store, site.now) == truth(site)


@pytest.mark.parametrize("minutes", [15, 5])
def test_readings_after_a_gap_come_with_their_decimals_at_once(minutes):
    true = [r for r in days(minutes) if not T0 < r[0] <= T0 + 2 * HOUR]
    site, store = Site(true), Store(":memory:")
    look(site, store, T0 + 18 * MINUTE)
    for later in range(33, 300, 15):
        look(site, store, T0 + later * MINUTE)
        new = {t: r for t, r in amounts(store, site.now).items() if t > T0}
        assert new == {t: r for t, r in truth(site).items() if t > T0}
    assert len(new) > 2


def test_more_gap_than_data_takes_one_look_for_each_side():
    hour = days(5)[:13]
    site, store = Site([*hour, *((t + 9 * HOUR, mm) for t, mm in hour)]), Store(":memory:")
    now = hour[-1][0] + 9 * HOUR + 18 * MINUTE
    look(site, store, now)
    assert set(amounts(store, now)) == set(truth(site))
    assert {t for t, r in have(store, now).items() if r.exact} >= {t for t, _ in hour}
    look(site, store, now + QUARTER)
    assert amounts(store, site.now) == truth(site)


@pytest.mark.parametrize("seed", range(8))
def test_whatever_goes_wrong_we_end_up_with_what_the_site_has(seed):
    """Gaps, extra readings, a site that fails and a recorder that sleeps."""
    chance = random.Random(seed)
    every = [5, 15][seed % 2]
    true: openhi.Series = []
    t = T0 - 40 * HOUR
    while t < T0 + 30 * HOUR:
        true.append((t, chance.choice([0.0, 0.0, 0.2, 0.4, 0.6, 1.8, 7.4])))
        if every == 15 and chance.random() < 0.05:
            true.append((t + 5 * MINUTE, 3.2))  # a station sends one more after strong rain
        t += every * MINUTE * (1 if chance.random() < 0.99 else chance.randrange(2, 40))
    site, store = Site(true), Store(":memory:")
    now = T0 + 3 * MINUTE
    while now < T0 + 24 * HOUR:
        now += QUARTER if chance.random() < 0.95 else chance.randrange(1, 40) * QUARTER
        site.instead = {what: OSError("κάτω") for what in ("data", "chart") if chance.random() < 0.1}
        try:
            look(site, store, now)
        except OSError:
            continue
        got = amounts(store, now)
        assert list(got) == list(truth(site))  # no reading comes late, only its decimals
        assert [whole_mm(mm) for mm, _ in got.values()] == [whole_mm(mm) for mm, _ in truth(site).values()]
    site.instead = {}
    for _ in range(4):
        now += QUARTER
        look(site, store, now)
    got = amounts(store, now)
    assert all(exact for _, exact in got.values())
    assert sum(mm for mm, _ in got.values()) == pytest.approx(sum(mm for mm, _ in truth(site).values()), abs=0.5)
