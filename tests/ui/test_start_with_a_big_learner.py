"""Time first paint with 30,000 words and the real CC-CEDICT. A large vocabulary exposes
startup work that an empty store can hide. Retry busy measurements under the CI lock and
report which startup stages grew. Set POLYGLOTIC_REAL_DICTIONARIES to the built
dictionary folder (decision 0103, decision 0105)."""

import itertools
import os
import statistics
from pathlib import Path
from typing import Any

import pytest
from tests.budget_judge import NOTES, OVER_ON_A_BUSY_PC, Sampled, within
from tools.learner_start import made_up_learner, returning_learner, timed_start
from tools.ui_lab import machines

from polyglotic_desktop.perf.budgets import START_FROM_SOURCE
from tools import busy_pc, start_record

WORDS = 30_000
STARTS = 5
"""Use the median of separate processes to limit the effect of an isolated slow
start."""

REAL_DICTIONARIES = "POLYGLOTIC_REAL_DICTIONARIES"

FIRST_CALM_WAIT_SECONDS = 180.0
"""Give other jobs time to finish after acquiring the CI lock. Later attempts use the
shorter standard wait."""


def _record_machine() -> str | None:
    machine = machines.current()
    return machine.timing_record if machine is not None else None


def what_the_parts_say(parts: dict[str, float]) -> str:
    """For a failure on a busy PC: the parts against main's record on this
    machine - none grew (the whole start slowed, as a busy PC does) or which."""
    record = start_record.load(machine=_record_machine())
    if record is None:
        return "no record of main's start here to compare its parts with"
    grown = start_record.grew(parts, record.parts)
    if not grown:
        return (
            f"against main's record ({record.commit[:8]}) no part grew: the whole"
            " start slowed, as a busy PC does - re-run on a calmer PC"
        )
    return f"against main's record ({record.commit[:8]}) these grew: " + ", ".join(
        f"{name} +{ms:.0f} ms" for name, ms in grown.items()
    )


@pytest.mark.timing
@pytest.mark.windows_only  # the app's own OS adapters; the budget is Windows'
def test_the_window_is_shown_within_its_budget_with_30000_words_met(
    tmp_path: Path,
) -> None:
    folder = os.environ.get(REAL_DICTIONARIES)
    if not folder:
        pytest.skip(f"the real CC-CEDICT isn't built here ({REAL_DICTIONARIES})")
    dictionaries = Path(folder)
    learning = tmp_path / "learning.sqlite"
    made_up_learner(dictionaries / "cedict.sqlite", WORDS, learning)
    tries = itertools.count(1)

    def take() -> Sampled:
        n = next(tries)
        calm = busy_pc.wait_for_calm(
            most_seconds=FIRST_CALM_WAIT_SECONDS
            if n == 1
            else busy_pc.CALM_WAIT_SECONDS
        )
        starts = [
            timed_start(
                returning_learner(tmp_path / f"try-{n}-start-{i}", learning),
                dictionaries,
            )
            for i in range(1, STARTS + 1)
        ]
        read = [start.busy for start in starts if start.busy is not None]
        busy = statistics.median(read) if read else None
        print(
            f"try {n}: "
            + ", ".join(f"{start.window_ms:.0f}" for start in starts)
            + f" ms; before it {busy_pc.describe(calm)}; during it"
            + (f" the rest of the PC {busy:.0%} busy" if busy is not None else "")
        )
        # Compare individual startup stages with the recorded baseline.
        taken[:] = [
            statistics.median(start.window_ms for start in starts),
            start_record.typical([start.parts for start in starts]),
        ]
        return Sampled((taken[0],), busy=busy)

    taken: list[Any] = []  # the last try's median and parts
    try:
        within(START_FROM_SOURCE, take, busy_from=busy_pc.CALM)
    except AssertionError as over:
        if taken and str(over).startswith(OVER_ON_A_BUSY_PC.upper()):
            raise AssertionError(f"{over}; {what_the_parts_say(taken[1])}") from None
        raise
    finally:  # pass or fail: in pytest's summary and on the run's page
        if taken:
            NOTES.append(
                start_record.table(
                    taken[1], start_record.load(machine=_record_machine())
                )
            )
    if start_record.on_main():  # within its budget, on main: main's record
        start_record.save(
            taken[1],
            taken[0],
            os.environ.get("GITHUB_SHA", ""),
            machine=_record_machine(),
        )


def test_a_failure_on_a_busy_pc_says_what_the_parts_say(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Against main's record on this machine: a start slower all round says no
    part grew (a busy PC's look, and a re-run's cue); one part slower, which."""
    monkeypatch.setenv("POLYGLOTIC_START_RECORD", str(tmp_path))
    assert "no record of main's" in what_the_parts_say({"learner": 100.0})
    main = {"learner": 150.0, "page_home": 100.0, "first_paint": 50.0}
    assert start_record.save(main, 300.0, "abcdef1234", machine=_record_machine())
    busier = {name: ms * 1.4 for name, ms in main.items()}  # all round
    assert "no part grew" in what_the_parts_say(busier)
    grown = dict(main, page_home=160.0)  # one part, 60 ms
    said = what_the_parts_say(grown)
    assert "these grew: page_home +" in said and "learner" not in said
