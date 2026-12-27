"""Read the 24-hour rain graph from a saved station page of the National Observatory (meteo.gr).

This module does not download anything. The Observatory's terms ask for its consent before
its measurements are republished, so until we have it, a person saves the page in the
browser and the result stays in the git-ignored `private/` folder.

The station pages keep fine detail for 24 hours only. An event not saved by the next day
is lost to us.
"""
from __future__ import annotations

import base64
import html
import re
from datetime import datetime, timedelta, timezone

from ..model import ATHENS, Obs

NUMBER = r"-?\d+(?:\.\d+)?"


def _graphs(page: str) -> list[str]:
    """Every SVG inside the page, plus the page itself in case it is one."""
    inline = re.findall(r"data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)", page)
    return [base64.b64decode(b).decode("utf-8", "replace") for b in inline] + [page]


def _words(svg: str) -> list[str]:
    texts = re.findall(r"<text[^>]*>(.*?)</text>", svg, re.S)
    return [" ".join(html.unescape(re.sub(r"<[^>]+>", " ", t)).split()) for t in texts]


def rain_series(page: str, gauge: str) -> list[Obs]:
    """The rain graph as measurements. Raises if they do not add up to the printed total."""
    for svg in _graphs(page):
        words = _words(svg)
        title = next((w for w in words if re.match(r"Rain \(mm\)", w)), None)
        if title:
            break
    else:
        raise ValueError("Δεν βρέθηκε γράφημα βροχής στη σελίδα.")

    day = re.search(r"\d{4}-\d{2}-\d{2}", title)
    printed = next((re.search(NUMBER, w.split(":")[1]) for w in words if w.startswith("Total rain")), None)
    clock = [w for w in words if re.fullmatch(r"\d{2}:\d{2}", w)]
    area = re.search(rf'<rect[^>]*width="({NUMBER})"[^>]*height="({NUMBER})"[^>]*/>\s*<path', svg)
    line = re.search(r'<path d="M ([^"]+)" stroke-width="2"', svg)
    scale = [float(w) for w in words if re.fullmatch(NUMBER, w)]
    if not (day and printed and clock and area and line and scale):
        raise ValueError("Το γράφημα βροχής έχει άλλη μορφή από αυτή που ξέρουμε.")

    height, top = float(area[2]), max(scale)
    numbers = [float(n) for n in line[1].split()]
    heights = numbers[1::2]
    minutes = round(24 * 60 / (len(heights) - 1))
    end = datetime.fromisoformat(f"{day[0]} {clock[-1]}").replace(tzinfo=ATHENS).astimezone(timezone.utc)

    points = [
        Obs(
            gauge=gauge,
            end=end - timedelta(minutes=minutes * (len(heights) - 1 - i)),
            minutes=minutes,
            # the gauges tip every 0.2 mm, so snap to that and the drawing error disappears
            rain_mm=round(round((height - y) * top / height / 0.2) * 0.2, 1),
        )
        for i, y in enumerate(heights)
    ]
    series = points[1:]  # the first point belongs to the interval before the graph starts

    total = float(printed[0])
    midnight = end.astimezone(ATHENS).replace(hour=0, minute=0)
    # the page counts that first point too, which shows only when it was raining 24 hours ago
    sums = tuple(sum(o.rain_mm for o in s) for s in (points, series, [o for o in series if o.end > midnight]))
    if all(abs(s - total) > 0.3 for s in sums):
        raise ValueError(f"Το γράφημα δίνει {sums[0]:.1f} mm αλλά η σελίδα γράφει {total} mm.")
    return series
