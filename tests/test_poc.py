"""The judge of the proof of concept, on made-up rain and water only."""
import hashlib
import random
import shutil
from dataclasses import replace
from datetime import timedelta

import pytest

from rema import poc, poc_report
from rema.__main__ import main
from rema.history import Span
from rema.model import Level, Obs, from_athens, load_basin
from rema.rules import basin_state
from rema.sources.openhi import Series
from tests.conftest import ROOT, T0
from tests.test_history import CALM, FLOOD, SETTINGS, station_files, water

HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)
LOCK_FILE = ROOT / "config" / "mandra_poc.toml"
LOCK = poc.load_lock(LOCK_FILE, load_basin(ROOT / "config" / "mandra.toml"))
RULES = LOCK.basin.rules
TRIAL = replace(LOCK, first_look=T0, last_look=T0 + 40 * HOUR)


def fell(amounts: list[float], minutes: int) -> Series:
    """A dry reading at T0, and then one every so many minutes."""
    return water([0.0, *amounts], minutes)


def at(hours: float) -> object:
    return T0 + hours * HOUR


def test_the_lock_is_read_as_it_is_written():
    assert (LOCK.first_look, LOCK.last_look) == (from_athens("2021-01-01 00:00"), from_athens("2026-12-22 23:55"))
    assert [g.name for g in LOCK.basin.gauges.values()] == ["Ρέμα", "Εκτροπή", "Κόμβος"]
    assert (RULES.publish_delay, RULES.intensity_window, RULES.silence_alert) == (25 * MINUTE, 3 * HOUR, 6 * HOUR)
    assert (RULES.high.rain_24h_mm, RULES.high.rain_10min_mm) == (60, 10)
    assert (RULES.watch.rain_24h_mm, RULES.watch.rain_10min_mm, RULES.missed_reports) == (20, 3, 2)
    assert LOCK.big_starts == (from_athens("2025-12-04 15:15"), from_athens("2025-12-05 00:45"))
    assert LOCK.high_due == LOCK.big_starts[1] - 45 * MINUTE
    assert (LOCK.judge, LOCK.big_m, LOCK.after, LOCK.join, LOCK.false_share) == ("Εκτροπή", 1.0, 3 * HOUR, 6 * HOUR, 0.5)


