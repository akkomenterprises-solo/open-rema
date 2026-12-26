"""May the system warn the public yet?

"Success rate" alone is misleading. A system that never warns is right on almost every
day of the year, and one that always warns catches every flood. So we ask three things:
how many floods we caught, how many of our warnings were true, and how early they came.

Small samples flatter: 5 floods caught out of 5 is not proof of 90%. We therefore judge
the lower confidence bound, not the raw ratio.

A rule cannot be judged by the days that shaped it, so those never count here.
"""
from __future__ import annotations

import csv
import tomllib
from dataclasses import dataclass
from datetime import date
from math import comb
from pathlib import Path
from statistics import median


@dataclass(frozen=True)
class Gate:
    confidence: float
    min_floods_caught: float
    min_alerts_true: float
    min_median_lead_minutes: float
    min_basins: int
    built_the_rule: tuple[date, ...]


@dataclass(frozen=True)
class Case:
    basin: str
    day: date
    outcome: str  # caught | missed | false_alarm
    lead_minutes: float | None
    confirmed: bool


@dataclass(frozen=True)
class Verdict:
    open: bool
    lines: tuple[str, ...]


def lower_bound(good: int, total: int, confidence: float) -> float:
    """Exact (Clopper-Pearson) one-sided lower bound for a success rate."""
    if total == 0 or good == 0:
        return 0.0
    lo, hi = 0.0, 1.0
    for _ in range(60):
        p = (lo + hi) / 2
        at_least_good = sum(comb(total, k) * p**k * (1 - p) ** (total - k) for k in range(good, total + 1))
        lo, hi = (p, hi) if at_least_good < 1 - confidence else (lo, p)
    return lo


def floods_needed(target: float, missed: int, confidence: float) -> int:
    """Smallest number of verified floods that proves `target` with this many misses."""
    n = missed + 1
    while lower_bound(n - missed, n, confidence) < target:
        n += 1
    return n


def load_gate(path: Path) -> Gate:
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return Gate(**{**raw, "built_the_rule": tuple(raw["built_the_rule"])})


def load_cases(path: Path) -> list[Case]:
    with path.open(encoding="utf-8-sig", newline="") as f:
        return [
            Case(
                basin=row["basin"],
                day=date.fromisoformat(row["onset_local"][:10]),  # without a date it could be a day that never counts
                outcome=row["outcome"],
                lead_minutes=float(row["lead_minutes"]) if row["lead_minutes"] else None,
                confirmed=row["status"] == "confirmed",
            )
            for row in csv.DictReader(f)
        ]


def judge(gate: Gate, cases: list[Case]) -> Verdict:
    judging = [c for c in cases if c.day not in gate.built_the_rule]
    sure = [c for c in judging if c.confirmed]
    caught = [c for c in sure if c.outcome == "caught"]
    missed = sum(c.outcome == "missed" for c in sure)
    false_alarms = sum(c.outcome == "false_alarm" for c in sure)
    floods, alerts = len(caught) + missed, len(caught) + false_alarms
    leads = [c.lead_minutes for c in caught if c.lead_minutes is not None]
    basins = {c.basin for c in sure if c.outcome != "false_alarm"}

    caught_low = lower_bound(len(caught), floods, gate.confidence)
    true_low = lower_bound(len(caught), alerts, gate.confidence)
    lead = median(leads) if leads else 0.0
    checks = [
        (
            caught_low >= gate.min_floods_caught,
            f"Πλημμύρες που πιάσαμε: {len(caught)} από {floods}. "
            f"Αποδεδειγμένα τουλάχιστον {caught_low:.0%}, θέλουμε {gate.min_floods_caught:.0%}.",
        ),
        (
            true_low >= gate.min_alerts_true,
            f"Ειδοποιήσεις που βγήκαν αληθινές: {len(caught)} από {alerts}. "
            f"Αποδεδειγμένα τουλάχιστον {true_low:.0%}, θέλουμε {gate.min_alerts_true:.0%}.",
        ),
        (
            lead >= gate.min_median_lead_minutes,
            f"Συνηθισμένος χρόνος προειδοποίησης: {lead:.0f} λεπτά, θέλουμε {gate.min_median_lead_minutes:g}.",
        ),
        (
            len(basins) >= gate.min_basins,
            f"Διαφορετικές λεκάνες: {len(basins)}, θέλουμε {gate.min_basins}.",
        ),
    ]
    lines = [f"[{'ναι' if ok else 'όχι'}] {text}" for ok, text in checks]
    if caught_low < gate.min_floods_caught:
        need = floods_needed(gate.min_floods_caught, missed, gate.confidence)
        lines.append(f"Με {missed} χαμένες πλημμύρες χρειάζονται συνολικά {need} επιβεβαιωμένες.")
    waiting = len(judging) - len(sure)
    if waiting:
        lines.append(f"Περιμένουν επιβεβαίωση: {waiting}.")
    if len(cases) > len(judging):
        lines.append(f"Δεν μετράνε ποτέ, γιατί με αυτές φτιάχτηκε ο κανόνας: {len(cases) - len(judging)}.")
    return Verdict(open=all(ok for ok, _ in checks), lines=tuple(lines))
