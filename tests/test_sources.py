import base64
import json
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit

import pytest

from rema.model import ATHENS
from rema.sources import meteoalarm, noa_page, openmeteo


def ensemble(values: dict[str, list[float | None]], start: datetime) -> bytes:
    n = len(next(iter(values.values())))
    times = [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H:%M") for i in range(n)]
    return json.dumps({"generationtime_ms": 1.0, "hourly": {"time": times, **values}}).encode()


def test_a_day_is_an_athens_day_and_hours_end_at_their_timestamp():
    # 1 July is UTC+3: the local day covers timestamps 22:00 (30 June) to 21:00 (1 July) UTC.
    start = datetime(2030, 6, 30, 0, tzinfo=timezone.utc)
    hours = [0.0] * 72
    hours[21] = 100.0  # 21:00 UTC = 24:00 local on 30 June, still the day before
    hours[22] = 7.0  # first hour of 1 July
    hours[45] = 5.0  # last hour of 1 July
    hours[46] = 100.0  # first hour of 2 July
    body = ensemble({"precipitation_a": hours}, start)
    assert openmeteo.daily_totals(body, date(2030, 7, 1)) == [12.0]


@pytest.mark.parametrize(
    "now",
    [
        datetime(2030, 1, 1, 13, tzinfo=timezone.utc),  # winter: the Athens day began at 22:00 UTC the day before
        datetime(2030, 7, 1, 13, tzinfo=timezone.utc),  # summer: it began at 21:00 UTC
        datetime(2030, 1, 1, 22, 30, tzinfo=timezone.utc),  # already the next day in Athens
    ],
)
def test_the_request_covers_the_whole_current_day_in_athens(basin, now):
    asked = {k: int(v[0]) for k, v in parse_qs(urlsplit(openmeteo.url(basin)).query).items() if k.endswith("_days")}
    before = asked.get("past_days", 0)
    # Open-Meteo answers in whole UTC days, starting `past_days` before the current one.
    start = now.replace(hour=0, minute=0) - timedelta(days=before)
    body = ensemble({"precipitation_a": [1.0] * 24 * (before + asked["forecast_days"])}, start)
    assert openmeteo.daily_totals(body, now.astimezone(ATHENS).date()) == [24.0]


def test_scenarios_with_holes_are_left_out():
    start = datetime(2030, 1, 1, 0, tzinfo=timezone.utc)
    full, holed = [1.0] * 72, [1.0] * 72
    holed[30] = None
    body = ensemble({"precipitation_a": full, "precipitation_b": holed}, start)
    assert openmeteo.chance(body, date(2030, 1, 2), 20) == openmeteo.Chance(date(2030, 1, 2), 1, 1)
    assert openmeteo.daily_totals(body, date(2030, 1, 9)) == []


def test_generation_time_is_not_news():
    a = b'{"generationtime_ms": 1.0, "hourly": {}}'
    b = b'{"generationtime_ms": 2.0, "hourly": {}}'
    assert openmeteo.fingerprint(a) == openmeteo.fingerprint(b)


def alert(ident: str, *, area: str = "GR011", kind: str = "Alert", references: str = "", level: int = 2) -> dict:
    info = {
        "language": "el-GR",
        "area": [{"areaDesc": "Αττική", "geocode": [{"value": area, "valueName": "EMMA_ID"}]}],
        "parameter": [
            {"value": "10; Rain", "valueName": "awareness_type"},
            {"value": f"{level}; X; Y", "valueName": "awareness_level"},
        ],
        "onset": "2030-01-01T12:00:00+00:00",
        "expires": "2030-01-01T21:00:00+00:00",
        "description": "δοκιμή",
    }
    english = {**info, "language": "en-GB"}
    return {
        "alert": {
            "identifier": ident,
            "msgType": kind,
            "references": references,
            "sent": "2030-01-01T08:00:00+00:00",
            "info": [english, info],
        }
    }


def test_replaced_and_cancelled_warnings_disappear():
    feed = {
        "warnings": [
            alert("a"),
            alert("b", kind="Update", references="x@y.gr,a,2030-01-01T07:00:00+00:00", level=3),
            alert("c"),
            alert("d", kind="Cancel", references="x@y.gr,c,2030-01-01T07:00:00+00:00"),
            alert("e", area="GR002"),
            alert("f", level=1),
        ]
    }
    warnings = meteoalarm.parse(json.dumps(feed).encode(), "GR011")
    assert [w.id for w in warnings] == ["b", "f"]
    now = datetime(2030, 1, 1, 13, tzinfo=timezone.utc)
    assert [(w.id, w.colour, w.kind) for w in meteoalarm.current(warnings, now)] == [("b", "πορτοκαλί", "βροχή")]
    assert meteoalarm.current(warnings, now + timedelta(hours=9)) == []


def station_page(amounts: list[float], printed: float, top: int = 12) -> str:
    """A made-up page with the structure of a real one: a 24 h rain graph inside an <img>."""
    n = len(amounts)
    points = " ".join(f"{i * 620 / (n - 1):.1f} {215 - mm * 215 / top:.1f}" for i, mm in enumerate(amounts))
    svg = f"""<svg><g><rect x="0px" y="0px" width="620" height="215" fill="none"/>
      <path d="M {points} 620 215 0 215 " stroke="none"/><path d="M {points} " stroke-width="2"/>
      <text>Total rain: {printed}mm</text></g>
      <g><text> <tspan>Rain (mm)</tspan> <tspan>on 2030-01-01</tspan> </text></g>
      <g><text>23:30</text><text>11:30</text><text>23:30</text></g>
      <g><text>0</text><text>{top}</text></g></svg>"""
    other = "<svg><text>Temperature</text></svg>"
    images = "".join(
        f'<img src="data:image/svg+xml;base64,{base64.b64encode(s.encode()).decode()}">' for s in (other, svg)
    )
    return f"<html>{images}</html>"


def test_station_graph_becomes_measurements():
    amounts = [0.0] * 145
    amounts[100], amounts[101] = 9.0, 0.2
    series = noa_page.rain_series(station_page(amounts, 9.2), "vlychada")
    assert (len(series), series[0].minutes) == (144, 10)
    assert [o.rain_mm for o in series if o.rain_mm] == [9.0, 0.2]
    assert series[-1].end == datetime(2030, 1, 1, 21, 30, tzinfo=timezone.utc)


def test_a_graph_that_begins_in_the_rain_adds_up_with_its_first_point():
    # Seen on 25 December 2026 on all four stations: it had been raining 24 hours before.
    amounts = [1.0] + [0.0] * 99 + [2.0] + [0.0] * 44
    series = noa_page.rain_series(station_page(amounts, 3.0), "vlychada")
    assert (len(series), [o.rain_mm for o in series if o.rain_mm]) == (144, [2.0])


def test_a_graph_that_does_not_add_up_is_refused():
    with pytest.raises(ValueError, match="γράφει 50.0 mm"):
        noa_page.rain_series(station_page([0.0] * 100 + [5.0] + [0.0] * 44, 50.0), "vlychada")
    with pytest.raises(ValueError, match="Δεν βρέθηκε"):
        noa_page.rain_series("<html></html>", "vlychada")
