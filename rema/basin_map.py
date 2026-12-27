"""The two basins above Mandra on a map: how big they are, how fast their water comes, which stations are inside.

Works from two files that a person downloads once. Where from, and where every number comes from, is in
config/<basin>_map.toml. The elevations need rasterio: python -m pip install -e ".[map]"
"""
from __future__ import annotations

import base64
import json
import math
import struct
import textwrap
import tomllib
import zlib
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path
from typing import Any

from .basins import Catchment, Grid, Point, before_they_meet, carve, drain, measure, outline

ELEVATIONS = (
    "produced using Copernicus WorldDEM-30 © DLR e.V. 2010-2014 and © Airbus Defence and Space GmbH 2014-2018 "
    "provided under COPERNICUS by the European Union and ESA; all rights reserved"
)
NO_LIABILITY = (
    "The organisations in charge of the Copernicus programme by law or by delegation do not incur any liability "
    "for any use of the Copernicus WorldDEM-30"
)
STREAMS = "© OpenStreetMap contributors, https://www.openstreetmap.org/copyright"
CARRY_RAIN = {"stream", "river", "drain", "ditch"}  # not "canal": the Mornos canal only passes through


@dataclass(frozen=True)
class Stream:
    name: str
    outlet: Point
    published_km2: tuple[float, ...]  # down to where the two met until 2020
    label: Point  # where the map writes its name


@dataclass(frozen=True)
class Place:
    name: str
    at: Point
    only_village: bool = False  # we know the village, not where in it the station stands
    label: str = "right"  # on which side of the mark the map writes the name


@dataclass(frozen=True)
class Settings:
    heights: str
    openstreetmap: str
    box: tuple[float, float, float, float]  # south, west, north, east
    cut_m: float
    conduit: frozenset[int]  # ways that did not exist before 2020
    streams: tuple[Stream, ...]
    places: tuple[Place, ...]


@dataclass(frozen=True)
class Basins:
    """What came out. Each pair is in the order of the settings."""

    land: Grid
    today: tuple[Catchment, ...]
    together_km2: float  # all that passes below the point where the two meet today
    until_2020: tuple[Catchment, ...]  # down to where they met before the conduit


def load_settings(path: Path) -> Settings:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    south, west, north, east = raw["box"]
    return Settings(
        heights=raw["heights"],
        openstreetmap=raw["openstreetmap"],
        box=(south, west, north, east),
        cut_m=raw["cut_m"],
        conduit=frozenset(raw["conduit"]),
        streams=tuple(
            Stream(s["name"], tuple(s["outlet"]), tuple(s["published_km2"]), tuple(s["label"])) for s in raw["streams"]
        ),
        places=tuple(Place(**(p | {"at": tuple(p["at"])})) for p in raw["places"]),
    )


def load_heights(path: Path, box: tuple[float, float, float, float]) -> Grid:
    import rasterio  # only here: everything else runs without it
    from rasterio.windows import Window

    south, west, north, east = box
    with rasterio.open(path) as tile:
        (top, left), (bottom, right) = tile.index(west, north), tile.index(east, south)
        heights = tile.read(1, window=Window(left, top, right - left + 1, bottom - top + 1))
        lon, lat = tile.xy(top, left)
        return Grid(float(lat), float(lon), tile.res[0], heights.shape[1], heights.ravel().tolist())


def load_openstreetmap(path: Path) -> list[dict[str, Any]]:
    elements: list[dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))["elements"]
    return elements


def lines(osm: Iterable[dict[str, Any]], key: str, kinds: Collection[str]) -> dict[int, list[Point]]:
    """The ways of OpenStreetMap whose `key` is one of `kinds`, by their number."""
    ways = (e for e in osm if e["type"] == "way" and e["tags"].get(key) in kinds)
    return {e["id"]: [(p["lat"], p["lon"]) for p in e["geometry"]] for e in ways}


def work_out(settings: Settings, land: Grid, osm: list[dict[str, Any]]) -> Basins:
    water = lines(osm, "waterway", CARRY_RAIN)
    outlets = [land.cell(*s.outlet) for s in settings.streams]
    down = drain(carve(land, water.values(), settings.cut_m))
    meet_now = down[before_they_meet(down, *outlets)[0]]
    before = drain(carve(land, [line for way, line in water.items() if way not in settings.conduit], settings.cut_m))
    met = before_they_meet(before, *outlets)
    return Basins(
        land=land,
        today=tuple(measure(land, down, i) for i in outlets),
        together_km2=measure(land, down, meet_now).area_km2,
        until_2020=tuple(measure(land, before, i) for i in met),
    )


