"""Water on small made-up land, where the answer can be seen by eye."""

import math
import random

import pytest

from rema.basins import OUT, Grid, above, before_they_meet, carve, drain, giandotti, kirpich, measure, outline

STEP = 1 / 3600


def land(*rows: list[float]) -> Grid:
    return Grid(north=38.1, west=23.4, step=STEP, cols=len(rows[0]), heights=[h for row in rows for h in row])


def valley() -> list[list[float]]:
    """A bed that falls 1 m a row to the south, down column 6, between two ridges on columns 3 and 9.

    It starts on row 3. North of that, and beyond the ridges, water runs the other way.
    """
    return [[100 - abs(r - 3) + 5 * min(abs(c - 6), 6 - abs(c - 6)) for c in range(13)] for r in range(15)]


def at(row: int, col: int) -> int:
    return row * 13 + col


def test_a_cell_has_its_true_size_on_the_earth():
    grid = land(*valley())
    lat = math.radians(38.1)
    south = 111132.954 - 559.822 * math.cos(2 * lat) + 1.175 * math.cos(4 * lat)  # metres in a degree, as a series
    east = 111412.84 * math.cos(lat) - 93.5 * math.cos(3 * lat) + 0.118 * math.cos(5 * lat)
    assert grid.size(0) == pytest.approx((south * STEP, east * STEP), abs=0.001)
    assert grid.cell(*grid.point(3, 2)) == at(3, 2)
    with pytest.raises(ValueError, match="έξω από τον χάρτη"):
        grid.cell(38.2, 23.4)


def test_a_road_bank_holds_the_water_until_the_culvert_is_cut():
    rows = valley()
    rows[9] = [200.0] * 13
    grid, outlet, stream = land(*rows), at(11, 6), {at(r, 6) for r in range(4, 9)}
    assert not stream & set(above(drain(grid), outlet))
    dug = carve(grid, [[grid.point(4, 6), grid.point(13, 6)]], 150)
    assert stream | {at(6, 5), at(6, 7)} <= set(above(drain(dug), outlet))


def test_a_line_that_leaves_the_map_is_cut_as_far_as_it_goes():
    grid = land(*valley())
    dug = carve(grid, [[grid.point(4, 9), grid.point(4, 30)]], 2)
    assert [i for i, (was, now) in enumerate(zip(grid.heights, dug.heights)) if now == was - 2] == [at(4, c) for c in (9, 10, 11, 12)]


def test_a_hollow_fills_up_and_spills_over_the_lowest_point_of_its_rim():
    rows = [[9.0] * 5 for _ in range(5)]
    rows[2] = [9, 1, 1, 1, 5]  # a hollow. The way out is to the east
    down = drain(land(*rows))
    assert [down[2 * 5 + c] for c in (1, 2, 3, 4)] == [2 * 5 + 2, 2 * 5 + 3, 2 * 5 + 4, OUT]


@pytest.mark.parametrize("seed", range(5))
def test_all_water_leaves_the_map_and_never_runs_in_circles(seed: int):
    dice = random.Random(seed)
    down = drain(land(*[[float(dice.randint(0, 3)) for _ in range(20)] for _ in range(15)]))  # mostly flats and hollows
    outside = [above(down, i) for i, j in enumerate(down) if j == OUT]
    assert sorted(i for cells in outside for i in cells) == list(range(300))  # every cell once, by one way


def test_the_land_above_an_outlet_is_measured_as_the_radar_saw_it():
    grid, outlet = land(*valley()), at(11, 6)
    found = measure(grid, drain(carve(grid, [[grid.point(4, 6), grid.point(13, 6)]], 30)), outlet)
    south, east = grid.size(7)
    assert found.area_km2 == pytest.approx(len(found.cells) * south * east / 1e6, rel=1e-3)
    assert (found.cells[0], found.path[0]) == (outlet, outlet)
    top = found.path[-1]
    assert found.drop_m == grid.heights[top] - grid.heights[outlet]  # without the 30 m of the ditch
    assert 7 * south < found.length_km * 1000 < 10 * (south + east)
    assert found.path_slope == pytest.approx(found.drop_m / found.length_km / 1000)
    quick, slow = found.hours
    assert 0 < quick < slow


def test_a_basin_that_reaches_the_edge_of_the_map_is_refused():
    grid = land(*[[10.0 - r] * 5 for r in range(6)])
    with pytest.raises(ValueError, match="άκρη του χάρτη"):
        measure(grid, drain(grid), 4 * 5 + 2)


def test_two_streams_are_told_apart_down_to_the_cell_before_they_meet():
    down = [2, 2, 4, 4, 5, OUT, OUT]  # 0 and 1 into 2, 2 and 3 into 4, then 5 and out. 6 goes out alone
    assert before_they_meet(down, 0, 3) == (2, 3)
    assert before_they_meet(down, 3, 0) == (3, 2)
    assert before_they_meet(down, 0, 1) == (0, 1)
    with pytest.raises(ValueError, match="δεν σμίγουν"):
        before_they_meet(down, 0, 6)


def area(ring: list[tuple[float, float]]) -> float:
    """Positive when the ring runs counter-clockwise, in square degrees."""
    return sum(lon * lat2 - lon2 * lat for (lat, lon), (lat2, lon2) in zip(ring, ring[1:])) / 2


def test_the_outline_holds_the_same_land():
    grid = land(*valley())
    cells = above(drain(grid), at(11, 6))
    outer, *holes = outline(grid, cells)
    assert not holes
    assert outer[0] == outer[-1]
    assert area(outer) / STEP**2 == pytest.approx(len(cells))
    assert len(set(outer)) == len(outer) - 1


def test_cells_that_touch_at_a_corner_share_a_ring_and_a_hole_gets_its_own():
    grid = land(*[[0.0] * 6 for _ in range(6)])
    rings = outline(grid, [1 * 6 + 1, 2 * 6 + 2])
    assert [area(r) / STEP**2 for r in rings] == pytest.approx([2])
    around = [r * 6 + c for r in (1, 2, 3) for c in (1, 2, 3) if (r, c) != (2, 2)]
    assert [area(r) / STEP**2 for r in outline(grid, around)] == pytest.approx([9, -1], abs=1e-4)


@pytest.mark.parametrize(
    "area_km2, lowest_m, mean_m, length_km, slope, by_giandotti, by_kirpich",
    [
        (114.8, 47.7, 866.4, 21.6, 0.075, 3.3, 1.9),  # Nedontas
        (123.3, 0.0, 225.6, 29.6, 0.030, 7.4, 3.5),  # Rafina
        (111.5, 0.0, 465.8, 34.0, 0.044, 5.4, 3.3),  # Xerias
    ],
)
def test_the_two_formulas_give_the_published_hours(area_km2, lowest_m, mean_m, length_km, slope, by_giandotti, by_kirpich):
    """Table 1 of https://www.itia.ntua.gr/el/getfile/1639/1/documents/Antoniadi_EXTENDED_ABSTRACT.pdf"""
    assert giandotti(area_km2, length_km, mean_m - lowest_m) == pytest.approx(by_giandotti, abs=0.06)
    assert kirpich(length_km, slope) == pytest.approx(by_kirpich, abs=0.06)
