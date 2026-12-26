import csv
import hashlib
import json
import math
import tomllib
from datetime import date, datetime, timedelta, timezone

import pytest

from rema import evidence, history, history_report
from rema.__main__ import main
from rema.model import from_athens
from rema.sources import openhi
from tests.conftest import ROOT, T0

CONFIG = ["--config", str(ROOT / "config")]
SETTINGS = history.load_settings(ROOT / "config", "mandra")
HOUR, MINUTE = timedelta(hours=1), timedelta(minutes=1)

FLOOD = [0.05, 0.05, 0.3, 0.8, 1.2, 1.1, 0.9, 0.7, 0.6, 0.5, 0.4, 0.3, 0.2, 0.1]
DRY = [0.05] * 40


def water(levels: list[float], minutes: int = 15, start: datetime = T0) -> openhi.Series:
    return [(start + timedelta(minutes=minutes * i), v) for i, v in enumerate(levels)]


def checked(levels: list[float], fault_values: tuple[float, ...] = ()) -> tuple[list[str], list[float]]:
    marks, usable = history.check_stage(water(levels), SETTINGS.stage_checks, fault_values)
    return [m.kind for m in marks], [v for _, v in usable]


def rises(levels: list[float]) -> list[history.Rise]:
    return history.find_rises("Ρέμα", water(levels), SETTINGS.rises)


def test_file_times_are_utc_plus_two_all_year_except_in_the_years_that_kept_summer_time():
    s = openhi.series(["2021-07-01 12:00,0.12,", "2021-12-01 12:00,1,", "2025-07-01 12:00,0,"])
    assert [t.hour for t, _ in s] == [10, 10, 10]
    assert [(t.hour, v) for t, v in openhi.on_summer_time(s, [2021])] == [(9, 0.12), (10, 1.0), (10, 0.0)]


def test_a_broken_sensor_is_marked_and_left_out_but_never_corrected():
    assert checked([0.0, 4.67, 4.67, 0.0], (4.67,)) == (["fault"], [0.0, 0.0])
    assert checked([2.0, 2.1, 0.0, 0.0, 2.9, 3.0]) == (["dropout"], [2.0, 2.1, 2.9, 3.0])
    assert checked([2.0, 1.0, 0.0, 0.0, 0.0, 0.0]) == ([], [2.0, 1.0, 0.0, 0.0, 0.0, 0.0])  # the water left
    assert checked([0.0, 0.5] * 5)[0] == ["noise"]
    assert checked([0.0, 0.5] * 5)[1] == []
    assert checked([0.5] * 100)[0] == ["still"]  # marked, but it may be a pool: it stays in the search
    assert len(checked([0.5] * 100)[1]) == 100


def test_noisy_days_close_to_each_other_are_one_broken_period():
    noisy, calm = [0.0, 0.5] * 48, [0.0] * 96
    marks, usable = history.check_stage(water(noisy + calm * 5 + noisy + calm * 20), SETTINGS.stage_checks, ())
    assert [m.kind for m in marks] == ["noise"]
    assert marks[0].end - marks[0].start >= timedelta(days=7)
    assert all(v == 0.0 for _, v in usable)


def test_a_flood_is_found_with_its_start_and_peak():
    (r,) = rises(DRY + FLOOD + DRY)
    at = {k: (getattr(r, k) - T0) / (15 * MINUTE) for k in ("calm_at", "risen_at", "peak_at")}
    assert at == {"calm_at": 41, "risen_at": 42, "peak_at": 44}
    assert (r.before_m, r.peak_m) == (0.05, 1.2)


@pytest.mark.parametrize(
    "levels",
    [
        [*DRY, 3.0, *DRY],  # one wrong value
        [i * 0.01 for i in range(80)],  # a rise of 0.8 m, but over twenty hours
        [0.05, 0.2, 0.4, 0.4, 0.4, 0.2, 0.05],  # up 0.35 m
        [],
    ],
)
def test_what_is_not_a_big_rise(levels):
    assert rises(levels) == []


def test_a_higher_peak_within_the_window_is_the_same_rise_and_a_later_one_is_new():
    higher = [2 * v for v in FLOOD]
    assert [r.peak_m for r in rises(DRY + FLOOD + higher + DRY)] == [2.4]
    assert [r.peak_m for r in rises(DRY + FLOOD + DRY + higher + DRY)] == [1.2, 2.4]


