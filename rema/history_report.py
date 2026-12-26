"""What `python -m rema history` prints and writes, worked out again from the downloaded files.

The files were downloaded once and do not change, so the answer is always the same:
    downloads.csv                                    every download: file, time, address
    openhi/<id>-rain.csv, -stage.csv, -solar.csv     the station pages, up to the download
    openhi/delay.csv                                 when we looked, station, its newest reading
    openhi-chart/, openhi-chart-fine/                charts of a month and of a wet stretch
    climpact/<folder>/<slug>_precipitation.csv, ...  an older export of the same stations
"""
from __future__ import annotations

import csv
import json
import re
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime, time, timedelta
from itertools import groupby
from pathlib import Path

from . import evidence, history
from .history import DAY, HOUR, Flood, Readings, Record, RiseRule, Seen, Settings, Span
from .model import ATHENS
from .sources import openhi
from .sources.openhi import Chart, Series

SOURCE = "Κέντρο BEYOND, Εθνικό Αστεροσκοπείο Αθηνών, https://system.openhi.net/stations/{}/"
LICENCE = "CC BY-SA 4.0"
MARKS = {
    "sparse": "λείπει κάθε δεύτερη μέτρηση",
    "weak": "πολύ λιγότερη βροχή από τους άλλους δύο",
    "lone": "βροχή μόνο σε αυτόν",
    "fault": "τιμή βλάβης",
    "dropout": "στεγνή για λίγο μέσα σε νερό",
    "noise": "θόρυβος",
    "still": "ψηλή και ακίνητη",
}
MINUTE = timedelta(minutes=1)
CHART = re.compile(r"/stations/(\d+)/.*/chart/\?start_date=([^&]+)&end_date=([^&]+)$")
Row = dict[str, object]


def read(path: Path) -> Series:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return openhi.series(f)


def read_charts(files: Path) -> dict[int, list[Chart]]:
    """Every chart in the download log, by station. The address says which readings were asked for."""
    charts: dict[int, list[Chart]] = defaultdict(list)
    log = files / "downloads.csv"
    if log.exists():
        with log.open(encoding="utf-8", newline="") as f:
            for name, _, address in csv.reader(f):
                if asked := CHART.search(address):
                    bins = json.loads((files / name).read_text(encoding="utf-8"))
                    charts[int(asked[1])].append(Chart(openhi.moment(asked[2]), openhi.moment(asked[3]), bins))
    return charts


def when(t: datetime) -> str:
    return t.astimezone(ATHENS).strftime("%d/%m/%Y %H:%M")


def period(start: datetime, end: datetime) -> str:
    a, b = start.astimezone(ATHENS), end.astimezone(ATHENS)
    if a < b and a.time() == b.time() == time():  # whole days
        last = b - DAY
        return f"{a:%d/%m/%Y}" + (f" ως {last:%d/%m/%Y}" if last > a else "")
    if a.date() == b.date():
        return when(a) + (f"–{b:%H:%M}" if a < b else "")
    return f"{when(a)} ως {when(b)}"


def by_years(minutes: dict[int, int]) -> str:
    """{2020: 15, 2021: 30, 2022: 15, 2023: 15} -> "15′ το 2020, 30′ το 2021, 15′ το 2022–2023"."""
    parts = []
    for value, group in groupby(sorted(minutes), key=minutes.__getitem__):
        years = list(group)
        parts.append(f"{value}′ το {years[0]}" + (f"–{years[-1]}" if len(years) > 1 else ""))
    return ", ".join(parts)


def series_lines(title: str, unit: str, s: Series, spans: tuple[Span, ...], longest_gap: timedelta) -> Iterator[str]:
    yield f"  {title} από {when(s[0][0])} ως {when(s[-1][0])}, συνήθως κάθε {by_years(history.steps(s))}"
    yield f"    τιμές από {min(v for _, v in s):g} ως {max(v for _, v in s):g} {unit}"
    gaps = [x for x in spans if x.kind == "gap"]
    if gaps:
        longest = max(gaps, key=lambda x: x.end - x.start)
        yield (
            f"    {len(gaps)} κενά πάνω από {longest_gap // MINUTE}′, μαζί "
            f"{sum((x.end - x.start for x in gaps), timedelta()) / DAY:.1f} μέρες. "
            f"Το μεγαλύτερο: {period(longest.start, longest.end)}"
        )
    whole = [x for x in spans if x.kind == "whole"]
    if whole:
        yield f"    μόνο ακέραια mm, χωρίς δεκαδικά: {', '.join(period(x.start, x.end) for x in whole)}"
    for kind, words in MARKS.items():
        marked = [x for x in spans if x.kind == kind]
        days = sum((x.end - x.start for x in marked), timedelta()) / DAY
        if marked:
            total = f", {days:.0f} μέρες" if days >= 1.5 else ""
            yield f"    ύποπτο, {words}{total}: {', '.join(period(x.start, x.end) for x in marked)}"


