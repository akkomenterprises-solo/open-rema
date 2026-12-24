import pytest

from rema.gate import Case, Gate, floods_needed, judge, load_cases, load_gate, lower_bound
from tests.conftest import ROOT

GATE = Gate(0.95, 0.90, 0.50, 45, 5)


def caught(n: int, lead: float = 60, confirmed: bool = True) -> list[Case]:
    return [Case(f"λεκάνη {i % 6}", "caught", lead, confirmed) for i in range(n)]


def other(outcome: str, n: int) -> list[Case]:
    return [Case("λεκάνη 0", outcome, None, True)] * n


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
        [Case("μία", "caught", 60, True)] * 29,  # proven in one place only
        caught(29, confirmed=False),  # nobody has confirmed them
        [],
    ],
)
def test_every_condition_can_keep_it_closed(cases):
    assert not judge(GATE, cases).open


def test_the_shipped_files_load_and_stay_closed():
    verdict = judge(load_gate(ROOT / "config/release_gate.toml"), load_cases(ROOT / "labels/verification.csv"))
    assert not verdict.open
