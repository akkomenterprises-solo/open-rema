"""How much rain fills a stream: a rough rain-to-flow model in 10-minute steps.

The ground holds back part of the rain (SCS curve number). The rest reaches the outlet spread over
a few hours (SCS triangular unit hydrograph). Nobody has measured rain and flow together in the
basins above Mandra, so every input is a range and so is the answer. The ranges, and where each one
comes from, are in config/<basin>.toml.

Left out: mud and branches that choke a culvert, water that travels slowly through the rock, and
storms that hit only a corner of the basin.
"""
from __future__ import annotations

import math
import tomllib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

HOURS = (1, 3, 6, 12, 24)
STEP_H = 1 / 6
ROUND_MM = 5  # the model is not good to a millimetre


@dataclass(frozen=True)
class Stream:
    """One guess about a stream and the basin above it."""

    area_km2: float
    holds_m3s: float  # from this flow on, water may leave the bed
    travel_h: float  # time of concentration: how long water needs from the far end of the basin
    curve_number: float  # on average soil. The higher it is, the more of the rain runs off
    first_loss: float  # lost before anything runs off, as a share of all the ground can hold


@dataclass(frozen=True)
class Limit:
    """Rain that fills a stream: by the guess that needs the least of it, and by the one that needs the most."""

    low_mm: int
    high_mm: int


@dataclass(frozen=True)
class Setup:
    streams: dict[str, tuple[Stream, Stream]]  # the guess that fills early, the guess that fills late
    curve_scale_h: float
    curve_power: float

    def limit(self, name: str, soil: str, hours: int) -> Limit:
        """The two ends for one stream when the rain falls within `hours`, rounded outwards.

        How the rain is spread over the hours matters as much as its total. So the ends come from
        two shapes, the same rain all the time and a storm that peaks in the middle: the low end
        from the one that fills the stream with less rain, the high end from the one that needs more.
        """
        early, late = self.streams[name]
        shapes = (even_rain(hours), storm_rain(hours, self.curve_scale_h, self.curve_power))
        low = min(rain_to_fill(shape, early, soil) for shape in shapes)
        high = max(rain_to_fill(shape, late, soil) for shape in shapes)
        return Limit(math.floor(low / ROUND_MM) * ROUND_MM, math.ceil(high / ROUND_MM) * ROUND_MM)


def load_setup(path: Path) -> Setup:
    """Put every range at the end that fills the stream early, and then at the other end."""
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    ground, curve = raw["runoff"], raw["runoff"]["rain_curve"]
    travel, numbers, losses = ground["travel_hours"], ground["curve_number"], ground["first_loss"]
    return Setup(
        streams={
            s["name"]: (
                Stream(max(s["area_km2"]), min(s["holds_m3s"]), min(travel), max(numbers), min(losses)),
                Stream(min(s["area_km2"]), max(s["holds_m3s"]), max(travel), min(numbers), max(losses)),
            )
            for s in raw["streams"]
        },
        curve_scale_h=curve["scale_hours"],
        curve_power=curve["power"],
    )


def curve_number(average: float, soil: str) -> float:
    """The curve number of the same ground when it is dry or wet (Chow et al. 1988)."""
    if soil == "dry":
        return 4.2 * average / (10 - 0.058 * average)
    if soil == "average":
        return average
    if soil == "wet":
        return 23 * average / (10 + 0.13 * average)
    raise ValueError(f"Άγνωστο έδαφος: {soil!r}")


def runoff(rain_mm: Sequence[float], stream: Stream, soil: str) -> list[float]:
    """How much of each step's rain runs off, in mm."""
    store = 25400 / curve_number(stream.curve_number, soil) - 254
    fallen = gone = 0.0
    out = []
    for mm in rain_mm:
        fallen += mm
        past = fallen - stream.first_loss * store
        total = past * past / (past + store) if past > 0 else 0.0
        out.append(total - gone)
        gone = total
    return out


def unit_flow(stream: Stream) -> list[float]:
    """Mean flow of each step, in m3/s, after 1 mm ran off the whole basin within one step."""
    peak = STEP_H / 2 + 0.6 * stream.travel_h
    end = 2.67 * peak

    def passed(t: float) -> float:
        """Share of the water that has reached the outlet by hour `t`."""
        if t <= peak:
            return t * t / (peak * end)
        return 1 - max(0.0, end - t) ** 2 / (end * (end - peak))

    all_at_once = stream.area_km2 * 1000 / (STEP_H * 3600)
    return [all_at_once * (passed((i + 1) * STEP_H) - passed(i * STEP_H)) for i in range(math.ceil(end / STEP_H))]


def flow(rain_mm: Sequence[float], stream: Stream, soil: str) -> list[float]:
    """Mean flow at the outlet in each step, in m3/s, until the last water has passed."""
    unit = unit_flow(stream)
    out = [0.0] * (len(rain_mm) + len(unit))
    for i, mm in enumerate(runoff(rain_mm, stream, soil)):
        for j, per_mm in enumerate(unit):
            out[i + j] += mm * per_mm
    return out


def even_rain(hours: int) -> list[float]:
    """The same rain in every step, as shares of the total."""
    steps = round(hours / STEP_H)
    return [1 / steps] * steps


def storm_rain(hours: int, scale_h: float, power: float) -> list[float]:
    """A storm that peaks in the middle, as shares of its total.

    Its worst 10 minutes, its worst hour and so on are in the proportions of the local rain curve,
    depth = hours / (1 + hours / scale) ** power.
    """
    ends = [i * STEP_H for i in range(round(hours / STEP_H) + 1)]
    depths = [t / (1 + t / scale_h) ** power for t in ends]
    blocks = [(b - a) / depths[-1] for a, b in zip(depths, depths[1:])]  # strongest first
    return blocks[1::2][::-1] + blocks[::2]


def rain_to_fill(shares: Sequence[float], stream: Stream, soil: str) -> float:
    """The least rain in mm, spread over the steps as `shares` say, that brings the stream to what it holds."""

    def fills(mm: float) -> bool:
        return max(flow([mm * s for s in shares], stream, soil)) >= stream.holds_m3s

    low, high = 0.0, 100.0
    while not fills(high):
        low, high = high, high * 2
    while high - low > 0.1:
        middle = (low + high) / 2
        low, high = (low, middle) if fills(middle) else (middle, high)
    return high
