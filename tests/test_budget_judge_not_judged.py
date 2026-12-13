"""Release PRs can run measured actions without enforcing their budgets."""

import pytest
from tests import budget_judge
from tests.budget_judge import Sampled, within

from polyglotic_desktop.perf import budgets


@pytest.mark.timing
def test_a_missed_budget_is_recorded_not_failed_when_not_judged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLYGLOTIC_BUDGETS_NOT_JUDGED", "1")
    monkeypatch.setattr(budget_judge, "JUDGED", [])
    sample = Sampled((430.0,), busy=0.0)

    within(budgets.START_FROM_SOURCE, lambda: sample)

    (judged,) = budget_judge.JUDGED
    assert judged.tries == (sample,)
    assert judged.verdict() == "not judged"


@pytest.mark.timing
def test_a_missed_budget_still_fails_without_the_switch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("POLYGLOTIC_BUDGETS_NOT_JUDGED", raising=False)
    monkeypatch.setattr(budget_judge, "JUDGED", [])
    monkeypatch.setattr(budget_judge, "machine_for_budgets", lambda: None)

    with pytest.raises(AssertionError, match="start_from_source over its"):
        within(budgets.START_FROM_SOURCE, lambda: Sampled((430.0,), busy=0.0))
