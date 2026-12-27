"""The map of the two basins, on a small made-up valley and on the real files where they exist."""

import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from typing import Any

import pytest

from rema.__main__ import main
from rema.basin_map import (
    ELEVATIONS,
    NO_LIABILITY,
    STREAMS,
    Place,
    Settings,
    Stream,
    geojson,
    load_heights,
    load_openstreetmap,
    load_settings,
    picture,
    report,
    whereabouts,
    work_out,
)
from tests.conftest import ROOT
from tests.test_basins import land

CONDUIT, CANAL = 3, 4


def two_valleys() -> list[list[float]]:
    """Land that falls 2 m a row to the south, with a bed on column 8 and one on column 20 that turns to meet it.

    They meet on row 24. Around them a low ridge keeps their water away from the edge of the map.
    """
    beds = [(8, 20 if r <= 14 else max(8, 20 - 1.2 * (r - 14))) for r in range(30)]
    return [
        [200 - 2 * abs(r - 3) + min(abs(c - one), abs(c - other), 3 * c, 3 * (29 - c)) for c in range(30)]
        for r, (one, other) in enumerate(beds)
    ]


LAND = land(*two_valleys())


def way(number: int, start: tuple[int, int], end: tuple[int, int], **tags: str) -> dict[str, Any]:
    points = [LAND.point(*start), LAND.point(*end)]
    return {"type": "way", "id": number, "tags": tags, "geometry": [{"lat": lat, "lon": lon} for lat, lon in points]}


OSM = [
    way(1, (5, 8), (28, 8), waterway="stream"),
    way(2, (5, 20), (14, 20), waterway="stream"),
    way(CONDUIT, (14, 20), (17, 8), waterway="drain"),  # takes the second stream to the first on row 17
    way(CANAL, (6, 2), (20, 27), waterway="canal"),
    way(5, (22, 1), (22, 28), highway="primary"),
    {"type": "node", "lat": LAND.point(26, 12)[0], "lon": LAND.point(26, 12)[1], "tags": {"place": "town", "name": "Κάτω & Πάνω"}},
]
SETTINGS = Settings(
    heights="",
    openstreetmap="",
    box=(0, 0, 0, 0),
    cut_m=20,
    conduit=frozenset({CONDUIT}),
    streams=(
        Stream("Πρώτο", LAND.point(16, 8), (1.5, 2.0), LAND.point(8, 6)),
        Stream("Δεύτερο", LAND.point(14, 20), (1.0,), LAND.point(8, 22)),
    ),
    places=(Place("Σταθμός", LAND.point(9, 8)), Place("Χωριό", LAND.point(27, 8), only_village=True)),
)
FOUND = work_out(SETTINGS, LAND, OSM)


def test_each_basin_is_measured_to_its_outlet_and_to_where_the_two_met_before_the_conduit():
    first, second = FOUND.today
    assert (first.cells[0], second.cells[0]) == (16 * 30 + 8, 14 * 30 + 20)
    old_first, old_second = FOUND.until_2020
    assert 22 <= old_first.cells[0] // 30 <= 25
    for now, before in zip(FOUND.today, FOUND.until_2020):
        assert set(now.path) < set(before.cells) and now.area_km2 < before.area_km2
    assert not set(old_first.cells) & set(old_second.cells)
    apart = first.area_km2 + second.area_km2
    assert apart < FOUND.together_km2 < 1.5 * apart


def test_a_canal_that_only_passes_through_takes_no_rain():
    assert work_out(SETTINGS, LAND, [e for e in OSM if e.get("id") != CANAL]) == FOUND


def test_a_station_is_inside_a_basin_or_so_far_from_the_nearest():
    assert whereabouts(SETTINGS, FOUND, LAND.point(9, 20)) == "μέσα στη λεκάνη «Δεύτερο»"
    assert whereabouts(SETTINGS, FOUND, LAND.point(116, 8)) == "έξω, 3,1 km από τη λεκάνη «Πρώτο»"  # off the map
    said = "\n".join(report(SETTINGS, FOUND))
    assert "  Σταθμός: μέσα στη λεκάνη «Πρώτο»" in said
    assert "Δημοσιευμένα: 1,5 και 2,0." in said


def test_the_picture_opens_names_its_sources_and_is_no_danger_map():
    drawing = ET.fromstring(picture(SETTINGS, FOUND, OSM))
    words = " ".join(e.text or "" for e in drawing.iter("{http://www.w3.org/2000/svg}text"))
    for expected in (ELEVATIONS, STREAMS, "δεν ευθύνονται", "Δεν είναι χάρτης κινδύνου", "Κάτω & Πάνω", "Χωριό"):
        assert expected in words


def test_the_shapes_are_closed_and_carry_their_terms():
    shapes = json.loads(geojson(SETTINGS, FOUND))
    assert shapes["license"] == "ODbL-1.0"
    assert shapes["attribution"] == [ELEVATIONS, NO_LIABILITY, STREAMS]
    kinds = [f["geometry"]["type"] for f in shapes["features"]]
    assert kinds == ["Polygon", "LineString", "Point"] * 2
    for f in shapes["features"][::3]:
        assert all(ring[0] == ring[-1] for ring in f["geometry"]["coordinates"])


def test_without_the_files_or_the_library_it_says_what_to_do(tmp_path, monkeypatch, capsys):
    command = ["--config", str(ROOT / "config"), "basins", "--files", str(tmp_path), "--out", str(tmp_path / "out")]
    assert main(command) == 1
    assert "openstreetmap_mandra.json" in capsys.readouterr().out
    real = load_settings(ROOT / "config" / "mandra_map.toml")
    for name in (real.heights, real.openstreetmap):
        (tmp_path / name).write_bytes(b"")
    monkeypatch.setitem(sys.modules, "rasterio", None)
    assert main(command) == 1
    assert 'pip install -e ".[map]"' in capsys.readouterr().out
    assert not (tmp_path / "out").exists()


REAL = load_settings(ROOT / "config" / "mandra_map.toml")
FILES = ROOT / "data" / "map"


@pytest.mark.skipif(
    not (FILES / REAL.heights).exists() or importlib.util.find_spec("rasterio") is None,
    reason="τα υψόμετρα δεν έχουν κατέβει, ή λείπει το rasterio",
)
def test_the_real_basins_are_near_the_published_ones():
    osm = load_openstreetmap(FILES / REAL.openstreetmap)
    found = work_out(REAL, load_heights(FILES / REAL.heights, REAL.box), osm)
    assert [c.area_km2 for c in found.today] == pytest.approx([18.7, 18.8], abs=0.1)
    for stream, c in zip(REAL.streams, found.until_2020):
        assert min(abs(c.area_km2 / said - 1) for said in stream.published_km2) < 0.07
    quick, slow = found.today[1].hours
    assert quick < 2 < slow  # Tsakiris gives 2 hours for Agia Aikaterini, in Antoniadis 2020
    inside = ["μέσα" in whereabouts(REAL, found, p.at) for p in REAL.places]
    assert inside == [True, True, False, False, False, False, False]
    kept = ROOT / "results" / "mandra_basins"
    assert kept.with_suffix(".geojson").read_text(encoding="utf-8") == geojson(REAL, found)
    assert kept.with_suffix(".svg").read_text(encoding="utf-8") == picture(REAL, found, osm)
