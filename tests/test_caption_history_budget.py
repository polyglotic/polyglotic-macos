"""The caption-history update cost stays independent of session length."""

from dataclasses import replace

import pytest
from tests.budget_judge import sampled, within
from tests.ui_next.made_up import finished_updates

from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.perf import budgets


class _CoreEvents:
    def processEvents(self) -> None:
        pass


def _history_and_actions(history_size: int, repeats: int = 100):
    history = CaptionHistory(max_captions=10_000)
    updates = finished_updates(history_size)
    for update in updates:
        history.apply(update)
    newest = updates[-1]
    return history, [
        lambda n=n: history.apply(replace(newest, established=n))
        for n in range(repeats)
    ]


@pytest.mark.timing
def test_an_update_is_constant_time_and_within_its_core_budget() -> None:
    events = _CoreEvents()
    _, thousand = _history_and_actions(1_000)
    within(
        budgets.CAPTION_HISTORY_UPDATE,
        lambda: sampled(events, thousand),  # type: ignore[arg-type]
    )
    _, three_hours = _history_and_actions(4_000)
    within(
        budgets.CAPTION_HISTORY_UPDATE,
        lambda: sampled(events, three_hours),  # type: ignore[arg-type]
    )
