"""Measure the longest UI stall during startup with Chinese and Spanish. Opening Spanish
learning data must wait for the pack's word split to finish so the two operations do not
compete for the interpreter (decision 0175, decision 0207)."""

import statistics
from pathlib import Path

import pytest
from tests.packs_storage import tiny_pack
from tests.ui.test_check_install import sample_dictionaries
from tools.learner_start import made_up_learner, returning_learner, timed_start
from tools.pytest_budgets_not_judged import budgets_not_judged

PACK_LEARNER_BUDGET_MS = 100.0
"""Allow two UI slots for opening the store and displaying the learner's data on
successive event loop turns."""

STARTS = 3
"""Starts judged, each a process of its own: their median, so one start
slowed by the rest of the PC doesn't fail it, and a freeze in every start
does."""


@pytest.mark.timing
@pytest.mark.windows_only  # the app's own OS adapters
def test_a_pack_learners_start_doesnt_freeze_the_interface(tmp_path: Path) -> None:
    dictionaries = sample_dictionaries(tmp_path / "dictionaries")
    tiny_pack(dictionaries / "packs", language="es", dictionary="wiktes")
    learning = tmp_path / "learning.sqlite"
    made_up_learner(dictionaries / "cedict.sqlite", 5, learning)

    starts = [
        timed_start(
            returning_learner(tmp_path / f"data-{n}", learning, pack_language="es"),
            dictionaries,
            until_pack="es",
        )
        for n in range(STARTS)
    ]

    said = "; ".join(f"{s.pack_busy_ms} ms in {s.pack_busy_in or '-'}" for s in starts)
    longest = [s.pack_busy_ms for s in starts if s.pack_busy_ms is not None]
    assert len(longest) == STARTS, f"Spanish's learning data never opened: {said}"
    assert all(s.pack_learner_loaded_on_worker for s in starts), (
        "Spanish's learning data must open on a worker in every start"
    )
    if not budgets_not_judged():
        assert statistics.median(longest) <= PACK_LEARNER_BUDGET_MS, (
            f"the interface thread froze at a pack learner's start: {said}"
        )
