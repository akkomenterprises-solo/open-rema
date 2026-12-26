"""The rule on live rain, from three made-up stations that answer like system.openhi.net."""
from datetime import datetime, timedelta

import pytest

from rema import live
from rema.__main__ import collect_once, collect_stations, main
from rema.model import Basin, Level, RainOver
from rema.replay import reason
from rema.rules import BasinState, basin_state
from rema.sources import openhi
from rema.store import Store
from tests.conftest import ROOT, T0, rain
from tests.test_openhi_live import HOUR, MINUTE, QUARTER, Site

CONFIG = ["--config", str(ROOT / "config")]
FIRST = T0 + 18 * MINUTE  # when we see the readings that end at T0
STEADY = [4.0] * 12  # 48 mm in three hours, never 3 mm in ten minutes
STEP = {"rema": 15, "ektropi": 15, "komvos": 5}


def fall(amounts: list[float], minutes: int = 15, until: datetime = T0) -> openhi.Series:
    """Forty dry hours and then these readings, the last one at `until`."""
    all_of_them = [0.0] * (40 * 60 // minutes) + amounts
    return [(until - (len(all_of_them) - 1 - i) * minutes * MINUTE, mm) for i, mm in enumerate(all_of_them)]


class Stations:
    """The stations of the configuration and our store. A station that is not mentioned is dry."""

    def __init__(self, basin: Basin, store: Store | None = None, dry_until: datetime = T0, **true: openhi.Series) -> None:
        self.basin, self.store, self.asked = basin, store or Store(":memory:"), []
        self.sites = {
            i: Site(true.get(i, fall([], STEP[i], dry_until)), g.live.path) for i, g in live.stations(basin).gauges.items()
        }

    def __call__(self, url: str) -> bytes:
        self.asked.append(url)
        return next(site(url) for site in self.sites.values() if site.path in url)

    def look(self, now: datetime) -> list[str]:
        for site in self.sites.values():
            site.now = now
        return collect_stations(self.store, self.basin, now, self)

    def state(self, now: datetime) -> BasinState:
        return live.state(self.basin, live.rain(self.store, self.basin, now), now)

    def today(self, now: datetime) -> str:
        return "\n".join(live.today(self.store, self.basin, now))


def test_three_stations_are_inside_the_basin_and_only_those_report_live(basin):
    assert [g.name for g in live.stations(basin).gauges.values()] == ["Ρέμα", "Εκτροπή", "Κόμβος"]
    assert all(g.in_basin == (g.live is not None) for g in basin.gauges.values())


def test_enough_rain_at_one_station_is_high_now_with_the_reason(basin):
    here = Stations(basin, rema=fall(STEADY))
    assert here.look(FIRST) == [f"01/01 14:18  openhi-{i}: νέα δεδομένα" for i in STEP]
    state = here.state(FIRST)
    assert state.level == Level.HIGH and not state.blind
    assert [s.fills_stream for s in state.gauges] == [RainOver(3, 48.0), None, None]
    printed = here.today(FIRST)
    assert "μέσα στη λεκάνη: ΥΨΗΛΟ\n  Ρέμα: 48 mm σε 3 ώρες" in printed
    assert "Κόμβος: 0 mm σε 24 ώρες, ως 01/01 14:00\n" in printed


def test_readings_every_five_minutes_give_ten_minute_rain_and_slower_ones_a_lower_bound(basin):
    here = Stations(basin, komvos=fall([9.0, 9.0], 5), rema=fall([18.0]))  # the same rain at both
    here.look(FIRST)
    rema, _, komvos = here.state(FIRST).gauges
    assert (rema.rain_24h_mm, rema.peak_10min_mm, rema.peak_is_minimum) == (18.0, 12.0, True)
    assert (komvos.rain_24h_mm, komvos.peak_10min_mm, komvos.peak_is_minimum) == (18.0, 18.0, False)


def test_every_moment_is_judged_only_by_what_had_reached_us(basin):
    here = Stations(basin, dry_until=T0 + 6 * HOUR, rema=fall([*STEADY, *[0.0] * 12], until=T0 + 6 * HOUR))
    seen = {}
    for i in range(24):
        now = FIRST + i * QUARTER
        here.look(now)
        seen[now] = here.state(now)
    high = [now for now, s in seen.items() if s.level == Level.HIGH]
    assert (high[0], high[-1]) == (T0 + 3 * HOUR + 18 * MINUTE, T0 + 6 * HOUR - 12 * MINUTE)  # up to 3 hours after the last drop
    assert {now: here.state(now) for now in seen} == seen  # asked again later, the past looks the same


def test_rain_that_started_a_day_before_the_last_drop_still_counts(basin):
    here = Stations(basin, rema=fall([0.8] * 96 + [0.0] * 10))  # it stopped two and a half hours ago
    here.look(FIRST)
    assert here.state(FIRST).gauges[0].fills_stream == RainOver(24, 76.8)


@pytest.mark.parametrize("gauge, name, minutes", [("rema", "Ρέμα", 55), ("komvos", "Κόμβος", 45)])
def test_a_station_that_stops_has_no_view_after_two_reports_and_its_delay(basin, gauge, name, minutes):
    here = Stations(basin, dry_until=T0 + 3 * HOUR, **{gauge: fall([], STEP[gauge])})
    for later in (18, 33, 44):
        here.look(T0 + later * MINUTE)
    now = T0 + minutes * MINUTE
    assert not here.state(now - MINUTE).blind
    assert [g.name for g in here.state(now).blind] == [name]
    printed = here.today(now)
    assert "κανένα σήμα, 1 από τους 3 χωρίς εικόνα\n  Αυτό δεν σημαίνει ότι δεν υπάρχει κίνδυνος." in printed
    assert f"{name}: χωρίς εικόνα, τελευταία μέτρηση 01/01 14:00, τελευταία λήψη 01/01 14:44" in printed


def test_a_station_that_stops_soon_after_a_long_gap_is_not_trusted_for_hours(basin):
    """The first report after a gap covers the whole gap. It says nothing about how often the next ones are due."""
    back = [(t, mm) for t, mm in fall([]) if not T0 - 6 * HOUR < t < T0]
    here = Stations(basin, dry_until=T0 + 2 * HOUR, rema=back)
    here.look(FIRST)
    assert max(live.reports(basin.gauges["rema"], live.rain(here.store, basin, FIRST)["rema"]), key=lambda o: o.end).minutes == 360
    here.look(T0 + 48 * MINUTE)
    assert [g.name for g in here.state(T0 + 55 * MINUTE).blind] == ["Ρέμα"]


@pytest.mark.parametrize("gauge", ["rema", "komvos"])
def test_silence_in_strong_rain_is_a_warning_sign(basin, gauge):
    minutes = STEP[gauge]
    here = Stations(basin, dry_until=T0 + 9 * HOUR, **{gauge: fall([0.4 * minutes] * 2, minutes)})  # 4 mm in ten minutes
    here.look(FIRST)
    assert here.state(FIRST).level == Level.NO_SIGNAL
    here.look(now := T0 + 63 * MINUTE)
    state = here.state(now)
    assert state.level == Level.WATCH
    assert "σιωπή από τις 14:00, ενώ έβρεχε δυνατά" in next(filter(None, map(reason, state.gauges)))
    here.look(now := T0 + 7 * HOUR)
    assert here.state(now).level == Level.NO_SIGNAL and len(here.state(now).blind) == 1


def test_without_readings_we_say_no_view_and_never_that_all_is_well(basin):
    here = Stations(basin)
    printed = here.today(T0)
    assert "μέσα στη λεκάνη: ΧΩΡΙΣ ΕΙΚΟΝΑ\n" in printed
    assert printed.count("χωρίς εικόνα, δεν έχει πετύχει καμία λήψη. Τρέξε: python -m rema collect --stations") == 3
    here.look(FIRST)
    assert "χωρίς εικόνα" not in here.today(FIRST)
    later = here.today(FIRST + 5 * HOUR)  # the recorder stopped
    assert later.count("χωρίς εικόνα, τελευταία μέτρηση 01/01 14:00, τελευταία λήψη 01/01 14:18") == 3
    assert not any(word in (printed + later).lower() for word in ("ασφαλ", "όλα καλά"))


def test_a_station_that_answers_with_nothing_has_no_view(basin):
    here = Stations(basin, rema=[])
    here.look(FIRST)
    assert "Ρέμα: χωρίς εικόνα, καμία μέτρηση, τελευταία λήψη 01/01 14:18" in here.today(FIRST)


def test_missing_and_rounded_readings_are_named_next_to_the_rain(basin):
    holed = [(t, mm) for t, mm in fall([1.4]) if t not in (T0 - HOUR, T0 - 26 * HOUR)]  # one of them is too old to matter
    here = Stations(basin, dry_until=T0 + QUARTER, rema=[*holed, (T0 + QUARTER, 0.4)])
    here.look(FIRST)
    assert "Ρέμα: 1.4 mm σε 24 ώρες, ως 01/01 14:00 (λείπουν 15 λεπτά, μπορεί να έβρεξε περισσότερο)" in here.today(FIRST)
    here.sites["rema"].instead["chart"] = OSError("κάτω")
    here.look(now := FIRST + QUARTER)
    assert "ως 01/01 14:15 (λείπουν 15 λεπτά, μία μέτρηση χωρίς δεκαδικά, μπορεί" in here.today(now)


def test_one_broken_station_does_not_stop_the_others(basin):
    here = Stations(basin)
    here.sites["rema"].instead["data"] = OSError("δεν απαντά")
    lines = here.look(FIRST)
    assert [("ΑΠΟΤΥΧΙΑ, δεν απαντά" in x, "νέα δεδομένα" in x) for x in lines] == [(True, False), (False, True), (False, True)]
    assert here.store.last_attempt("openhi-rema") == (FIRST, False, "OSError: δεν απαντά")
    assert [g.name for g in here.state(FIRST).blind] == ["Ρέμα"]


def test_a_live_gauge_has_its_own_delay_in_old_rain_too(basin):
    burst = rain("rema", [12.0] * 5)  # from a file, so without the time it reached us
    assert basin_state(basin, burst, T0 + 64 * MINUTE).level == Level.WATCH
    assert basin_state(basin, burst, T0 + 65 * MINUTE).level == Level.HIGH  # 48 mm, the last of them 25 minutes ago


@pytest.fixture
def pc(tmp_path, monkeypatch, basin):
    """Our program with its own database, on a clock that we set. Only the made-up stations answer."""

    class PC:
        db = tmp_path / "x.sqlite"
        here = Stations(basin, Store(db), dry_until=T0 + 12 * HOUR)

        def __call__(self, now: datetime, *command: str) -> int:
            monkeypatch.setattr("rema.__main__.utc_now", lambda: now)
            for site in self.here.sites.values():
                site.now = now
            return main([*CONFIG, "--db", str(self.db), *command])

    def refuse(url: str) -> bytes:
        raise OSError("χωρίς δίκτυο")

    monkeypatch.setattr(collect_once, "__defaults__", (refuse,))
    monkeypatch.setattr(collect_stations, "__defaults__", (PC.here,))
    return PC()


def test_only_the_command_for_the_stations_asks_the_stations(pc, capsys):
    assert pc(FIRST, "collect") == 1  # the recorder that runs every half hour
    assert pc.here.asked == [] and pc.here.store.sources() == ["meteoalarm_gr", "openmeteo_ensemble"]
    assert pc(FIRST, "collect", "--stations") == 0
    assert len(pc.here.asked) == 6 and capsys.readouterr().out.count("νέα δεδομένα") == 3
    assert pc.here.store.last_attempt("meteoalarm_gr")[1] is False


def test_the_exit_code_is_about_this_run_only(pc):
    assert pc(FIRST, "collect", "--stations") == 0
    assert pc(FIRST + MINUTE, "collect") == 1  # what the stations gave a minute ago does not hide it
    for site in pc.here.sites.values():
        site.instead["data"] = OSError("κάτω")
    assert pc(FIRST + QUARTER, "collect", "--stations") == 1


def test_a_station_gets_one_try_and_no_second(monkeypatch):
    calls = []
    monkeypatch.setattr("rema.fetch.urlopen", lambda request, timeout: calls.append(request) or (_ for _ in ()).throw(TimeoutError()))
    get = collect_stations.__defaults__[0]
    with pytest.raises(TimeoutError):
        get("https://system.openhi.net/")
    assert len(calls) == 1


def test_today_shows_the_rule_next_to_whatever_else_there_is(pc, capsys):
    assert pc(FIRST, "today") == 1
    assert "Τρέξε πρώτα: python -m rema collect" in capsys.readouterr().out
    pc(FIRST, "collect", "--stations")
    capsys.readouterr()
    assert pc(FIRST, "today") == 0
    printed = capsys.readouterr().out
    assert "Προειδοποιήσεις ΕΜΥ: χωρίς εικόνα" in printed and "Σενάρια βροχής: χωρίς εικόνα" in printed
    assert "Ο κανόνας τώρα, από τους σταθμούς μέσα στη λεκάνη: κανένα σήμα" in printed


def test_status_shows_every_kind_of_gap(pc, capsys):
    assert pc(FIRST, "status") == 1
    capsys.readouterr()
    pc.here.sites["rema"].true = [r for r in pc.here.sites["rema"].true if not T0 + HOUR < r[0] < T0 + 3 * HOUR]
    pc.here.sites["komvos"].true = [r for r in pc.here.sites["komvos"].true if r[0] not in (T0, T0 + QUARTER)]
    pc.here.sites["ektropi"].true = [r for r in pc.here.sites["ektropi"].true if r[0] <= T0]
    asleep = range(20, 28)
    for i in range(36):
        if i not in asleep:
            pc(FIRST + i * QUARTER, "collect", "--stations")
    capsys.readouterr()
    assert pc(FIRST + 35 * QUARTER, "status") == 0
    printed = capsys.readouterr().out.split("openhi-")[1:]
    ektropi, komvos, rema = printed
    slept = "  κενό από 01/01 19:03 ως 01/01 21:18\n"
    assert slept in rema and slept in komvos  # the laptop slept
    assert "  λείπουν μετρήσεις από 01/01 15:00 ως 01/01 17:00\n" in rema  # the station did not write
    assert "  τελευταία μέτρηση 01/01 22:45\n" in rema and "  τελευταία μέτρηση 01/01 22:45\n" in komvos
    assert "  2 μικρά κενά στις μετρήσεις, 10 λεπτά\n" in komvos and "λείπουν" not in komvos
    assert "  λείπουν μετρήσεις από 01/01 14:00 ως τώρα\n" in ektropi  # and it stopped for good


def test_status_names_a_station_that_was_never_asked(pc, capsys):
    pc(FIRST, "collect")
    capsys.readouterr()
    assert pc(FIRST, "status") == 0
    printed = capsys.readouterr().out
    assert all(f"openhi-{i}: καμία λήψη ακόμη. Τρέξε: python -m rema collect --stations" in printed for i in STEP)


def test_status_keeps_its_old_limit_for_the_other_sources_unless_told(pc, capsys):
    store = pc.here.store
    for minutes in (0, 60):
        store.nothing_new("meteoalarm_gr", T0 + minutes * MINUTE)
        store.nothing_new("openhi-rema", T0 + minutes * MINUTE)
    pc(T0 + 61 * MINUTE, "status")
    printed = capsys.readouterr().out
    assert printed.count("κενό από 01/01 14:00 ως 01/01 15:00") == 1
    assert printed.index("openhi-rema") < printed.index("κενό από")
    pc(T0 + 61 * MINUTE, "status", "--gap", "30")
    assert capsys.readouterr().out.count("κενό από 01/01 14:00 ως 01/01 15:00") == 2


def test_a_missing_day_is_told_in_hours():
    assert [live.lasting(timedelta(minutes=m)) for m in (15, 119, 120, 1335)] == ["15 λεπτά", "119 λεπτά", "2.0 ώρες", "22.2 ώρες"]