def evidence_lines(r: Record, raw: dict[str, Series], files: Path) -> Iterator[str]:
    ident = r.station.id
    ahead = evidence.clock_ahead(read(files / f"openhi/{ident}-solar.csv"), r.station.longitude)
    for key, words in (("summer", "καλοκαίρι"), ("winter", "χειμώνα")):
        years = [f"{year} {minutes:+d}′" for (year, season), minutes in ahead.items() if season == key]
        if years:
            yield f"  Ρολόι, πόσο μπροστά από UTC+2 το δείχνει ο ήλιος, {words}: {', '.join(years)}"

    for what, words, pattern in (
        ("rain", "βροχής", "precipitation_data_stations/{}_precipitation.csv"),
        ("stage", "στάθμης", "water_depth_data_stations/{}_waterlevel.csv"),
    ):
        path = files / "climpact" / pattern.format(r.station.slug)
        if path.exists():
            old, new = read(path), dict(raw[what])
            both = [(value, new[t]) for t, value in old if t in new]
            yield (
                f"  Δεύτερη πηγή, ως {when(old[-1][0])}: {len(both)} κοινές μετρήσεις {words}, "
                f"{sum(a != b for a, b in both)} διαφορές"
            )

    path = files / "openhi/delay.csv"
    if path.exists():
        with path.open(encoding="utf-8", newline="") as f:
            looks = [
                (datetime.fromisoformat(looked), datetime.fromisoformat(newest))
                for looked, station, newest in csv.reader(f)
                if station == str(ident) and not newest.startswith("ERROR")
            ]
        ages = evidence.publish_delays(looks)
        if ages:
            yield (
                f"  Καθυστέρηση, {period(looks[0][0], looks[-1][0])}: {len(ages)} νέες μετρήσεις φάνηκαν "
                f"{min(a for a, _ in ages) // MINUTE} ως {max(b for _, b in ages) // MINUTE} λεπτά μετά"
            )


def rounding_lines(rain: Series, known: dict[datetime, float]) -> Iterator[str]:
    """What the whole millimetres of the file hide, year by year."""
    whole: dict[int, float] = defaultdict(float)
    true: dict[int, float] = defaultdict(float)
    for t, mm in rain:
        if t in known:
            whole[(t + openhi.AHEAD).year] += mm
            true[(t + openhi.AHEAD).year] += known[t]
    if any(true.values()):
        years = ", ".join(f"{y} {whole[y]:.0f} και {true[y]:.1f}" for y in sorted(true) if true[y])
        yield f"  Βροχή στο CSV με ακέραια mm και στο γράφημα με δεκαδικά, όπου υπάρχουν: {years}"
        yield f"    μαζί {sum(whole.values()):.0f} και {sum(true.values()):.1f} mm"


def meaning_lines(records: list[Record], others_mm: float, longest_gap: timedelta) -> Iterator[str]:
    found = [evidence.rain_meaning(r.rain) for r in records]
    working = [
        [x for x in r.rain if not any(w.start <= x[0] <= w.end for w in r.rain_spans if w.kind == "weak")] for r in records
    ]
    short = [evidence.lost_in_short_gaps(s, [o for o in working if o is not s], longest_gap) for s in working]
    quarter = sum(m.quarter_mm for m in found)
    after_gaps = [
        f"{r.station.name} {mm:g} mm"
        for r in records
        for mm in evidence.first_after_gaps(
            r.rain,
            [(x.start, x.end) for x in r.rain_spans if x.kind == "gap"],
            [o.rain for o in records if o is not r],
            others_mm,
        )
    ]
    yield "Τι σημαίνει ο αριθμός της βροχής"
    yield (
        f"  Μόνες μετρήσεις από 2 mm και πάνω, ανάμεσα σε δύο μηδενικά: {sum(m.lone for m in found)}. "
        "Σε κινητό άθροισμα δεν θα υπήρχε καμία."
    )
    if quarter:
        yield (
            "  Μετά από τέταρτο με 5 mm και πάνω έρχεται έκτακτη μέτρηση στα 5′ και κανονική στα 15′: "
            f"{sum(m.extras for m in found)} φορές."
        )
        yield (
            f"  Για κάθε mm του τετάρτου έγραψαν {sum(m.extra_mm for m in found) / quarter:.2f} και "
            f"{sum(m.after_mm for m in found) / quarter:.2f}. Σε σταθερή βροχή, ύψος από την προηγούμενη μέτρηση "
            "δίνει 0.33 και 0.67, άθροισμα τετάρτου 1 και 1."
        )
    if any(wet for wet, _ in short):
        each = ", ".join(f"{r.station.name} {lost} από {wet}" for r, (wet, lost) in zip(records, short) if wet)
        yield (
            f"  Κενά ως {longest_gap // MINUTE}′ στα οποία οι άλλοι έγραφαν βροχή: {sum(wet for wet, _ in short)}. "
            f"Χάθηκε, αντί να μπει στην επόμενη μέτρηση, στα {sum(lost for _, lost in short)} ({each})."
        )
    if after_gaps:
        yield (
            f"  Πρώτη μέτρηση μετά από κενό, όπου οι άλλοι δύο έγραψαν από {others_mm:g} mm και πάνω: "
            f"{', '.join(after_gaps)}. Αν η βροχή του κενού δεν χανόταν, θα ήταν μεγάλη."
        )