def as_taken(rain: Series) -> list[tuple[int, int, float]]:
    return [((o.end - T0) // MINUTE, o.minutes, o.rain_mm) for o in poc.observations("Κόμβος", rain, LOCK.sum_below)]


def test_five_minute_readings_are_added_up_in_the_ten_minutes_of_the_clock():
    assert as_taken(fell([1.0, 2.0, 3.0, 4.0, 5.0], 5)) == [(10, 10, 3.0), (20, 10, 7.0), (30, 10, 5.0)]
    lost = fell([1.0, 2.0, 3.0, 4.0, 5.0], 5)
    del lost[3]  # :15 is missing, and so :20 comes ten minutes after :10
    assert as_taken(lost) == [(10, 10, 3.0), (20, 10, 4.0), (30, 10, 5.0)]


def test_longer_steps_and_gaps_are_spread_over_all_the_time_since_the_last_reading():
    rain = [(T0 + m * MINUTE, mm) for m, mm in ((0, 0.0), (15, 6.0), (20, 2.0), (30, 5.0), (300, 9.0))]
    assert as_taken(rain) == [(15, 15, 6.0), (20, 10, 2.0), (30, 10, 5.0), (300, 270, 9.0)]


@pytest.mark.parametrize("seed", range(4))
def test_the_rule_answers_as_if_it_had_every_reading_known_by_then(seed):
    chance = random.Random(seed)
    rain: dict[str, Series] = {}
    for name, step in (("Ρέμα", 15), ("Εκτροπή", 30), ("Κόμβος", 5)):
        storm = [0.0] * (2400 // step + 1)
        for _ in range(3):
            first = chance.randrange(len(storm) - 20)
            for i in range(first, first + 20):
                storm[i] = round(chance.expovariate(1 / (0.4 * step)), 1)
        gap = chance.randrange(len(storm))
        lost = {*range(gap, gap + 600 // step), *(chance.randrange(len(storm)) for _ in range(10))}
        rain[name] = [r for i, r in enumerate(water(storm, step)) if i not in lost]
    past = poc.Past(TRIAL, rain)
    every = [o for obs in past.readings.values() for o in obs]
    seen = []
    now = TRIAL.first_look
    while now <= TRIAL.last_look:
        state = basin_state(TRIAL.basin, every, now)
        assert past.state(now) == state
        assert past.can_light(now) or state.level < Level.WATCH
        seen.append((now, state))
        now += TRIAL.look_every
    for level in (Level.WATCH, Level.HIGH):
        assert poc.lit(past.looks(), level, RULES) == poc.lit(seen, level, RULES) != []


def ran(rain: dict[str, Series]) -> dict[Level, list[poc.Lit]]:
    dry = {name: fell([0.0] * 160, 15) for name in LOCK.basin.gauges}
    looks = list(poc.Past(TRIAL, dry | rain).looks())
    return {level: poc.lit(looks, level, RULES) for level in (Level.WATCH, Level.HIGH)}


def test_a_storm_lights_and_goes_out_at_the_minute_the_lock_gives():
    # 36 mm of light rain, and then 24 mm in the ten minutes that end at 5:10 and 5:20
    on = ran({"Κόμβος": fell([0.6] * 60 + [6.0] * 4 + [0.0] * 400, 5)})
    (watch,), (high,) = on[Level.WATCH], on[Level.HIGH]
    assert (watch.start - T0, high.start - T0) == (5 * HOUR + 35 * MINUTE, 5 * HOUR + 45 * MINUTE)
    assert (watch.end, high.end) == (T0 + 8 * HOUR + 20 * MINUTE,) * 2  # three hours after the last strong ten minutes
    assert [s.gauge.name for s in high.by] == ["Κόμβος"] and not watch.silence_only


def test_a_station_that_goes_quiet_in_strong_rain_is_a_watch_that_says_so():
    (watch,) = ran({"Ρέμα": fell([0.0, 0.0, 6.0], 15)})[Level.WATCH]
    assert watch.start - T0 == 45 * MINUTE + 2 * 15 * MINUTE + 25 * MINUTE
    assert watch.end and watch.end - T0 == 45 * MINUTE + 6 * HOUR
    assert watch.silence_only and [s.gauge.name for s in watch.by] == ["Ρέμα"]


def on(start: float, end: float | None, silence: bool = False) -> poc.Lit:
    return poc.Lit(at(start), None if end is None else at(end), (), silence)


def test_two_with_less_than_six_hours_between_them_count_as_one():
    assert poc.joined([on(1, 2), on(7.9, 9)], LOCK.join) == [on(1, 9)]
    assert poc.joined([on(1, 2), on(8, 9)], LOCK.join) == [on(1, 2), on(8, 9)]
    assert poc.joined([on(1, 2, True), on(3, 4, True), on(5, None)], LOCK.join) == [on(1, None)]
    assert poc.joined([on(1, 2, True), on(3, 4, True)], LOCK.join) == [on(1, 4, True)]


DRY = water([0.05] * 200)


@pytest.mark.parametrize(
    ("levels", "broken", "false", "highest"),
    [
        ({}, [], True, 0.05),
        ({15: 1.0}, [], True, 1.0),  # exactly 1 m is not above 1 m
        ({15: 1.01}, [], False, 1.01),  # three hours after it went out
        ({15.25: 3.0, 9.75: 3.0}, [], True, 0.05),  # too late, and before it lit
        ({}, [("gap", 14, 16)], None, 0.05),
        ({}, [("gap", 15, 17)], True, 0.05),  # the gap begins when the three hours are over
        ({}, [("fault", 15, 15)], None, 0.05),
        ({}, [("noise", -14, 10)], True, 0.05),  # the noisy day was over
        ({11: 1.2}, [("gap", 12, 14)], False, 1.2),  # one good reading above 1 m is enough
    ],
)
def test_a_high_is_judged_by_the_water_until_three_hours_after_it(levels, broken, false, highest):
    good = [(t, levels.get((t - T0) / HOUR, v)) for t, v in DRY]
    stage = poc.Stage(good, tuple(Span(kind, at(a), at(b)) for kind, a, b in broken))
    judged = poc.judge(on(10, 12), stage, TRIAL)
    assert (judged.false, judged.highest and judged.highest[1]) == (false, highest)


def test_a_high_without_an_end_or_without_water_is_not_judged():
    assert poc.judge(on(10, None), poc.Stage([(at(11), 2.0)], ()), TRIAL).false is None
    assert poc.judge(on(10, 12), poc.Stage([], ()), TRIAL).false is None


def test_the_stage_is_missing_before_its_first_reading_and_after_its_last():
    def missing(first: float, last: float) -> list[tuple[float, float]]:
        every = [r for r in water([0.0] * 400) if at(first) <= r[0] <= at(last)]
        spans = poc.no_water(every, [Span("still", at(5), at(9)), Span("dropout", at(6), at(6))], HOUR, TRIAL)
        assert [s.kind for s in spans][-1] == "dropout" and all(s.kind != "still" for s in spans)
        return [((s.start - T0) / HOUR, (s.end - T0) / HOUR) for s in spans if s.kind == "gap"]

    assert missing(-2, 90) == []
    assert missing(1, 42) == []
    assert missing(4, 30) == [(0, 4), (30, 43)]


RISE = poc.Rise(1, at(20), at(24), 0.1, 1.5, at(22), {}, {})


@pytest.mark.parametrize(
    ("times", "found", "earlier"),
    [
        ([on(18, 21)], 0, []),
        ([on(18, 19), on(19.5, 25)], 1, [0]),  # only the one that stayed on until the start
        ([on(18, 20)], None, [0]),  # it went out just as the water began to rise
        ([on(20, 21)], 0, []),
        ([on(18, 19), on(21, 22), on(23, 25)], 1, [0]),  # late: the first one after the start
        ([on(24, 25)], 0, []),
        ([on(24.1, 25)], None, []),  # after the peak
        ([on(-9, -5), on(-4.5, -4), on(-4, -3)], None, [2]),  # only the 24 hours before the start
        ([on(19, None)], 0, []),
        ([], None, []),
    ],
)
def test_which_lighting_belongs_to_a_rise(times, found, earlier):
    s = poc.signal(times, RISE)
    assert s.on == (None if found is None else times[found])
    assert s.earlier == tuple(times[i] for i in earlier)


def test_minutes_before_and_minutes_late():
    assert [poc_report.before(t, at(2)) for t in (at(3), at(2), at(1.5), None)] == ["60′", "0′", "άργησε 30′", "—"]


def test_each_limit_of_failure_holds_on_its_own():
    lock = replace(TRIAL, big_starts=(at(10), at(20)), high_due=at(19.25))

    def holds(watch: list[poc.Lit], high: list[poc.Lit], verdicts: list[bool | None]) -> tuple[bool, bool, bool]:
        return poc.fails(lock, poc.Result(watch, high, [poc.Judged(on(1, 2), None, v, ()) for v in verdicts], []))

    good = [on(9, 11), on(18, 21)], [on(19, 19.5)]
    assert holds(*good, [False, True]) == (False, False, False)  # half of them is not more than half
    assert holds(*good, [False, True, True]) == (False, False, True)
    assert holds(*good, [False, None, None]) == (False, False, False)
    assert holds(*good, [None]) == (False, False, False)  # none could be judged
    assert holds(good[0], [on(19.5, 21)], []) == (True, False, False)
    assert holds(good[0], [on(18, 19.25)], []) == (True, False, False)  # it went out at that very minute
    assert holds([on(18, 21)], good[1], []) == (False, True, False)


def made_up(tmp_path, rain: dict[str, list[float]]) -> list[str]:
    """Files of the three stations with one rise at 20:30, a list made from them, and a lock for those days."""
    files, config, labels = (tmp_path / name for name in ("files", "config", "labels"))
    n = len(CALM + FLOOD + CALM)
    station_files(files, {s.name: (rain.get(s.name, []) + [0.0] * n)[:n] for s in SETTINGS.stations})
    config.mkdir()
    for name in ("mandra.toml", "mandra_history.toml", "release_gate.toml"):
        shutil.copy(ROOT / "config" / name, config)
    assert main(["--config", str(config), "history", "--files", str(files), "--out", str(labels)]) == 0
    lock = LOCK_FILE.read_text(encoding="utf-8")
    for old, new in (
        ("first_day = 2021-01-01", "first_day = 2030-01-02"),
        ("last_day = 2026-12-22", "last_day = 2030-01-03"),
        ("starts = [2025-12-04T15:15:00, 2025-12-05T00:45:00]", "starts = [2030-01-02T20:30:00]"),
        ("high_not_lit_at = 2025-12-05T00:00:00", "high_not_lit_at = 2030-01-02T19:45:00"),
        *((seal, hashlib.sha256((files / name).read_bytes()).hexdigest()) for name, seal in LOCK.data.items()),
    ):
        assert lock.count(old) == 1
        lock = lock.replace(old, new)
    (config / "mandra_poc.toml").write_text(lock, encoding="utf-8")
    return ["--config", str(config), "poc", "--files", str(files), "--labels", str(labels), "--out", str(tmp_path / "results")]


STORM = [16.0] * 4  # an hour of rain, enough for HIGH with its last quarter


def test_the_command_keeps_its_first_table_and_compares_every_later_one(tmp_path, capsys):
    # one storm that ends an hour and a half before the rise, and another one a day later without any
    command = made_up(tmp_path, {"Ρέμα": [0.0] * 113 + STORM, "Κόμβος": [0.0] * 200 + STORM})
    capsys.readouterr()
    assert main(command) == 0
    printed, kept = capsys.readouterr().out, tmp_path / "results" / "mandra_poc.md"
    first = kept.read_text(encoding="utf-8")
    assert first in printed and "Γράφτηκε για πρώτη φορά" in printed
    for line in (
        "## Το PoC δεν απέτυχε",
        "1. **Δεν ισχύει.** Στις 02/01/2030 19:45 το ΥΨΗΛΟ ήταν αναμμένο από τις 02/01/2030 19:25, από Ρέμα.",
        "2. **Δεν ισχύει.** Στις 02/01/2030 20:30, όταν άρχισε, ήταν αναμμένο το σήμα ΥΨΗΛΟ.",
        "3. **Δεν ισχύει.** Άδικα 1 από τα 2 ΥΨΗΛΟ που κρίθηκαν.",
        "| 1 | 02/01/2030 20:30 | 21:00 | 21:00 | 0,05 | 1,20 | ΥΨΗΛΟ | — | — |",
        "| 1 | ΠΡΟΣΟΧΗ | 02/01/2030 18:55 | Ρέμα | 95′ | 125′ | 125′ | — |",
        "| 1 | ΥΨΗΛΟ | 02/01/2030 19:25 | Ρέμα | 65′ | 95′ | 95′ | — |",
        "| 02/01/2030 19:25–22:00 | Ρέμα | 1,20 | σωστό |",
        "| 03/01/2030 17:10–19:45 | Κόμβος | 0,05 | άδικο |",
        "| ΠΡΟΣΟΧΗ | 2 | 2 |",
    ):
        assert line in first.splitlines(), line
    assert "CC BY-SA 4.0" in first and "112" in first

    assert main(command) == 0
    assert "Ίδιος με τον πίνακα της πρώτης φοράς" in capsys.readouterr().out
    kept.write_text(first.replace("| 65′ |", "| 66′ |"), encoding="utf-8")
    assert main(command) == 1
    printed = capsys.readouterr().out
    assert "ΔΙΑΦΕΡΕΙ" in printed and printed.count("\n-| 1 | ΥΨΗΛΟ") == printed.count("\n+| 1 | ΥΨΗΛΟ") == 1
    assert "| 66′ |" in kept.read_text(encoding="utf-8")


def test_a_missed_flood_counts_as_missed_and_the_table_says_what_was_missing(tmp_path, capsys):
    command = made_up(tmp_path, {"Κόμβος": [0.0] * 200 + STORM})
    capsys.readouterr()
    assert main(command) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "## Το PoC απέτυχε" in lines and "Ισχύουν τα όρια 1, 2 και 3. Φτάνει ένα." in lines
    (one,) = (x for x in lines if x.startswith("1. **Ισχύει.**"))
    assert "χαμένο" in one and "Ρέμα 0, Εκτροπή 0, Κόμβος 0" in one
    assert "| 1 | ΥΨΗΛΟ | δεν άναψε | — | — | — | — | — |" in lines


def test_the_rule_does_not_run_on_other_files_than_the_locked_ones(tmp_path, capsys):
    command = made_up(tmp_path, {"Ρέμα": [0.0] * 113 + STORM})
    capsys.readouterr()
    with (tmp_path / "files" / "openhi" / "8424-rain.csv").open("a", encoding="utf-8") as f:
        f.write("2030-01-05 12:00,1,\n")
    assert main(command) == 1
    printed = capsys.readouterr().out
    assert "openhi/8424-rain.csv" in printed and "δεν έτρεξε" in printed and "ΥΨΗΛΟ" not in printed
    assert not (tmp_path / "results").exists()


FILES = ROOT / "data" / "beyond"
FIRST_TABLE = ROOT / "results" / "mandra_poc.md"


def test_the_first_table_names_its_source_and_says_that_the_rule_failed():
    text = FIRST_TABLE.read_text(encoding="utf-8")
    assert "https://system.openhi.net" in text and "CC BY-SA 4.0" in text
    assert "## Το PoC απέτυχε" in text.splitlines() and "Ισχύει το όριο 1. Φτάνει ένα." in text.splitlines()


@pytest.mark.skipif(not FILES.exists(), reason="τα αρχεία των σταθμών δεν μπαίνουν στο git")
def test_the_first_table_still_comes_out_the_same(capsys):
    assert FIRST_TABLE.exists()  # without it the command would write a new first one
    folders = {"--config": "config", "--files": "data/beyond", "--labels": "labels", "--out": "results"}
    config, *others = ([option, str(ROOT / folder)] for option, folder in folders.items())
    assert main([*config, "poc", *sum(others, [])]) == 0
    assert "Ίδιος με τον πίνακα της πρώτης φοράς" in capsys.readouterr().out


def test_obs_of_the_three_stations_are_long_enough_for_the_rule():
    rain = fell([0.2] * 30, 5) + [(T0 + 4 * HOUR + 3 * MINUTE, 1.0), (T0 + 4 * HOUR + 7 * MINUTE, 1.0)]
    found = poc.observations("Κόμβος", rain, LOCK.sum_below)
    assert all(isinstance(o, Obs) and o.minutes >= 10 for o in found)
    assert sum(o.rain_mm for o in found) == pytest.approx(8.0)
