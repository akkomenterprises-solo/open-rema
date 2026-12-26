from dataclasses import replace
from datetime import timedelta

import pytest

from rema.model import Level, Obs, RainOver
from rema.replay import first_reach, replay
from rema.rules import basin_state, ten_minute_rain
from tests.conftest import T0, rain

MIN = timedelta(minutes=1)


def test_both_thresholds_are_needed(basin):
    steady = rain("vlychada", [2.9] * 12)  # 34.8 mm, never 3 mm in ten minutes
    burst = rain("vlychada", [9.0])  # strong, but little water in total
    later = T0 + 125 * MIN
    assert basin_state(basin, steady, later + 10 * MIN).level == Level.NO_SIGNAL
    assert basin_state(basin, burst, T0 + 20 * MIN).level == Level.NO_SIGNAL
    assert basin_state(basin, rain("vlychada", [5.0] * 4), T0 + 50 * MIN).level == Level.WATCH
    assert basin_state(basin, rain("vlychada", [12.0] * 5), T0 + 60 * MIN).level == Level.HIGH


def test_a_report_counts_only_after_it_was_published(basin):
    reports = rain("vlychada", [10.0, 12.0])  # reaches 22 mm in the report ending at T0+20
    assert basin_state(basin, reports, T0 + 29 * MIN).level == Level.NO_SIGNAL
    assert basin_state(basin, reports, T0 + 30 * MIN).level == Level.WATCH
    late = [reports[0], replace(reports[1], received_at=T0 + 75 * MIN)]
    rain_known = [
        s.rain_24h_mm for m in (74, 75) for s in basin_state(basin, late, T0 + m * MIN).gauges if s.gauge.id == "vlychada"
    ]
    assert rain_known == [10.0, 22.0]


def test_first_reach_is_the_moment_we_would_have_warned(basin):
    changes = replay(basin, rain("vlychada", [5.0] * 4 + [12.0] * 4))
    assert first_reach(changes, Level.WATCH) == T0 + 50 * MIN
    assert first_reach(changes, Level.HIGH) == T0 + 70 * MIN  # 44 mm in one hour
    assert first_reach([], Level.HIGH) is None


def test_a_downpour_at_the_end_of_a_wet_day_is_high(basin):
    wet_day = [3.0] * 10 + [0.0] * 48 + [5.0] * 4  # too little for the stream, by any of its limits
    assert first_reach(replay(basin, rain("vlychada", wet_day)), Level.HIGH) is None
    changes = replay(basin, rain("vlychada", [*wet_day, 12.0]))
    assert first_reach(changes, Level.HIGH) == T0 + 640 * MIN  # 62 mm in 24 hours, and 12 in ten minutes


def test_hours_of_rain_without_a_downpour_are_high_too(basin):
    steady = rain("vlychada", [4.0] * 12 + [0.0] * 40)  # 48 mm in two hours, never 10 mm in ten minutes
    assert basin_state(basin, steady, T0 + 120 * MIN).level == Level.WATCH
    state = basin_state(basin, steady, T0 + 130 * MIN)
    assert state.level == Level.HIGH
    assert [s.fills_stream for s in state.gauges if s.fills_stream] == [RainOver(3, 48.0)]
    assert "48 mm σε 3 ώρες" in replay(basin, steady)[2].reasons[0]
    # the water comes after the rain, so HIGH lasts for three hours after the last drop
    assert basin_state(basin, steady, T0 + 290 * MIN).level == Level.HIGH
    assert basin_state(basin, steady, T0 + 300 * MIN).level == Level.NO_SIGNAL


def test_half_hour_gauges_give_a_lower_bound():
    assert ten_minute_rain(Obs("x", T0, 30, 12.6)) == pytest.approx(4.2)
    with pytest.raises(ValueError):
        ten_minute_rain(Obs("x", T0, 5, 1.0))


def test_a_burst_stops_counting_after_the_window(basin):
    reports = rain("vlychada", [12.0] * 5 + [0.0] * 30)
    assert basin_state(basin, reports, T0 + 220 * MIN).level == Level.HIGH
    assert basin_state(basin, reports, T0 + 230 * MIN).level == Level.NO_SIGNAL


def test_silence_in_heavy_rain_is_a_warning_and_dry_silence_is_not(basin):
    wet = rain("palaiokoundoura", [9.6], minutes=30)
    dry = rain("palaiokoundoura", [0.0], minutes=30)
    # last report ended at T0+30; two missed half hours plus the publishing delay
    assert basin_state(basin, wet, T0 + 99 * MIN).level == Level.NO_SIGNAL
    state = basin_state(basin, wet, T0 + 100 * MIN)
    assert state.level == Level.WATCH
    assert "palaiokoundoura" in {g.id for g in state.blind}
    assert basin_state(basin, dry, T0 + 100 * MIN).level == Level.NO_VIEW
    assert basin_state(basin, wet, T0 + timedelta(hours=7)).level == Level.NO_VIEW


def test_no_data_is_never_reported_as_calm(basin):
    assert basin_state(basin, [], T0).level == Level.NO_VIEW
    assert not any("ασφαλ" in level.label.lower() for level in Level)


def test_replay_reports_each_change_once(basin):
    changes = replay(basin, rain("vlychada", [0.0, 5.0, 5.0, 5.0, 6.0, 12.0, 30.0] + [0.0] * 60))
    levels = [c.state.level for c in changes]
    assert levels == [Level.NO_SIGNAL, Level.WATCH, Level.HIGH, Level.NO_SIGNAL, Level.NO_VIEW]
    assert "21 mm" in changes[1].reasons[0]