def test_a_wrong_value_does_not_hide_the_flood_that_follows_it():
    assert [r.peak_m for r in rises([*DRY, 3.0, *DRY[:4], *FLOOD, *DRY])] == [1.2]


def three_stations(rain: dict[str, list[float]], stage: dict[str, list[float]]) -> list[history.Flood]:
    n = max(map(len, stage.values()))
    readings = {
        s.name: history.Readings(
            water(rain.get(s.name, []) + [0.0] * (n - len(rain.get(s.name, [])))), water(stage.get(s.name, [0.0] * n)), []
        )
        for s in SETTINGS.stations
    }
    return history.find_floods(history.check(SETTINGS, readings), SETTINGS)


CALM = [0.05] * 120


def test_rain_can_never_change_the_list():
    stage = {"Εκτροπή": CALM + FLOOD + CALM}
    dry = three_stations({}, stage)
    wet = three_stations({"Εκτροπή": [9.0] * 200, "Κόμβος": [0.0] * 118 + [3.0]}, stage)
    assert [[s.rise for s in f.seen] for f in dry] == [[s.rise for s in f.seen] for f in wet]
    assert [[s.wet for s in f.seen] for f in dry + wet] == [[False, False, False], [False, True, True]]


def test_overlapping_rises_are_one_flood_and_the_biggest_names_it():
    lower = [0.05 + (v - 0.05) / 2 for v in FLOOD]
    (flood,) = three_stations({}, {"Ρέμα": CALM + lower + CALM, "Κόμβος": CALM + FLOOD + CALM})
    assert flood.main.station.name == "Κόμβος"
    assert [bool(s.rise) for s in flood.seen] == [True, False, True]
    assert flood.counts and flood.day == date(2030, 1, 2)


def test_a_day_that_shaped_the_rule_does_not_judge_it():
    start = from_athens("2026-12-22 14:00")
    one = history.Readings(water([0.0] * 254, start=start), water(CALM + FLOOD + CALM, start=start), [])
    (flood,) = history.find_floods(history.check(SETTINGS, {s.name: one for s in SETTINGS.stations}), SETTINGS)
    assert (flood.day, flood.counts) == (date(2026, 12, 23), False)


def test_rain_that_disagrees_with_both_neighbours_is_suspicious():
    def kinds(own: list[float], other: list[float]) -> list[str]:
        rain = {n: water(v, 60) for n, v in (("a", own), ("b", other), ("c", other))}
        return [x.kind for x in history.check_rain("a", rain, SETTINGS.rain_checks)]

    assert kinds([0.0] * 8, [2.0] * 8) == ["weak"]
    assert kinds([0.0] * 8, [1.0] * 8) == []  # too little rain to tell
    assert kinds([0.4] * 8, [2.0] * 8) == ["weak"]  # drop by drop, like a blocked funnel
    assert kinds([0.4] * 12, [1.0] * 12) == []  # light rain everywhere
    assert kinds([0.0] * 7 + [2.0], [2.0] * 8) == ["weak"]  # up to the first strong reading
    assert kinds([2.0] * 8, [2.0] * 8) == []
    assert kinds([3.0] * 8, [0.0] * 8) == ["lone"]


def test_whole_millimetres_do_not_make_a_gauge_look_blocked():
    rain = {s.name: water([0.0 if s.name == "Κόμβος" else 0.4] * 100) for s in SETTINGS.stations}

    def marks(whole: openhi.Series) -> list[str]:
        readings = {n: history.Readings(r, water([0.0] * 100), whole if n == "Κόμβος" else []) for n, r in rain.items()}
        return [x.kind for r in history.check(SETTINGS, readings) for x in r.rain_spans]

    assert marks([]) == ["weak"]
    assert marks(rain["Κόμβος"]) == ["whole"]  # every one of its zeros could be 0.4 mm


def test_time_without_a_reading_counts_every_missing_one():
    s = water([0.0] * 100)
    start, end = s[20][0], s[40][0]
    extra = (s[30][0] + 5 * MINUTE, 0.0)
    for readings, missing in (
        (s, 0),
        (sorted([*s, extra]), 0),
        (s[:25] + s[26:], 1),
        (s[:25] + s[35:], 10),
        (s[30:], 9),  # began late: the first reading holds one step
        (s[:30], 11),  # stopped early
        ([], 20),
    ):
        assert history.unseen(readings, start, end) == missing * 15 * MINUTE


