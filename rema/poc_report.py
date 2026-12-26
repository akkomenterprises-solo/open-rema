"""The table that `python -m rema poc` prints, worked out from the files that the lock names.

It is written once. Later runs are compared with it and never replace it.
"""
from __future__ import annotations

import csv
import hashlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import history, poc
from .history import DAY, HOUR, Settings
from .history_report import LICENCE, MARKS, SOURCE, period, read, when
from .model import ATHENS, Level
from .poc import MINUTE, Judged, Lit, Lock, Past, Result, Rise, Stage
from .rules import GaugeState
from .sources import openhi
from .sources.openhi import Series

NONE = "—"


def not_as_locked(lock: Lock, files: Path) -> list[str]:
    """The files that are missing, or are no longer the ones we locked."""
    paths = {name: files / name for name in lock.data}
    return [
        name
        for name, path in paths.items()
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != lock.data[name]
    ]


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


def station_series(path: Path, settings: Settings) -> Series:
    return history.regular_part(openhi.on_summer_time(read(path), settings.summer_time_years), settings.longest_gap)


def read_rain(files: Path, wet_csv: Path, settings: Settings) -> dict[str, Series]:
    """Times and dry readings from the files of the stations, wet readings with their decimals from the list."""
    wet: dict[str, dict[datetime, float]] = defaultdict(dict)
    with wet_csv.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            wet[row["station"]][utc(row["end_utc"])] = float(row["mm"])
    out = {}
    for s in settings.stations:
        whole, known = station_series(files / f"openhi/{s.id}-rain.csv", settings), wet[s.name]
        if known.keys() - {t for t, _ in whole} or any(mm and t not in known for t, mm in whole):
            raise ValueError(f"{s.name}: the list of wet readings does not fit the file of the station")
        out[s.name] = [(t, known.get(t, 0.0)) for t, _ in whole]
    return out


def read_stage(files: Path, settings: Settings, lock: Lock) -> Stage:
    station = next(s for s in settings.stations if s.name == lock.judge)
    every = station_series(files / f"openhi/{station.id}-stage.csv", settings)
    marks, good = history.check_stage(every, settings.stage_checks, station.fault_stage_m)
    return Stage(good, poc.no_water(every, marks, settings.longest_gap, lock))


def read_rises(rises_csv: Path, stage: Stage, lock: Lock) -> list[Rise]:
    """The rises of the list that count, at the station that judges. The big ones must be those of the lock."""
    floods: dict[int, dict[str, dict[str, str]]] = defaultdict(dict)
    with rises_csv.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row["counts"] == "yes":
                floods[int(row["flood"])][row["station"]] = row
    rises = []
    for number, rows in floods.items():
        own = rows[lock.judge]
        start, peak = utc(own["risen_utc"]), utc(own["highest_utc"])
        rises.append(
            Rise(
                number=number,
                start=start,
                peak=peak,
                before_m=float(own["before_m"]),
                peak_m=float(own["highest_m"]),
                above=next((t for t, v in openhi.between(stage.good, start, peak) if v > lock.big_m), None),
                missing={name: float(row["rain_missing_hours"]) for name, row in rows.items()},
                doubtful={name: float(row["rain_doubtful_hours"]) for name, row in rows.items()},
            )
        )
    if tuple(r.start for r in rises if r.above) != lock.big_starts:
        raise ValueError("the big rises of the list are not those of the lock")
    return rises


def comma(x: float, digits: int | None = None) -> str:
    return (f"{x:g}" if digits is None else f"{x:.{digits}f}").replace(".", ",")


def grid(head: Iterable[str], rows: Iterable[Iterable[str]]) -> Iterator[str]:
    head = list(head)
    for cells in (head, ["---"] * len(head), *rows):
        yield f"| {' | '.join(cells)} |"


def names(by: Iterable[GaugeState], lock: Lock) -> str:
    quiet = " (σίγησε μέσα σε δυνατή βροχή)"
    return ", ".join(s.gauge.name + (quiet if poc.from_silence(s, lock.basin.rules) else "") for s in by)


