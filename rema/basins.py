"""The land whose rain reaches a point on a stream, worked out from elevations.

A radar measured the elevations from space, so they include roofs, trees and road banks, and on them the
water would stop behind the Elefsina-Thiva road. The streams and culverts of OpenStreetMap are cut into
them first. A culvert that is not on that map still holds the water back, and it leaves over the bank.
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from functools import cached_property
from heapq import heappop, heappush
from itertools import count

Point = tuple[float, float]  # latitude, longitude
OUT = -1  # water that leaves the map
SQUASH = 0.00669438  # WGS 84: how far the Earth is from a ball


@dataclass(frozen=True)
class Grid:
    """Heights in metres on a net of points, row after row from the north, each row from the west."""

    north: float  # latitude of the first row
    west: float  # longitude of the first column
    step: float  # degrees from one point to the next, the same both ways
    cols: int
    heights: Sequence[float]

    @property
    def rows(self) -> int:
        return len(self.heights) // self.cols

    def cell(self, lat: float, lon: float) -> int:
        row, col = round((self.north - lat) / self.step), round((lon - self.west) / self.step)
        if not (0 <= row < self.rows and 0 <= col < self.cols):
            raise ValueError(f"έξω από τον χάρτη: {lat}, {lon}")
        return row * self.cols + col

    def point(self, row: float, col: float) -> Point:
        return self.north - row * self.step, self.west + col * self.step

    def size(self, row: int) -> tuple[float, float]:
        """How far apart two points are on this row, in metres to the south and to the east."""
        lat = math.radians(self.north - row * self.step)
        bend = 1 - SQUASH * math.sin(lat) ** 2
        south = 6378137 * (1 - SQUASH) / bend**1.5
        east = 6378137 * math.cos(lat) / math.sqrt(bend)
        return south * math.radians(self.step), east * math.radians(self.step)

    @cached_property
    def _steps(self) -> list[list[tuple[int, int, float]]]:
        ways = [(r, c) for r in (-1, 0, 1) for c in (-1, 0, 1) if r or c]
        sizes = map(self.size, range(self.rows))
        return [[(r, c, math.hypot(r * south, c * east)) for r, c in ways] for south, east in sizes]

    def around(self, i: int) -> list[tuple[int, float]]:
        """The up to eight neighbours of a cell and how far each one is, in metres."""
        row, col = divmod(i, self.cols)
        return [
            (i + r * self.cols + c, far)
            for r, c, far in self._steps[row]
            if 0 <= row + r < self.rows and 0 <= col + c < self.cols
        ]

    def on_edge(self, i: int) -> bool:
        row, col = divmod(i, self.cols)
        return row in (0, self.rows - 1) or col in (0, self.cols - 1)


@dataclass(frozen=True)
class Catchment:
    """The land above an outlet."""

    cells: tuple[int, ...]  # the outlet first
    path: tuple[int, ...]  # the longest way of the water, from the outlet up
    area_km2: float
    length_km: float  # of that way
    drop_m: float  # from its top to the outlet
    mean_height_m: float  # of the land, above the outlet
    land_slope: float  # mean, with roofs and trees in it

    @property
    def path_slope(self) -> float:
        return self.drop_m / (self.length_km * 1000)

    @property
    def hours(self) -> tuple[float, float]:
        """Time of concentration by two formulas, the quick one first.

        It is not one number. The more water runs, the sooner it arrives. In three of the four Greek basins of
        https://www.itia.ntua.gr/en/docinfo/1639/ the slow formula fits 2 mm of runoff and the quick one 20.
        """
        return kirpich(self.length_km, self.path_slope), giandotti(self.area_km2, self.length_km, self.mean_height_m)


def kirpich(length_km: float, slope: float) -> float:
    """Hours for the water to come down the longest way (Kirpich 1940)."""
    return float(0.0195 * (length_km * 1000) ** 0.77 * slope**-0.385 / 60)


def giandotti(area_km2: float, length_km: float, mean_height_m: float) -> float:
    """Hours for the water to come down the longest way (Giandotti 1934)."""
    return (4 * math.sqrt(area_km2) + 1.5 * length_km) / (0.8 * math.sqrt(mean_height_m))


def carve(grid: Grid, lines: Iterable[Sequence[Point]], depth_m: float) -> Grid:
    """The same land with a ditch along every line."""
    dug = set()
    for line in lines:
        for (lat, lon), (lat2, lon2) in zip(line, line[1:]):
            parts = max(1, math.ceil(4 * max(abs(lat2 - lat), abs(lon2 - lon)) / grid.step))
            for k in range(parts + 1):
                with suppress(ValueError):  # a line may leave the map
                    dug.add(grid.cell(lat + (lat2 - lat) * k / parts, lon + (lon2 - lon) * k / parts))
    return replace(grid, heights=[h - depth_m * (i in dug) for i, h in enumerate(grid.heights)])


def drain(grid: Grid) -> list[int]:
    """Where the water of each cell goes next.

    A hollow fills up to the lowest point of its rim and spills over there: water rises from the edge of the
    map inwards (priority flood, Barnes et al. 2014, https://doi.org/10.1016/j.cageo.2013.04.024). On the filled
    land water takes the steepest way down. Where that is flat it goes back the way the flood came, so it
    never runs in circles.
    """
    level = list(grid.heights)
    down: list[int | None] = [None] * len(level)
    flood: list[tuple[float, int, int]] = []
    order = count()  # of two cells as high as each other, the one the water reached first
    for i, height in enumerate(level):
        if grid.on_edge(i):
            down[i] = OUT
            heappush(flood, (height, next(order), i))
    while flood:
        water, _, i = heappop(flood)
        for j, _ in grid.around(i):
            if down[j] is None:
                down[j] = i
                level[j] = max(water, level[j])
                heappush(flood, (level[j], next(order), j))
    for i in range(len(level)):
        if down[i] != OUT:
            slope, j = max(((level[i] - level[j]) / far, j) for j, far in grid.around(i))
            if slope > 0:
                down[i] = j
    return [OUT if j is None else j for j in down]


def above(down: Sequence[int], outlet: int) -> list[int]:
    """Every cell whose water passes the outlet, each one after the cell it flows into."""
    into = defaultdict(list)
    for i, j in enumerate(down):
        into[j].append(i)
    cells = [outlet]
    for i in cells:  # the list grows while we read it
        cells += into[i]
    return cells


def before_they_meet(down: Sequence[int], one: int, other: int) -> tuple[int, int]:
    """The last cell on the way down from each of two points before their water joins."""
    way = [one]
    while down[way[-1]] != OUT:
        way.append(down[way[-1]])
    place = {i: k for k, i in enumerate(way)}
    while down[other] not in place:
        if other == OUT:
            raise ValueError("τα δύο ρέματα δεν σμίγουν μέσα στον χάρτη")
        other = down[other]
    return way[place[down[other]] - 1], other


def measure(land: Grid, down: Sequence[int], outlet: int) -> Catchment:
    """The land above an outlet. `land` is as the radar saw it, before any ditch."""
    cells = above(down, outlet)
    if any(land.on_edge(j) for i in cells for j, _ in land.around(i)):  # water that reaches the edge itself is gone
        raise ValueError("η λεκάνη φτάνει ως την άκρη του χάρτη, άρα μπορεί να λείπει ένα κομμάτι της")
    far = {outlet: 0.0}
    for i in cells[1:]:
        far[i] = far[down[i]] + next(metres for j, metres in land.around(i) if j == down[i])
    path = [max(far, key=lambda i: far[i])]
    while path[-1] != outlet:
        path.append(down[path[-1]])
    heights = land.heights
    return Catchment(
        cells=tuple(cells),
        path=tuple(path[::-1]),
        area_km2=sum(math.prod(land.size(i // land.cols)) for i in cells) / 1e6,
        length_km=far[path[0]] / 1000,
        drop_m=heights[path[0]] - heights[outlet],
        mean_height_m=sum(heights[i] for i in cells) / len(cells) - heights[outlet],
        land_slope=sum(_slope(land, i) for i in cells) / len(cells),
    )


def _slope(land: Grid, i: int) -> float:
    south, east = land.size(i // land.cols)
    h = land.heights
    return math.hypot((h[i + land.cols] - h[i - land.cols]) / (2 * south), (h[i + 1] - h[i - 1]) / (2 * east))


def outline(grid: Grid, cells: Iterable[int]) -> list[list[Point]]:
    """The edge of the land as closed rings, counter-clockwise: the outer one first, then a ring for any hole."""
    land = {divmod(i, grid.cols) for i in cells}
    ways = defaultdict(list)  # from one corner of a cell to the next, with the land on the left
    for r, c in land:
        if (r - 1, c) not in land:
            ways[r, c + 1].append((r, c))
        if (r, c - 1) not in land:
            ways[r, c].append((r + 1, c))
        if (r + 1, c) not in land:
            ways[r + 1, c].append((r + 1, c + 1))
        if (r, c + 1) not in land:
            ways[r + 1, c + 1].append((r, c + 1))
    rings = []
    while ways:
        ring: list[Point] = []
        at, heading = min(ways), (0, 0)
        while at in ways:
            right = at[0] + heading[1], at[1] - heading[0]  # two cells that touch at a corner stay in one ring
            to = right if right in ways[at] else ways[at][0]
            ways[at].remove(to)
            if not ways[at]:
                del ways[at]
            if (to[0] - at[0], to[1] - at[1]) != heading:
                heading = to[0] - at[0], to[1] - at[1]
                ring.append(grid.point(at[0] - 0.5, at[1] - 0.5))
            at = to
        rings.append([*ring, ring[0]])
    return rings