def test_days_with_every_second_reading_missing_are_marked():
    winter = water([0.0] * 96 * 90)
    start, end = from_athens("2030-02-10 00:00"), from_athens("2030-02-15 00:00")
    thin = [r for i, r in enumerate(winter) if not (start < r[0] <= end and i % 2)]
    assert history.sparse_days(winter) == []
    assert history.sparse_days(thin) == [history.Span("sparse", start, end)]
    faster = [r for i, r in enumerate(winter) if r[0] > start or i % 2]  # a station that changed its step for good
    assert history.sparse_days(faster) == []


def test_rain_missing_before_a_flood_is_counted_back_from_its_start():
    stage = water(CALM + FLOOD + CALM)
    start = stage[122][0]  # the first reading clearly above the calm water
    gone = {start - HOUR, start + 15 * MINUTE}  # one before the start and one after it
    rain = [(t, 0.0) for t, _ in stage if not start - 5 * HOUR < t < start - 2 * HOUR and t not in gone]
    readings = {s.name: history.Readings(rain, stage, rain[:8]) for s in SETTINGS.stations}
    records = history.check(SETTINGS, readings)
    (flood,) = history.find_floods(records, SETTINGS)
    assert flood.main.rise and flood.main.rise.risen_at == start
    assert [s.rain_missing for s in flood.seen] == [3 * HOUR] * 3  # 11 readings and 1 more
    whole = [x for x in records[0].rain_spans if x.kind == "whole"]
    assert [(x.start, x.end) for x in whole] == [(rain[0][0], rain[7][0])]


def test_gaps_and_scattered_first_readings():
    tests = [(T0 - timedelta(days=k), 0.0) for k in (30, 20, 10)]
    regular = water([0.0] * 100)
    s = history.regular_part(tests + regular + [(regular[-1][0] + 3 * HOUR, 0.0)], HOUR)
    assert s[0][0] == T0
    assert [(g.start, g.end - g.start) for g in history.gaps(s, HOUR)] == [(regular[-1][0], 3 * HOUR)]
    assert history.steps(s) == {2030: 15}


def test_solar_noon_matches_the_almanac():
    # At Greenwich the sun is highest at about 12:14 on 11 February and 11:44 on 3 November.
    for day, noon in ((datetime(2030, 2, 11), "12:14"), (datetime(2030, 11, 3), "11:44")):
        expected = datetime.fromisoformat(f"{day:%Y-%m-%d} {noon}+00:00")
        assert abs(evidence.solar_noon(day, 0) - expected) < 2 * MINUTE
    assert evidence.solar_noon(T0, 0) - evidence.solar_noon(T0, 15) == HOUR


@pytest.mark.parametrize("ahead", [0, 60])
def test_the_sun_shows_a_clock_that_runs_ahead(ahead):
    solar = []
    for day in range(12):
        noon = evidence.solar_noon(T0 + timedelta(days=day), 23.48)
        for i in range(-20, 21):
            watts = max(0.0, 500 * math.cos(i / 20 * math.pi / 2))
            solar.append((noon + timedelta(minutes=15 * i + ahead), watts))
    assert evidence.clock_ahead(solar, 23.48) == {(2030, "winter"): ahead}


def test_depth_since_the_last_reading_looks_different_from_a_moving_total():
    storm = [0.0, 0.0, 0.0, 6.0, 6.0, 6.0, 6.0, 6.0, 6.0, 0.0, 0.0, 0.0]  # mm in every 5 minutes
    ends = [0, 3, 6, 7, 9, 12]  # a reading every 15 minutes and an extra one 5 minutes after a wet quarter
    depth = [(T0 + 5 * i * MINUTE, sum(storm[a:i])) for a, i in zip([0, *ends], ends)]
    total = [(T0 + 5 * i * MINUTE, sum(storm[max(0, i - 3) : i])) for i in ends]
    m = evidence.rain_meaning(depth)
    assert (m.extras, m.extra_mm / m.quarter_mm, m.after_mm / m.quarter_mm) == (1, 1 / 3, 2 / 3)
    m = evidence.rain_meaning(total)
    assert (m.extras, m.extra_mm / m.quarter_mm, m.after_mm / m.quarter_mm) == (1, 1, 1)
    assert evidence.rain_meaning(water([0.0, 3.0, 0.0, 1.0, 0.0])).lone == 1