def before(moment: datetime | None, lit: datetime) -> str:
    if moment is None:
        return NONE
    minutes = (moment - lit) // MINUTE
    return f"{minutes}′" if minutes >= 0 else f"άργησε {-minutes}′"


def both(words: Iterable[str]) -> str:
    *most, last = words
    return f"{', '.join(most)} και {last}" if most else last


def lasted(x: Lit) -> str:
    return period(x.start, x.end) if x.end else f"{when(x.start)}, ως το τέλος"


def hours(by_station: dict[str, float], lock: Lock) -> str:
    return ", ".join(f"{name} {comma(by_station[name])}" for name in lock.basin.gauges)


def limit_lines(lock: Lock, result: Result, rises: list[Rise]) -> Iterator[str]:
    """The three limits of failure, each with what happened."""
    holds = poc.fails(lock, result)
    failed = [str(i) for i, x in enumerate(holds, 1) if x]
    yield f"## Το PoC {'απέτυχε' if failed else 'δεν απέτυχε'}"
    yield ""
    which = "Ισχύει το όριο" if len(failed) == 1 else "Ισχύουν τα όρια"
    yield f"{which} {both(failed)}. Φτάνει ένα." if failed else "Δεν ισχύει κανένα από τα τρία όρια αποτυχίας."
    yield ""

    lost = "Μετράει ως χαμένο. Ώρες χωρίς μέτρηση βροχής στο 24ωρο πριν: {}. Αν με αυτή τη βροχή θα είχε ανάψει, δεν το ξέρουμε."
    due = next(r for r in rises if r.start >= lock.high_due)
    on = next((x for x in result.high if poc.is_on([x], lock.high_due)), None)
    words = f"Στις {when(lock.high_due)} το ΥΨΗΛΟ " + (
        f"ήταν αναμμένο από τις {when(on.start)}, από {names(on.by, lock)}."
        if on
        else f"δεν ήταν αναμμένο. {lost.format(hours(due.missing, lock))}"
    )
    yield f"1. **{'Ισχύει' if holds[0] else 'Δεν ισχύει'}.** {words}"

    said = []
    for r in (r for r in rises if r.start in lock.big_starts):
        level = next((x for x, lit in ((Level.HIGH, result.high), (Level.WATCH, result.watch)) if poc.is_on(lit, r.start)), None)
        said.append(
            f"Στις {when(r.start)}, όταν άρχισε, "
            + (f"ήταν αναμμένο το σήμα {level.label}." if level else f"δεν ήταν αναμμένο τίποτα. {lost.format(hours(r.missing, lock))}")
        )
    yield f"2. **{'Ισχύει' if holds[1] else 'Δεν ισχύει'}.** {' '.join(said)}"

    counted = [j.false for j in result.judged if j.false is not None]
    words = f"Άδικα {sum(counted)} από τα {len(counted)} ΥΨΗΛΟ που κρίθηκαν." if counted else "Δεν κρίθηκε κανένα ΥΨΗΛΟ."
    left = len(result.judged) - len(counted)
    yield f"3. **{'Ισχύει' if holds[2] else 'Δεν ισχύει'}.** {words}" + (f" Άλλα {left} δεν μπορούσαν να κριθούν." if left else "")


def rise_lines(lock: Lock, past: Past, rises: list[Rise]) -> Iterator[str]:
    big = both(str(r.number) for r in rises if r.start in lock.big_starts)
    yield f"## Τα {len(rises)} φουσκώματα"
    yield ""
    yield (
        f"Στάθμη στον σταθμό {lock.judge}. Τον κανόνα τον κρίνουν μόνο τα {big}. "
        "Οι ώρες χωρίς βροχή είναι από το 24ωρο πριν από την αρχή."
    )
    yield ""
    yield from grid(
        ("", "Άρχισε", "Πέρασε το 1 m", "Κορυφή", "Στάθμη πριν, m", "Ύψος, m", "Σήμα στην αρχή", "Ώρες χωρίς μέτρηση βροχής", "Ώρες με ύποπτα λίγη"),
        (
            (
                str(r.number),
                when(r.start),
                when(r.above)[-5:] if r.above else NONE,
                when(r.peak)[-5:],
                comma(r.before_m, 2),
                comma(r.peak_m, 2),
                past.state(r.start).level.label,
                hours(r.missing, lock) if any(r.missing.values()) else NONE,
                hours(r.doubtful, lock) if any(r.doubtful.values()) else NONE,
            )
            for r in rises
        ),
    )