def rain_words(s: Seen) -> str:
    notes = [
        f"{hours / HOUR:.1f} ώρες {words}"
        for hours, words in ((s.rain_missing, "χωρίς μέτρηση"), (s.rain_doubtful, "ύποπτα λίγη"))
        if hours
    ]
    return f"{s.station.name} {'ναι' if s.wet else 'μόνο μηδενικά'}" + (f" (στο 24ωρο πριν {', '.join(notes)})" if notes else "")


def flood_lines(floods: list[Flood], rule: RiseRule, longest_gap: timedelta) -> Iterator[str]:
    yield f"Φουσκώματα: {len(floods)}"
    yield (
        f"  Μόνο από τη στάθμη: ανέβηκε τουλάχιστον {rule.height_m:g} m πάνω από το χαμηλότερο των {rule.window_hours} "
        f"προηγούμενων ωρών και έμεινε {rule.stay_minutes}′ πάνω από τα μισά."
    )
    yield (
        f"  Βροχή: αν ο σταθμός έγραψε έστω μία σταγόνα από {rule.rain_hours} ώρες πριν ως την κορυφή, "
        "και τι του έλειπε στις 24 ώρες πριν από την αρχή."
    )
    for number, flood in enumerate(floods, 1):
        yield f"\n{number:3}. {flood.day:%d/%m/%Y}" + ("" if flood.counts else ", δεν μετράει: με αυτή φτιάχτηκε ο κανόνας")
        for s in flood.seen:
            if s.rise:
                yield (
                    f"     {s.station.name}: άρχισε {period(s.rise.calm_at, s.rise.risen_at)}, "
                    f"κορυφή {when(s.rise.peak_at)[-5:]}, από {s.rise.before_m:.2f} σε {s.rise.peak_m:.2f} m"
                )
        low = [f"{s.station.name} {s.highest[1]:.2f} m" for s in flood.seen if not s.rise and s.highest]
        if low:
            yield f"     αλλού έφτασε: {', '.join(low)}"
        yield f"     βροχή: {'. '.join(rain_words(s) for s in flood.seen)}"

    judged = [f for f in floods if f.counts]
    yield f"\nΛείπει κάτι στα {len(judged)} που μετράνε;"
    for words, missing in (
        ("ο σταθμός που φούσκωσε έγραφε μόνο μηδενικά βροχής", [f for f in judged if not f.main.wet]),
        ("ο σταθμός που φούσκωσε έγραφε πολύ λιγότερη βροχή από τους άλλους δύο", [f for f in judged if f.main.rain_doubtful]),
        (
            f"ο σταθμός που φούσκωσε έμεινε χωρίς μέτρηση βροχής πάνω από {longest_gap // MINUTE}′ στο 24ωρο πριν",
            [f for f in judged if f.main.rain_missing > longest_gap],
        ),
        ("κανένας σταθμός δεν έγραφε βροχή", [f for f in judged if not any(s.wet for s in f.seen)]),
        ("κενό στη στάθμη όσο ανέβαινε", [f for f in judged if any(s.stage_missing for s in f.seen)]),
    ):
        yield f"  {words}: {len(missing)}" + (f" ({', '.join(f'{f.day:%d/%m/%Y}' for f in missing)})" if missing else "")


def utc(t: datetime | None) -> str:
    return t.strftime("%Y-%m-%d %H:%M") if t else ""