def test_short_gaps_show_whether_their_rain_is_kept_for_the_next_reading():
    fell = water([0.0, 1.0, 2.0, 3.0, 4.0, 0.0, 0.0, 5.0, 0.0, 0.0] * 3)
    kept = [(t, mm + (fell[i - 1][1] if i % 10 == 4 else 0)) for i, (t, mm) in enumerate(fell) if i % 10 != 3]
    lost = [r for i, r in enumerate(fell) if i % 10 != 3]
    assert evidence.lost_in_short_gaps(kept, [fell, fell], HOUR) == (3, 0)
    assert evidence.lost_in_short_gaps(lost, [fell, fell], HOUR) == (3, 3)
    assert evidence.lost_in_short_gaps(lost, [lost], HOUR) == (0, 0)  # the other gauge had the same gap
    assert evidence.lost_in_short_gaps(lost, [fell], 20 * MINUTE) == (0, 0)  # longer than we asked for


def test_a_neighbour_with_a_longer_step_is_read_between_its_readings():
    steady, slow = water([1.0] * 60, 5), water([3.0] * 20)
    lost = [r for i, r in enumerate(steady) if i % 6 != 5]
    kept = [(t, 2.0 if i % 6 == 0 and i else mm) for i, (t, mm) in enumerate(steady) if i % 6 != 5]
    assert evidence.lost_in_short_gaps(lost, [slow], HOUR) == (9, 9)
    assert evidence.lost_in_short_gaps(kept, [slow], HOUR) == (9, 0)


def test_the_reading_after_a_wet_gap_tells_whether_its_rain_was_lost():
    rain = [(T0, 0.0), (T0 + 5 * HOUR, 1.0), (T0 + 9 * HOUR, 12.0)]
    gaps = [(T0, T0 + 5 * HOUR), (T0 + 5 * HOUR, T0 + 9 * HOUR)]
    wet, late = water([3.0] * 10, 60), water([0.0] * 6 + [3.0] * 4, 60)
    assert evidence.first_after_gaps(rain, gaps, [wet, wet], 10) == [1.0, 12.0]
    assert evidence.first_after_gaps(rain, gaps, [wet, late], 10) == [12.0]