def signal_lines(lock: Lock, result: Result, rises: list[Rise]) -> Iterator[str]:
    yield "## Πότε άναψε"
    yield ""
    yield (
        "Μετράει το άναμμα που έμεινε ως την αρχή της ανόδου. Αν δεν υπήρχε, το πρώτο ως την κορυφή. "
        "Δίπλα γράφεται ό,τι είχε ανάψει και σβήσει στις 24 ώρες πριν από την αρχή."
    )
    yield ""
    rows = []
    for r in rises:
        for level, times in ((Level.WATCH, result.watch), (Level.HIGH, result.high)):
            s = poc.signal(times, r)
            earlier = "; ".join(f"{lasted(x)}, {names(x.by, lock)}" for x in s.earlier) or NONE
            found = "δεν άναψε", NONE, NONE, NONE, NONE
            if s.on:
                at = s.on.start
                found = when(at), names(s.on.by, lock), before(r.start, at), before(r.above, at), before(r.peak, at)
            rows.append((str(r.number), level.label, *found, earlier))
    head = ("", "Σήμα", "Άναψε", "Από", "Πριν από την αρχή", "Πριν από το 1 m", "Πριν από την κορυφή", "Είχε ανάψει και σβήσει")
    yield from grid(head, rows)


def why(j: Judged) -> str:
    if j.high.end is None:
        return "ήταν αναμμένο όταν τελείωσε η περίοδος"
    return "στάθμη: " + ", ".join(f"{MARKS.get(s.kind, 'κενό')} {period(s.start, s.end)}" for s in j.broken)


def high_lines(lock: Lock, result: Result) -> Iterator[str]:
    counted, left = ([j for j in result.judged if (j.false is None) == skipped] for skipped in (False, True))
    head = ("Αναμμένο", "Από", "Ψηλότερη στάθμη, m")

    def row(j: Judged, last: str) -> tuple[str, ...]:
        return lasted(j.high), names(j.high.by, lock), comma(j.highest[1], 2) if j.highest else NONE, last

    yield f"## Κάθε ΥΨΗΛΟ που κρίθηκε: {len(counted)}"
    yield ""
    yield (
        f"Άδικο είναι όταν η στάθμη στον σταθμό {lock.judge} δεν πέρασε το {comma(lock.big_m)} m ούτε όσο ήταν αναμμένο "
        f"ούτε στις {lock.after // HOUR} ώρες αφού έσβησε. Δύο με λιγότερο από {lock.join // HOUR} ώρες ανάμεσά τους είναι ένα."
    )
    if counted:
        yield ""
        yield from grid((*head, "Κρίση"), (row(j, "άδικο" if j.false else "σωστό") for j in counted))
    yield ""
    yield f"## ΥΨΗΛΟ που δεν κρίθηκαν: {len(left)}"
    if left:
        yield ""
        yield from grid((*head, "Γιατί"), (row(j, why(j)) for j in left))


