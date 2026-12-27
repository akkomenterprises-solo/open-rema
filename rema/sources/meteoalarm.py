"""Official warnings of the Greek weather service (EMY), as published on MeteoAlarm.

The feed is JSON in the CAP format. One area covers the whole of Attica, so a warning
here never points at one stream.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime

NAME = "meteoalarm_gr"
URL = "https://feeds.meteoalarm.org/api/v1/warnings/feeds-greece"

KINDS = {1: "άνεμος", 2: "χιόνι ή πάγος", 3: "καταιγίδες", 10: "βροχή", 12: "πλημμύρα", 13: "βροχή και πλημμύρα"}
COLOURS = {1: "πράσινη", 2: "κίτρινη", 3: "πορτοκαλί", 4: "κόκκινη"}


@dataclass(frozen=True)
class Warning:
    id: str
    area: str
    kind: str
    level: int
    onset: datetime
    expires: datetime
    sent: datetime
    text: str

    @property
    def colour(self) -> str:
        return COLOURS.get(self.level, str(self.level))


def _value(parameters: list[dict[str, str]], name: str) -> str:
    return next((p["value"] for p in parameters if p["valueName"] == name), "0")


def _number(parameters: list[dict[str, str]], name: str) -> int:
    """'2; Yellow; Moderate' -> 2"""
    return int(_value(parameters, name).split(";")[0])


def parse(body: bytes, area: str) -> list[Warning]:
    """Warnings for one area, in Greek, without the ones a later message replaced or cancelled."""
    alerts = [w["alert"] for w in json.loads(body)["warnings"]]
    replaced = {
        reference.split(",")[1]
        for a in alerts
        for reference in (a.get("references") or "").split()
        if reference.count(",") >= 2
    }
    found = []
    for a in alerts:
        if a["identifier"] in replaced or a["msgType"] == "Cancel":
            continue
        for info in a["info"]:
            codes = {g["value"] for x in info["area"] for g in x["geocode"]}
            if not info["language"].startswith("el") or area not in codes:
                continue
            in_the_feed = _value(info["parameter"], "awareness_type")
            found.append(
                Warning(
                    id=a["identifier"],
                    area=info["area"][0]["areaDesc"],
                    kind=KINDS.get(_number(info["parameter"], "awareness_type"), f"τύπος {in_the_feed}"),
                    level=_number(info["parameter"], "awareness_level"),
                    onset=datetime.fromisoformat(info["onset"]),
                    expires=datetime.fromisoformat(info["expires"]),
                    sent=datetime.fromisoformat(a["sent"]),
                    text=info["description"],
                )
            )
    return sorted(found, key=lambda w: w.onset)


def current(warnings: list[Warning], now: datetime, min_level: int = 2) -> list[Warning]:
    """Yellow or worse, not expired yet."""
    return [w for w in warnings if w.expires > now and w.level >= min_level]


def published_at(body: bytes) -> datetime | None:
    sent = [datetime.fromisoformat(w["alert"]["sent"]) for w in json.loads(body)["warnings"]]
    return max(sent, default=None)
