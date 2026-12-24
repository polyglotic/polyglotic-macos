"""Known budget debts: a listed test over
its budget passes as "known debt: over by X ms" within its ceiling, fails
past it, and is never skipped; an unlisted test is judged as before."""

from pathlib import Path

import pytest
from tests import budget_debts, budget_judge
from tests.budget_debts import Debt
from tests.budget_judge import Sampled, within

from polyglotic_desktop.perf import budgets

LISTED = budget_debts.DEBTS

FRAME_DEBT = "tests/ui_next/test_made_up.py::test_a_step_within_a_frame"
"""A made-up frame debt with a 10 ms ceiling, judged as a listed one."""

MADE_UP = Debt(
    test=FRAME_DEBT,
    budget=budgets.FRAME,
    ceiling_ms=10.0,
    measured="made up for these tests",
    milestone="M1",
    source="tests/test_budget_debts.py",
)

START_DEBT = "tests/ui/test_start_with_a_big_learner.py::test_made_up_start"
"""A made-up startup debt (single sample, budget longer than SLOT)."""

MADE_UP_START = Debt(
    test=START_DEBT,
    budget=budgets.START_FROM_SOURCE,
    ceiling_ms=700.0,
    measured="made up for these tests",
    milestone="M0.2.3",
    source="tests/test_budget_debts.py",
)


@pytest.fixture(autouse=True)
def judged_alone(monkeypatch: pytest.MonkeyPatch, test_profile: Path) -> None:
    """A Windows PR run with no timing record from main for comparison."""
    monkeypatch.setattr(budget_judge.sys, "platform", "win32")
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv(
        "POLYGLOTIC_TIMING_RECORD", str(test_profile / "no-timing-record")
    )
    monkeypatch.setattr(budget_judge, "JUDGED", [])
    monkeypatch.setattr(budget_judge, "NOTES", [])
    monkeypatch.setattr(budget_judge, "machine_for_budgets", lambda: None)
    monkeypatch.setattr(budget_debts, "DEBTS", (MADE_UP,))


def as_test(monkeypatch: pytest.MonkeyPatch, test: str) -> None:
    monkeypatch.setenv("PYTEST_CURRENT_TEST", f"{test} (call)")


def test_a_listed_debt_over_its_budget_within_its_ceiling_is_named_not_failed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    as_test(monkeypatch, FRAME_DEBT)
    within(budgets.FRAME, lambda: Sampled((8.4, 8.6, 8.7), busy=0.1))
    (judged,) = budget_judge.JUDGED
    assert judged.passed and len(judged.tries) == 2  # taken again, as ever
    assert judged.verdict().startswith("known debt: over by 0.6 ms")
    assert "ceiling 10" in judged.verdict() and "M1" in judged.verdict()
    assert "known debt: over by 0.6 ms" in budget_judge.summary_lines()[0]
    assert "::warning title=Known debt::" in capsys.readouterr().out


def test_a_listed_debt_worse_than_its_ceiling_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_test(monkeypatch, FRAME_DEBT)
    with pytest.raises(AssertionError, match="worse than its known debt's ceiling"):
        within(budgets.FRAME, lambda: Sampled((10.2, 10.4, 10.5), busy=0.1))
    (judged,) = budget_judge.JUDGED
    assert not judged.passed and not judged.debt


def test_a_listed_debt_still_fails_a_run_over_the_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_test(monkeypatch, FRAME_DEBT)
    with pytest.raises(AssertionError, match="any one run 50 ms"):
        within(budgets.FRAME, lambda: Sampled((8.4, 8.6, 51.0), busy=0.1))


def test_an_unlisted_test_over_its_budget_fails_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_test(monkeypatch, "tests/ui_next/test_reading_lines_shown.py::another_step")
    with pytest.raises(AssertionError, match="frame over its 8 ms"):
        within(budgets.FRAME, lambda: Sampled((8.4, 8.6, 8.7), busy=0.1))


def test_a_debt_is_its_own_budget_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """A frame debt is the frame's; a click budget there would fail."""
    as_test(monkeypatch, FRAME_DEBT)
    with pytest.raises(AssertionError, match="click over its 30 ms"):
        within(budgets.CLICK, lambda: Sampled((31.0,), busy=0.1))


def test_a_listed_debt_within_its_budget_says_its_entry_can_go(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    as_test(monkeypatch, FRAME_DEBT)
    within(budgets.FRAME, lambda: Sampled((6.1, 6.4), busy=0.1))
    (judged,) = budget_judge.JUDGED
    assert judged.passed and judged.verdict() == "ok"
    (note,) = budget_judge.NOTES
    assert "known debt within its budget here" in note and FRAME_DEBT in note


def test_a_single_sample_start_debt_passes_within_its_ceiling_and_fails_past_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget_debts, "DEBTS", (MADE_UP_START,))
    as_test(monkeypatch, START_DEBT)
    within(budgets.START_FROM_SOURCE, lambda: Sampled((666.1,), busy=0.1))
    (judged,) = budget_judge.JUDGED
    assert judged.passed and "known debt: over by" in judged.verdict()
    assert "ceiling 700" in judged.verdict() and "M0.2.3" in judged.verdict()
    budget_judge.JUDGED.clear()
    with pytest.raises(AssertionError, match="worse than its known debt's ceiling"):
        within(budgets.START_FROM_SOURCE, lambda: Sampled((700.1,), busy=0.1))
    (failed,) = budget_judge.JUDGED
    assert not failed.passed and not failed.debt


def test_a_slow_budget_debt_does_not_loosen_a_fast_budgets_slot_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(budget_debts, "DEBTS", (MADE_UP, MADE_UP_START))
    as_test(monkeypatch, FRAME_DEBT)
    with pytest.raises(AssertionError, match="any one run 50 ms"):
        within(budgets.FRAME, lambda: Sampled((8.4, 8.6, 51.0), busy=0.1))


def test_listed_start_debt_matches_pytest_current_test(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    node = (
        "tests/ui/test_start_with_a_big_learner.py::"
        "test_the_window_is_shown_within_its_budget_with_30000_words_met"
    )
    monkeypatch.setattr(budget_debts, "DEBTS", LISTED)
    monkeypatch.setenv("PYTEST_CURRENT_TEST", f"{node} (call)")
    current = budget_judge.os.environ["PYTEST_CURRENT_TEST"].split(" (")[0]
    debt = budget_debts.debt_of(current, budgets.START_FROM_SOURCE)
    assert debt is not None and debt.ceiling_ms == 700.0


def test_every_debt_is_named_with_its_figures_milestone_and_a_ceiling() -> None:
    tests = [debt.test for debt in LISTED]
    assert len(tests) == len(set(tests))
    for debt in LISTED:
        assert isinstance(debt, Debt)
        assert "::" in debt.test
        assert (
            Path(__file__).resolve().parents[1] / debt.test.split("::")[0]
        ).is_file()
        assert debt.budget in vars(budgets).values()  # a real budget, unchanged
        # A debt's worst median
        # is at most 1.5x its budget and its ceiling 20 % above that, so 1.8x
        assert debt.budget.ms < debt.ceiling_ms <= 1.8 * debt.budget.ms
        assert debt.measured and debt.source and debt.milestone.startswith("M")