def num(x: float, digits: int = 1) -> str:
    return f"{x:.{digits}f}".replace(".", ",")


def report(settings: Settings, found: Basins) -> Iterator[str]:
    yield f"{'':17}{'εμβαδόν':>10}{'διαδρομή νερού':>17}{'κλίση της':>12}{'κλίση εδάφους':>16}{'χρόνος συρροής':>17}"
    for stream, c in zip(settings.streams, found.today):
        hours = "–".join(num(h) for h in c.hours)
        yield (
            f"{stream.name:17}{num(c.area_km2) + ' km²':>10}{num(c.length_km) + ' km':>17}{num(100 * c.path_slope) + '%':>12}"
            f"{num(100 * c.land_slope, 0) + '%':>16}{hours + ' ώρες':>17}"
        )
    yield f"Μαζί, κάτω από το σημείο όπου σμίγουν σήμερα: {num(found.together_km2)} km²."
    yield "Σε μεγάλη πλημμύρα το νερό φτάνει πιο γρήγορα, άρα πιο κοντά στον μικρό χρόνο ή και νωρίτερα."
    yield ""
    yield "Ως το παλιό σημείο όπου έσμιγαν, πριν γίνει ο αγωγός το 2020. Ως εκεί μετρούν και οι δημοσιεύσεις:"
    for stream, c in zip(settings.streams, found.until_2020):
        yield f"  {stream.name}: {num(c.area_km2)} km². Δημοσιευμένα: {' και '.join(num(x) for x in stream.published_km2)}."
    yield ""
    for only_village, words in (
        (False, "Οι σταθμοί:"),
        (True, "Για τους υπόλοιπους ξέρουμε μόνο το χωριό ή την πόλη, όχι πού ακριβώς είναι:"),
    ):
        yield words
        for place in settings.places:
            if place.only_village == only_village:
                yield f"  {place.name}: {whereabouts(settings, found, place.at)}"