def drawn(true: openhi.Series) -> openhi.Chart:
    """What the site draws for these readings: equal bins, closed on both sides, 200 at most."""
    at = [int(t.timestamp()) * 10**9 for t, _ in true]
    width, left, bins = (at[-1] - at[0]) // min(200, len(at)), at[0], []
    while left < at[-1]:
        part = [v for a, (_, v) in zip(at, true) if left <= a <= left + width]
        low, high = min(part, default=None), max(part, default=None)
        bins.append({"timestamp": (left + width // 2) // 10**9, "min": low, "max": high, "mean": None})
        left += width
    return openhi.Chart(true[0][0], true[-1][0], bins)


def in_file(true: openhi.Series) -> openhi.Series:
    return [(t, float(math.floor(v + 0.5))) for t, v in true]


DRIZZLE = [0.0, 0.2, 0.4, 0.0, 0.6, 1.4, 0.2, 0.0]


@pytest.mark.parametrize("count", [2, 3, 142, 143, 199, 200])
def test_a_chart_of_200_readings_or_fewer_gives_back_every_decimal(count):
    true = water((DRIZZLE * 25)[:count], 5)
    assert openhi.decimals(in_file(true), [drawn(true)]) == dict(true)


def test_a_long_chart_proves_the_dry_hours_and_a_short_one_fills_in_the_wet():
    true = water([0.0] * 500 + DRIZZLE + [0.0] * 500, 5)
    month, storm = drawn(true), drawn(true[480:520])
    known = openhi.decimals(in_file(true), [month])
    assert set(known.values()) == {0.0} and len(true) - len(known) < 20
    assert not any(v for t, v in true if t in known)
    assert openhi.decimals(in_file(true), [month, storm]) == dict(true)


def test_readings_that_share_a_bin_stay_unknown():
    true = water([0.2, 0.4, 0.2, 0.6, 0.2], 5) + water([0.4, 0.2], 5, T0 + HOUR)
    known = openhi.decimals(in_file(true), [drawn(true)])
    assert 0 < len(known) < len(true) and all(dict(true)[t] == v for t, v in known.items())


def test_a_chart_that_disagrees_with_the_file_beyond_rounding_stops_everything():
    true = water(DRIZZLE * 4, 5)
    other_amount, one_missing = in_file(true), in_file(true)
    other_amount[5] = (other_amount[5][0], 3.0)
    del one_missing[7]
    for file in (other_amount, one_missing):
        with pytest.raises(ValueError):
            openhi.decimals(file, [drawn(true)])


def test_delay_is_known_only_for_readings_we_saw_appear():
    at = [T0 + timedelta(minutes=m) for m in range(0, 60)]
    looks = [(at[10], at[0]), (at[13], at[0]), (at[31], at[15]), (at[34], at[15])]
    assert evidence.publish_delays(looks) == [(-2 * MINUTE, 16 * MINUTE)]


def station_files(files, rain: dict[str, list[float]]) -> None:
    """The files of the three stations, with the rain in whole millimetres as the site gives it."""
    (files / "openhi").mkdir(parents=True)
    for s in SETTINGS.stations:
        for what, values in (("rain", in_file(water(rain[s.name]))), ("stage", water(CALM + FLOOD + CALM)), ("solar", water([0.0] * 254))):
            rows = [f"{(t + openhi.AHEAD):%Y-%m-%d %H:%M},{v}," for t, v in values]
            (files / f"openhi/{s.id}-{what}.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")


def add_chart(files, station: int, true: openhi.Series) -> None:
    """One downloaded chart of these readings, and its line in the log."""
    chart = drawn(true)
    start, end = (f"{t + openhi.AHEAD:%Y-%m-%dT%H:%M}" for t in (chart.start, chart.end))
    name = f"{station}-{start.replace(':', '')}.json"
    (files / name).write_text(json.dumps(chart.bins), encoding="utf-8")
    address = f"https://system.openhi.net/api/stations/{station}/timeseriesgroups/1/timeseries/2/chart/?start_date={start}&end_date={end}"
    with (files / "downloads.csv").open("a", encoding="utf-8") as f:
        f.write(f"{name},2030-01-05T00:00:00Z,{address}\n")


def test_the_command_gives_the_same_answer_twice_and_hides_the_rain_of_the_floods(tmp_path, capsys):
    rain = [9.0] + [0.0] * 118 + [7.77] * 5 + [0.0] * 130  # the largest reading of all is no secret
    fell = {"Ρέμα": rain, "Εκτροπή": [0.0] * 254, "Κόμβος": rain}
    station_files(tmp_path / "files", fell)
    for s in SETTINGS.stations:
        for part in (water(fell[s.name])[:150], water(fell[s.name])[150:]):
            add_chart(tmp_path / "files", s.id, part)
    answers = []
    for run in ("a", "b"):
        assert main([*CONFIG, "history", "--files", str(tmp_path / "files"), "--out", str(tmp_path / run)]) == 0
        printed = capsys.readouterr().out.replace(str((tmp_path / run).as_posix()), "")
        answers.append((printed, *((tmp_path / run / f"mandra_{n}.csv").read_bytes() for n in ("rises", "quality"))))
    assert answers[0] == answers[1]
    printed, rises_csv, _ = answers[0]
    assert "Φουσκώματα: 1" in printed and "7.77" not in printed and b"7.77" not in rises_csv
    assert "7.77" in (tmp_path / "files" / "mandra_rain.csv").read_text(encoding="utf-8")
    rows = list(csv.DictReader(rises_csv.decode().splitlines()))
    assert {(r["rose"], r["calm_utc"], r["highest_m"]) for r in rows} == {("yes", "2030-01-02 18:15", "1.2")}
    assert [(r["rain"], float(r["rain_doubtful_hours"]) > 20) for r in rows] == [("yes", False), ("zeros", True), ("yes", False)]
    assert all(r["source"].startswith("Κέντρο BEYOND") and r["licence"] == "CC BY-SA 4.0" for r in rows)


def test_the_command_takes_the_decimals_from_the_charts_and_says_where_there_are_none(tmp_path, capsys):
    files = tmp_path / "files"
    true = water([0.0] * 60 + [0.2, 0.4, 1.4, 0.6] + [0.0] * 190)
    station_files(files, {s.name: [v for _, v in true] for s in SETTINGS.stations})
    add_chart(files, 8425, true[:150])  # one station only, and not to the end

    assert main([*CONFIG, "history", "--files", str(files), "--out", str(tmp_path)]) == 0
    assert "2030 2 και 2.6" in capsys.readouterr().out
    with (files / "mandra_rain.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert [(r["station"], r["mm"], r["decimals"]) for r in rows] == [
        *(("Ρέμα", mm, "no") for mm in ("1.0", "1.0")),
        *(("Εκτροπή", mm, "yes") for mm in ("0.2", "0.4", "1.4", "0.6")),
        *(("Κόμβος", mm, "no") for mm in ("1.0", "1.0")),
    ]
    assert all("system.openhi.net" in r["source"] and r["licence"] == "CC BY-SA 4.0" for r in rows)
    with (tmp_path / "mandra_quality.csv").open(encoding="utf-8", newline="") as f:
        whole = {r["station"]: r["from_utc"] for r in csv.DictReader(f) if r["kind"] == "whole"}
    assert whole == {"Ρέμα": "2030-01-01 12:00", "Εκτροπή": "2030-01-03 01:30", "Κόμβος": "2030-01-01 12:00"}


def test_a_list_that_is_open_in_another_program_is_explained(tmp_path, capsys, monkeypatch):
    station_files(tmp_path / "files", {s.name: [0.0] * 254 for s in SETTINGS.stations})

    def refuse(path, rows):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(history_report, "write", refuse)
    assert main([*CONFIG, "history", "--files", str(tmp_path / "files"), "--out", str(tmp_path)]) == 1
    assert "mandra_rises.csv" in capsys.readouterr().out.splitlines()[-1]


def test_missing_files_are_explained(tmp_path, capsys):
    assert main([*CONFIG, "history", "--files", str(tmp_path), "--out", str(tmp_path)]) == 1
    assert "Δεν βρέθηκαν αρχεία σταθμών" in capsys.readouterr().out


FILES = ROOT / "data" / "beyond" / "openhi"


@pytest.mark.skipif(not FILES.exists(), reason="τα αρχεία των σταθμών δεν μπαίνουν στο git")
def test_times_and_units_agree_with_what_the_station_page_showed():
    def stage(station: int, since: str) -> dict[str, float]:
        lines = (line for line in (FILES / f"{station}-stage.csv").open(encoding="utf-8") if line.startswith(since))
        return {t.astimezone(timezone(2 * HOUR)).strftime("%H:%M"): v for t, v in openhi.series(lines)}

    storm = stage(8425, "2026-12-23")
    assert (storm["19:50"], storm["20:15"], storm["20:30"], max(storm.values())) == (0.12, 1.20, 1.28, 1.28)
    flood, town = stage(8425, "2025-12-05"), stage(8426, "2025-12-05")
    assert (max(flood, key=flood.__getitem__), max(flood.values())) == ("04:35", 3.53)
    assert (max(town, key=town.__getitem__), max(town.values())) == ("04:55", 2.00)


LOCK = tomllib.loads((ROOT / "config" / "mandra_poc.toml").read_text(encoding="utf-8"))


def test_the_lock_names_exactly_the_floods_above_one_metre():
    big = LOCK["big_rise"]
    with (ROOT / "labels" / "mandra_rises.csv").open(encoding="utf-8", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["counts"] == "yes" and r["station"] == big["station"] and r["rose"] == "yes"]
    starts = [r["risen_utc"] for r in rows if float(r["highest_m"]) > big["above_m"]]
    assert starts == [from_athens(str(t)).strftime("%Y-%m-%d %H:%M") for t in big["starts"]]
    assert len(rows) == len(big["starts"]) + 7
    assert not any(LOCK["first_day"] <= day <= LOCK["last_day"] for day in SETTINGS.built_the_rule)


@pytest.mark.skipif(not FILES.exists(), reason="τα αρχεία των σταθμών δεν μπαίνουν στο git")
def test_the_station_data_are_still_the_ones_we_locked():
    for name, fingerprint in LOCK["data"].items():
        assert hashlib.sha256((FILES.parent / name).read_bytes()).hexdigest() == fingerprint, name


def test_the_shipped_list_names_its_source_in_every_row():
    for name in ("rises", "quality"):
        with (ROOT / "labels" / f"mandra_{name}.csv").open(encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows and all("system.openhi.net" in r["source"] and r["licence"] == "CC BY-SA 4.0" for r in rows)