def rise_rows(floods: list[Flood]) -> list[Row]:
    """One row for every station in every flood, also for the stations where the water stayed low."""
    return [
        {
            "flood": number,
            "counts": "yes" if flood.counts else "no",
            "station": s.station.name,
            "rose": "yes" if s.rise else "no",
            "calm_utc": utc(s.rise.calm_at if s.rise else None),
            "risen_utc": utc(s.rise.risen_at if s.rise else None),
            "highest_utc": utc(s.highest[0] if s.highest else None),
            "before_m": s.rise.before_m if s.rise else "",
            "highest_m": s.highest[1] if s.highest else "",
            "rain": "yes" if s.wet else "zeros",
            "rain_missing_hours": round(s.rain_missing / HOUR, 2),
            "rain_doubtful_hours": round(s.rain_doubtful / HOUR, 2),
            "source": SOURCE.format(s.station.id),
            "licence": LICENCE,
        }
        for number, flood in enumerate(floods, 1)
        for s in flood.seen
    ]


def quality_rows(records: list[Record]) -> list[Row]:
    return [
        {
            "station": r.station.name,
            "series": what,
            "kind": x.kind,
            "from_utc": utc(x.start),
            "to_utc": utc(x.end),
            "source": SOURCE.format(r.station.id),
            "licence": LICENCE,
        }
        for r in records
        for what, spans in (("rain", r.rain_spans), ("stage", r.stage_spans))
        for x in spans
    ]


def rain_rows(records: list[Record], readings: dict[str, Readings]) -> list[Row]:
    """Every reading that is not zero. The stations' own data stay out of git, so this file does too."""
    return [
        {
            "station": r.station.name,
            "end_utc": utc(t),
            "mm": mm,
            "decimals": "no" if t in whole else "yes",
            "source": SOURCE.format(r.station.id),
            "licence": LICENCE,
        }
        for r in records
        for whole in [{t for t, _ in readings[r.station.name].whole}]
        for t, mm in r.rain
        if mm > 0
    ]


def write(path: Path, rows: list[Row]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else [], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run(settings: Settings, files: Path, rises_csv: Path, quality_csv: Path, rain_csv: Path) -> Iterator[str]:
    charts = read_charts(files)
    raw = {s.name: {k: read(files / f"openhi/{s.id}-{k}.csv") for k in ("rain", "stage")} for s in settings.stations}
    known = {s.name: openhi.decimals(raw[s.name]["rain"], charts[s.id]) for s in settings.stations}

    def clock_put_right(s: Series) -> Series:
        return openhi.on_summer_time(s, settings.summer_time_years)

    readings = {
        name: Readings(
            rain=clock_put_right([(t, known[name].get(t, mm)) for t, mm in x["rain"]]),
            stage=clock_put_right(x["stage"]),
            whole=clock_put_right([(t, mm) for t, mm in x["rain"] if t not in known[name]]),
        )
        for name, x in raw.items()
    }
    records = history.check(settings, readings)
    floods = history.find_floods(records, settings)

    yield f"Πηγή: {SOURCE.format('')[:-1]}, άδεια {LICENCE}. Ώρες Ελλάδας."
    for r in records:
        yield f"\n{r.station.name}, {r.station.place} (σταθμός {r.station.id})"
        yield from series_lines("Βροχή", "mm", r.rain, r.rain_spans, settings.longest_gap)
        yield from series_lines("Στάθμη", "m", r.stage, r.stage_spans, settings.longest_gap)
        early = len(raw[r.station.name]["rain"]) - len(r.rain)
        if early:
            yield f"  Πριν από αυτό υπάρχουν {early} σκόρπιες μετρήσεις, που δεν μετράνε"
        judging = [x for x in raw[r.station.name]["rain"] if x[0].astimezone(ATHENS).date() not in settings.built_the_rule]
        yield from rounding_lines(judging, known[r.station.name])
        yield from evidence_lines(r, raw[r.station.name], files)
    yield ""
    yield from meaning_lines(records, settings.rain_checks.weak_others_mm, settings.longest_gap)
    yield ""
    yield from flood_lines(floods, settings.rises, settings.longest_gap)

    write(rises_csv, rise_rows(floods))
    write(quality_csv, quality_rows(records))
    write(rain_csv, rain_rows(records, readings))
    yield f"\nΓράφτηκαν, με ώρες UTC: {rises_csv.as_posix()} και {quality_csv.as_posix()}"
    yield f"Κάθε μέτρηση με βροχή, με πηγή και άδεια, έξω από το git: {rain_csv.as_posix()}"