def whereabouts(settings: Settings, found: Basins, at: Point) -> str:
    """Which basin a point is in, or how far the nearest one is."""
    land = found.land
    south, east = land.size(land.rows // 2)
    row, col = (land.north - at[0]) / land.step, (at[1] - land.west) / land.step
    away = [
        min(math.hypot((i // land.cols - row) * south, (i % land.cols - col) * east) for i in c.cells) for c in found.today
    ]
    nearest = min(range(len(away)), key=away.__getitem__)
    name = settings.streams[nearest].name
    if away[nearest] <= math.hypot(south, east) / 2:
        return f"μέσα στη λεκάνη «{name}»"
    return f"έξω, {num(away[nearest] / 1000)} km από τη λεκάνη «{name}»"


def geojson(settings: Settings, found: Basins) -> str:
    """Each basin, the longest way of its water, and its outlet, for map programs."""

    def feature(kind: str, coordinates: object, **about: object) -> dict[str, Any]:
        return {"type": "Feature", "properties": about, "geometry": {"type": kind, "coordinates": coordinates}}

    def pairs(points: Iterable[Point]) -> list[list[float]]:
        return [[round(lon, 6), round(lat, 6)] for lat, lon in points]

    features = []
    for stream, c in zip(settings.streams, found.today):
        features += [
            feature(
                "Polygon",
                [pairs(ring) for ring in outline(found.land, c.cells)],
                name=stream.name,
                what="basin",
                area_km2=round(c.area_km2, 1),
                land_slope_percent=round(100 * c.land_slope),
                time_of_concentration_hours=[round(h, 1) for h in c.hours],
            ),
            feature(
                "LineString",
                pairs(found.land.point(*divmod(i, found.land.cols)) for i in reversed(c.path)),
                name=stream.name,
                what="longest way of the water",
                length_km=round(c.length_km, 1),
                slope_percent=round(100 * c.path_slope, 1),
            ),
            feature("Point", pairs([stream.outlet])[0], name=stream.name, what="outlet"),
        ]
    terms = {"license": "ODbL-1.0", "attribution": [ELEVATIONS, NO_LIABILITY, STREAMS]}
    return json.dumps({"type": "FeatureCollection", **terms, "features": features}, ensure_ascii=False) + "\n"


WIDTH = 1200
COLOURS = ("#257de0", "#f47230")
STYLE = """
text { font: 15px "Segoe UI", system-ui, sans-serif; fill: #191919; }
.title { font-size: 26px; font-weight: 600; }
.halo { paint-order: stroke; stroke: #fff; stroke-width: 4px; stroke-linejoin: round; }
.name { font-size: 22px; font-weight: 600; }
.town { font-size: 17px; fill: #4a4a4a; }
.small { font-size: 12.5px; fill: #5c5c5c; }
path { fill: none; stroke-linejoin: round; stroke-linecap: round; }
.houses { fill: #5c5c5c; fill-opacity: .22; }
.bank { stroke: #8a8a8a; stroke-width: 4; }
.road { stroke: #fff; stroke-width: 2.6; }
.water { stroke: #0e3d7e; stroke-opacity: .75; }
.main { stroke: #0e3d7e; stroke-width: 3; }
.conduit { stroke: #191919; stroke-width: 4; stroke-dasharray: 8 7; }
.until { stroke: #5c5c5c; stroke-width: 2; stroke-dasharray: 7 6; }
.outlet { fill: none; stroke: #191919; stroke-width: 3; }
.station { fill: #191919; stroke: #fff; }
.village { fill: #fff; stroke: #191919; stroke-width: 1.8; }
.scale { stroke: #191919; stroke-width: 3; stroke-linecap: butt; }
"""
TRIANGLE = 'd="M0,-9l8,14h-16z"'
LEGEND = (
    ('<circle class="outlet" r="9"/>', "έξοδος της λεκάνης, ως εκεί μετρήσαμε"),
    ('<path class="main" d="M-14,0h28"/>', "η μεγαλύτερη διαδρομή του νερού"),
    ('<path class="water" d="M-14,0h28"/>', "ρέματα"),
    (f'<path class="station" {TRIANGLE}/>', "σταθμός που μετρά βροχή και στάθμη"),
    (f'<path class="village" {TRIANGLE}/>', "χωριό ή πόλη με σταθμό, όχι η θέση του"),
    ('<path class="conduit" d="M-14,0h28"/>', "αγωγός, από το 2020"),
    ('<path class="until" d="M-14,0h28"/>', "ως πού έφτανε κάθε λεκάνη πριν από τον αγωγό. Τόσο μετρούν οι δημοσιεύσεις."),
)
SIDES = {"right": (13, 5, "start"), "left": (-13, -5, "end"), "below": (0, 24, "middle")}


def picture(settings: Settings, found: Basins, osm: list[dict[str, Any]]) -> str:
    """The map as one SVG file that opens in any browser."""
    land = found.land
    south, east = land.size(land.rows // 2)
    scale = WIDTH / (land.cols * east)  # pixels in a metre
    height = land.rows * south * scale

    def xy(p: Point) -> tuple[float, float]:
        row, col = (land.north - p[0]) / land.step, (p[1] - land.west) / land.step
        return (col + 0.5) * east * scale, (row + 0.5) * south * scale

    def on_map(x: float, y: float) -> bool:
        return 0 <= x <= WIDTH and 0 <= y <= height

    def path(name: str, ways: Iterable[Sequence[Point]], colour: str = "") -> str:
        spots = [[xy(p) for p in way] for way in ways]
        d = "".join("M" + " ".join(f"{x:.1f},{y:.1f}" for x, y in s) for s in spots if any(on_map(*xy) for xy in s))
        style = f'style="fill:{colour};fill-opacity:.33;stroke:{colour};stroke-width:2.5"' if colour else ""
        return f'<path class="{name}" {style} d="{d}"/>'

    def text(x: float, y: float, words: str, name: str, anchor: str = "start") -> str:
        return f'<text x="{x:.0f}" y="{y:.0f}" class="{name}" text-anchor="{anchor}">{escape(words)}</text>'

    water = lines(osm, "waterway", CARRY_RAIN)
    roads = lines(osm, "highway", {"motorway", "trunk", "primary"}).values()
    hills = base64.b64encode(shade(land)).decode()
    drawn = [
        f'<image width="{WIDTH}" height="{height:.1f}" preserveAspectRatio="none" href="data:image/png;base64,{hills}"/>',
        path("houses", lines(osm, "landuse", {"residential"}).values()),
        *(path("until", outline(land, c.cells)) for c in found.until_2020),
        *(path("basin", outline(land, c.cells), colour) for c, colour in zip(found.today, COLOURS)),
        path("bank", roads),
        path("road", roads),
        path("water", water.values()),
        *(path("main", [[land.point(*divmod(i, land.cols)) for i in c.path]]) for c in found.today),
        path("conduit", [line for way, line in water.items() if way in settings.conduit]),
    ]
    named = {place.name for place in settings.places}
    for e in osm:
        if e["type"] == "node" and e["tags"].get("place") == "town" and e["tags"]["name"] not in named:
            drawn.append(text(*xy((e["lat"], e["lon"])), e["tags"]["name"], "town halo", "middle"))
    for place in settings.places:
        x, y = xy(place.at)
        if on_map(x, y):
            right, lower, anchor = SIDES[place.label]
            kind = "village" if place.only_village else "station"
            drawn.append(f'<path class="{kind}" transform="translate({x:.1f} {y:.1f})" {TRIANGLE}/>')
            drawn.append(text(x + right, y + lower, place.name, "halo", anchor))
    for stream, c in zip(settings.streams, found.today):
        x, y = xy(stream.outlet)
        drawn.append(f'<circle class="outlet" cx="{x:.1f}" cy="{y:.1f}" r="9"/>')
        drawn.append(text(*xy(stream.label), f"{stream.name}, {num(c.area_km2)} km²", "name halo", "middle"))
    drawn.append(f'<path class="scale" d="M20,{height - 20:.0f}h{2000 * scale:.0f}"/>')
    drawn.append(text(20, height - 30, "2 km", "halo"))
    drawn.append(text(WIDTH - 20, 30, "↑ Βορράς", "halo", "end"))

    below = []
    for k, (mark, words) in enumerate(LEGEND):
        x, y = 20 + 400 * (k % 3), height + 30 + 28 * (k // 3)
        below.append(f'<g transform="translate({x} {y - 5:.0f})">{mark}</g>')
        below.append(text(x + 24, y, words, ""))
    credit = (
        f"Υψόμετρα: {ELEVATIONS}. Οι οργανισμοί που έχουν την ευθύνη του προγράμματος Copernicus δεν ευθύνονται για "
        f"καμία χρήση του Copernicus WorldDEM-30. Ρέματα, δρόμοι, πόλεις: {STREAMS}. "
        "Θέσεις σταθμών: Κέντρο BEYOND, Εθνικό Αστεροσκοπείο Αθηνών, https://system.openhi.net, άδεια CC BY-SA 4.0, "
        "ίδια και για τον χάρτη."
    )
    credits = textwrap.wrap(credit, 185)
    below += [text(0, height + 124 + 18 * k, line, "small") for k, line in enumerate(credits)]
    total = 92 + height + 124 + 18 * len(credits)
    top = [
        text(0, 28, "Από πού έρχεται το νερό στη Μάνδρα", "title"),
        text(0, 56, "Η βροχή που πέφτει στο μπλε πάει στις Σούρες, στο πορτοκαλί στην Αγία Αικατερίνη. "
                    "Από το 2020 ένας αγωγός τις ενώνει πριν από την πόλη.", ""),
        text(0, 78, "Δεν είναι χάρτης κινδύνου. Δεν δείχνει ποιοι δρόμοι ή ποια σπίτια πλημμυρίζουν.", ""),
    ]
    return "\n".join([
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="-12 0 {WIDTH + 24} {total:.0f}" role="img">',
        f"<title>Από πού έρχεται το νερό στη Μάνδρα</title><style>{STYLE}</style>",
        f'<clipPath id="map"><rect width="{WIDTH}" height="{height:.1f}"/></clipPath>',
        f'<rect x="-12" width="{WIDTH + 24}" height="{total:.0f}" fill="#fff"/>',
        *top,
        '<g transform="translate(0 92)"><g clip-path="url(#map)">',
        *drawn,
        "</g>",
        *below,
        "</g></svg>\n",
    ])


def shade(land: Grid) -> bytes:
    """The hills in grey, lit from the north-west, as a PNG."""
    grey = bytearray()
    h, cols = land.heights, land.cols
    for row in range(land.rows):
        south, east = land.size(row)
        for col in range(cols):
            up, down = max(row - 1, 0) * cols + col, min(row + 1, land.rows - 1) * cols + col
            left, right = row * cols + max(col - 1, 0), row * cols + min(col + 1, cols - 1)
            falls_south, falls_east = (h[up] - h[down]) / (2 * south), (h[left] - h[right]) / (2 * east)
            light = (1 - falls_south - falls_east) / math.sqrt(1 + falls_south**2 + falls_east**2)
            grey.append(round(min(255, max(120, 225 + 45 * (light - 1)))))
    rows = b"".join(b"\0" + grey[i : i + cols] for i in range(0, len(grey), cols))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    size = struct.pack(">IIBBBBB", cols, land.rows, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", size) + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b"")
