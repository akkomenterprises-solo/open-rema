from dataclasses import replace
from datetime import date

import pytest

from rema.gate import Case, Gate, floods_needed, judge, load_cases, load_gate, lower_bound
from tests.conftest import ROOT

BUILT_IT, DAY = date(2026, 12, 23), date(2030, 1, 1)
GATE = Gate(0.95, 0.90, 0.50, 45, 5, (BUILT_IT,))


def caught(n: int, lead: float = 60, confirmed: bool = True) -> list[Case]:
    return [Case(f"λεκάνη {i % 6}", DAY, "caught", lead, confirmed) for i in range(n)]


def other(outcome: str, n: int) -> list[Case]:
    return [Case("λεκάνη 0", DAY, outcome, None, True)] * n


def test_exact_bound_matches_known_values():
    assert lower_bound(5, 5, 0.95) == pytest.approx(0.05 ** (1 / 5), abs=1e-9)  # 55%, not 100%
    assert lower_bound(0, 10, 0.95) == 0.0
    assert [floods_needed(0.90, k, 0.95) for k in (0, 1, 2)] == [29, 46, 61]
    assert [floods_needed(0.95, k, 0.95) for k in (0, 1, 2)] == [59, 93, 124]  # what the README promises


def test_a_few_lucky_catches_do_not_open_the_gate():
    assert not judge(GATE, caught(28)).open
    assert judge(GATE, caught(29)).open


@pytest.mark.parametrize(
    "cases",
    [
        caught(29) + other("missed", 1),  # one lost flood: 46 are now needed
        caught(29) + other("false_alarm", 40),  # too many false alarms
        caught(29, lead=20),  # right, but too late to help
        [Case("μία", DAY, "caught", 60, True)] * 29,  # proven in one place only
        caught(29, confirmed=False),  # nobody has confirmed them
        [],
    ],
)
def test_every_condition_can_keep_it_closed(cases):
    assert not judge(GATE, cases).open


def test_a_day_that_built_the_rule_never_counts():
    built_it = [replace(c, day=BUILT_IT) for c in caught(40) + other("missed", 3) + caught(2, confirmed=False)]
    assert judge(GATE, built_it).lines[:4] == judge(GATE, []).lines[:4]
    assert judge(GATE, caught(29) + built_it).open


def test_the_shipped_files_load_and_stay_closed(tmp_path):
    gate, labels = load_gate(ROOT / "config/release_gate.toml"), ROOT / "labels/verification.csv"
    assert not judge(gate, load_cases(labels)).open
    sure = tmp_path / "confirmed.csv"
    sure.write_text(labels.read_text(encoding="utf-8").replace("provisional", "confirmed"), encoding="utf-8")
    (case,) = load_cases(sure)
    assert case.confirmed and case.day == BUILT_IT
    assert judge(gate, [case]).lines[0].startswith("[όχι] Πλημμύρες που πιάσαμε: 0 από 0.")


def test_a_case_without_a_date_is_refused(tmp_path):
    undated = tmp_path / "cases.csv"
    undated.write_text("basin,onset_local,outcome,lead_minutes,status\nΜάνδρα,,caught,60,confirmed\n", encoding="utf-8")
    with pytest.raises(ValueError):
        load_cases(undated)