def watch_lines(lock: Lock, result: Result) -> Iterator[str]:
    def by_year(times: Iterable[Lit]) -> list[str]:
        found = Counter(x.start.astimezone(ATHENS).year for x in times)
        return [str(found[year]) for year in years]

    years = range(lock.first_look.astimezone(ATHENS).year, lock.last_look.astimezone(ATHENS).year + 1)
    days = (lock.last_look + lock.look_every - lock.first_look) / DAY
    yield "## Πόσες ΠΡΟΣΟΧΗ τον χρόνο"
    yield ""
    yield (
        f"Κατά μέσο όρο {comma(len(result.watches) / days * 365.25, 1)}. Μετράει και όποια έγινε ΥΨΗΛΟ. "
        f"Δύο με λιγότερο από {lock.join // HOUR} ώρες ανάμεσά τους είναι μία."
    )
    yield ""
    yield from grid(
        ("", *map(str, years), "Μαζί"),
        (
            ("ΠΡΟΣΟΧΗ", *by_year(result.watches), str(len(result.watches))),
            (
                "Από αυτές, μόνο επειδή σίγησε σταθμός",
                *by_year(x for x in result.watches if x.silence_only),
                str(sum(x.silence_only for x in result.watches)),
            ),
        ),
    )


def view_lines(lock: Lock, past: Past) -> Iterator[str]:
    """What the rule had in front of it at the moments that the limits of failure ask about."""
    rules = lock.basin.rules
    yield "## Τι έβλεπε ο κανόνας"
    yield ""
    yield (
        f"Το ΥΨΗΛΟ θέλει {comma(rules.high.rain_24h_mm)} mm σε 24 ώρες και {comma(rules.high.rain_10min_mm)} mm σε δεκάλεπτο, "
        f"η ΠΡΟΣΟΧΗ {comma(rules.watch.rain_24h_mm)} και {comma(rules.watch.rain_10min_mm)}. Το δεκάλεπτο είναι το δυνατότερο "
        f"των τελευταίων {rules.intensity_window // HOUR} ωρών."
    )
    yield ""
    rows = []
    for at in sorted({*lock.big_starts, lock.high_due}):
        for s in past.state(at).gauges:
            least = "τουλάχιστον " if s.peak_is_minimum and s.peak_10min_mm else ""
            rows.append(
                (
                    when(at),
                    s.gauge.name,
                    comma(s.rain_24h_mm),
                    least + comma(s.peak_10min_mm),
                    when(s.last_end) if s.last_end else NONE,
                    s.level.label + (" (σίγησε μέσα σε δυνατή βροχή)" if poc.from_silence(s, rules) else ""),
                )
            )
    yield from grid(("Στιγμή", "Σταθμός", "24 ώρες, mm", "Δεκάλεπτο, mm", "Τελευταία μέτρηση", "Σήμα"), rows)


def table(lock: Lock, settings: Settings, files: Path, wet_csv: Path, rises_csv: Path) -> Iterator[str]:
    past, stage = Past(lock, read_rain(files, wet_csv, settings)), read_stage(files, settings, lock)
    rises = read_rises(rises_csv, stage, lock)
    result = poc.run(lock, past, stage)

    yield "# Θα είχε χτυπήσει έγκαιρα ο κανόνας στη Μάνδρα;"
    yield ""
    yield (
        f"Ο κανόνας βροχής όπως είναι, από {period(lock.first_look, lock.last_look + lock.look_every)}, "
        f"στους σταθμούς {', '.join(lock.basin.gauges)}. Πώς τρέχει και πότε λέμε ότι απέτυχε κλείδωσε πριν τρέξει, "
        "στο `config/mandra_poc.toml`. Ο πίνακας μένει όπως βγήκε την πρώτη φορά."
    )
    yield ""
    yield f"Μετρήσεις: {SOURCE.split('/stations')[0]}, άδεια {LICENCE}. Ώρες Ελλάδας."
    yield ""
    yield "Είναι δοκιμή πάνω σε παλιές μετρήσεις και όχι προειδοποίηση. Για κίνδυνο ισχύουν η ΕΜΥ και το 112."
    for part in (
        limit_lines(lock, result, rises),
        rise_lines(lock, past, rises),
        signal_lines(lock, result, rises),
        view_lines(lock, past),
        high_lines(lock, result),
        watch_lines(lock, result),
    ):
        yield ""
        yield from part
