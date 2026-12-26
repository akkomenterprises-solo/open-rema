"""The rain-to-flow model against the textbook, the design of the works and the flood of 2017."""

import csv
import tomllib
from datetime import datetime, timedelta, timezone
from itertools import product

import pytest

from rema.model import Level, Obs
from rema.replay import first_reach, replay
from rema.runoff import (
    HOURS,
    STEP_H,
    Stream,
    curve_number,
    even_rain,
    flow,
    load_setup,
    rain_to_fill,
    runoff,
    storm_rain,
    unit_flow,
)
from tests.conftest import ROOT

SETUP = load_setup(ROOT / "config" / "mandra.toml")
SOURES, AIKATERINI = "Σούρες", "Αγία Αικατερίνη"
GUESS = Stream(area_km2=22, holds_m3s=50, travel_h=2, curve_number=80, first_loss=0.2)


def rain_2017(column: str) -> list[float]:
    """Basin average rain by radar, every 10 minutes from 14/11/2017 12:00 UTC.

    Read off Fig. 12 of Varlas et al. 2019, https://www.mdpi.com/2072-4292/11/1/45 (CC BY 4.0),
    good to about 0.3 mm.
    """
    with (ROOT / "tests" / "mandra_2017_rain.csv").open(encoding="utf-8", newline="") as f:
        total = [float(row[column]) for row in csv.DictReader(f)]
    return [after - before for before, after in zip([0.0, *total], total)]


def peaks(rain: list[float], name: str, soil: str) -> tuple[int, int]:
    early, late = SETUP.streams[name]
    return round(max(flow(rain, late, soil))), round(max(flow(rain, early, soil)))


def test_the_ground_takes_what_the_textbook_says():
    assert sum(runoff([25.0] * 4, GUESS, "average")) == pytest.approx(50.5, abs=0.1)  # 100 mm on curve number 80
    assert sum(runoff([12.0], GUESS, "average")) == 0  # the first loss is 12.7 mm
    assert curve_number(50, "dry") == pytest.approx(31, abs=2)  # table values of the method
    assert curve_number(50, "wet") == pytest.approx(70, abs=2)
    with pytest.raises(ValueError):
        curve_number(50, "υγρό")


def test_no_water_is_lost_on_the_way_and_the_peak_is_the_textbook_one():
    rain = [0.0, 20.0, 30.0, 0.0, 15.0]
    out_m3 = sum(flow(rain, GUESS, "wet")) * STEP_H * 3600
    assert out_m3 == pytest.approx(sum(runoff(rain, GUESS, "wet")) * GUESS.area_km2 * 1000)
    to_peak = STEP_H / 2 + 0.6 * GUESS.travel_h
    assert max(unit_flow(GUESS)) == pytest.approx(0.208 * GUESS.area_km2 / to_peak, rel=0.05)


def test_the_made_up_storm_follows_the_rain_curve():
    storm = storm_rain(24, SETUP.curve_scale_h, SETUP.curve_power)
    assert sum(storm) == pytest.approx(1) and sum(even_rain(24)) == pytest.approx(1)
    worst_3_hours = max(sum(storm[i : i + 18]) for i in range(len(storm)))
    depth = [h / (1 + h / 0.124) ** 0.622 for h in (3, 24)]
    assert worst_3_hours == pytest.approx(depth[0] / depth[1])
    assert max(storm) == storm[len(storm) // 2]


def test_rain_to_fill_is_the_least_that_fills():
    shape = even_rain(3)
    mm = rain_to_fill(shape, GUESS, "wet")
    assert max(flow([mm * s for s in shape], GUESS, "wet")) >= GUESS.holds_m3s
    assert max(flow([(mm - 0.2) * s for s in shape], GUESS, "wet")) < GUESS.holds_m3s


@pytest.mark.parametrize("soil", ["dry", "wet"])
def test_no_mix_of_the_ranges_falls_outside_the_limit(soil):
    early, late = SETUP.streams[AIKATERINI]
    limit = SETUP.limit(AIKATERINI, soil, 3)
    mixes = product(*zip(vars(early).values(), vars(late).values()))
    for shape in (even_rain(3), storm_rain(3, SETUP.curve_scale_h, SETUP.curve_power)):
        assert all(limit.low_mm <= rain_to_fill(shape, Stream(*mix), soil) <= limit.high_mm for mix in mixes)


def test_the_limits_in_the_config_come_from_the_model(basin):
    raw = tomllib.loads((ROOT / "config" / "mandra.toml").read_text(encoding="utf-8"))["rules"]["fills_stream"]
    assert raw["hours"] == list(HOURS)
    for soil in ("wet", "dry"):
        for hours, limit in zip(HOURS, raw[f"{soil}_mm"], strict=True):
            streams = [SETUP.limit(name, soil, hours) for name in SETUP.streams]
            assert limit == [min(x.low_mm for x in streams), min(x.high_mm for x in streams)]
    assert [x.mm for x in basin.rules.fills_stream] == [low for low, _ in raw["wet_mm"]]


def test_the_50_year_storm_is_about_what_the_works_were_designed_for():
    """The works were designed for 57 and 91 m3/s. On average soil the model has both inside its range."""
    storm = storm_rain(24, SETUP.curve_scale_h, SETUP.curve_power)
    mm = 24 * 213.4 * (50**0.125 - 0.641) / (1 + 24 / 0.124) ** 0.622  # rain curve of the Mandra gauge
    assert mm == pytest.approx(191, abs=1)
    for name, designed in ((AIKATERINI, 57), (SOURES, 91)):
        least, most = peaks([mm * s for s in storm], name, "average")
        assert least < designed < most


def test_2017_needs_wet_soil_although_the_days_before_were_not_wet():
    """Published peaks: 115 to 224 m3/s for Agia Aikaterini, 115 and 170 for Soures.

    By the rain of the five days before, the soil was about average (Ntigkakis 2018). On average
    soil the model gives Agia Aikaterini less than any published peak.
    """
    rain = rain_2017("agia_aikaterini_total_mm")
    assert sum(rain) == pytest.approx(153)
    assert peaks(rain, AIKATERINI, "dry") == (1, 45)
    assert peaks(rain, AIKATERINI, "average") == (28, 91)
    assert peaks(rain, AIKATERINI, "wet") == (75, 133)
    early, _ = SETUP.streams[AIKATERINI]
    assert max(flow(rain, Stream(early.area_km2, 0, early.travel_h, 100, 0), "average")) < 224  # if all of it ran off
    assert peaks(rain_2017("soures_total_mm"), SOURES, "average") == (65, 149)
    assert peaks(rain_2017("soures_total_mm"), SOURES, "wet") == (137, 204)


def test_a_gauge_inside_the_basin_would_have_lit_high_an_hour_before_the_2017_flood(basin):
    """The water reached the town at 07:00 (NTUA 2018). Gauges outside the basin got 12 to 34 mm."""
    began = datetime(2017, 11, 14, 12, 0, tzinfo=timezone.utc)
    rain = rain_2017("agia_aikaterini_total_mm")
    reports = [Obs("vlychada", began + (i + 1) * timedelta(minutes=10), 10, mm) for i, mm in enumerate(rain)]
    assert max(rain) < basin.rules.high.rain_10min_mm  # the other way to HIGH never opened
    assert first_reach(replay(basin, reports), Level.HIGH) == datetime(2017, 11, 15, 4, 0, tzinfo=timezone.utc)
