"""Budget debts name the affected cases and cap their allowed medians."""

from __future__ import annotations

from dataclasses import dataclass

from polyglotic_desktop.perf.budgets import START_FROM_SOURCE, Budget


@dataclass(frozen=True)
class Debt:
    """One known over-budget case."""

    test: str
    """The test's pytest node id, as `PYTEST_CURRENT_TEST` names it."""
    budget: Budget
    """The budget it's judged against, unchanged (ADR-015)."""
    ceiling_ms: float
    """The highest median it may take and still pass as the debt, in ms:
    above the worst it measured when listed, so a regression past it fails."""
    measured: str
    """What it measured when listed: machines, figures and runs."""
    milestone: str
    """The milestone that pays it (ADR-011, ADR-015)."""
    source: str
    """Where it was listed and why."""


DEBTS: tuple[Debt, ...] = (
    Debt(
        test=(
            "tests/ui/test_start_with_a_big_learner.py::"
            "test_the_window_is_shown_within_its_budget_with_30000_words_met"
        ),
        budget=START_FROM_SOURCE,
        ceiling_ms=700.0,
        measured=(
            "gpubox: 667.5 / 665.1 ms on 759f9fbf7 (run 50738959313); "
            "666.1 ms on 24371ce23 (#2367); "
            "0.2.0 baseline was 538.9 ms on 95c6004d5 (run 50466734613)"
        ),
        milestone="M0.2.3",
        source=(
            "PR #2341 enabled History at startup in release builds; tracked in #2397. "
            "Temporary ceiling until History loading moves past first window paint."
        ),
    ),
)
"""Every debt. Adding one is a reviewed change; each names its source."""


def debt_of(test: str, budget: Budget) -> Debt | None:
    """`test`'s debt against `budget`, if it's listed."""
    return next(
        (debt for debt in DEBTS if debt.test == test and debt.budget == budget),
        None,
    )
