"""History's cost on a live update (polyglotic-hq 1027), measured
offscreen and judged through `tests/budget_judge.py`.

A live update is what `main` does with each caption update: the caption
feed applies it, and the caption windows and transcripts take it
(`wire_caption_windows`, `wire_transcripts`). Each is timed as
`budget_judge` times an action (with what it queues, the collector held
off), in interleaved pairs: the same kind of finished caption with
History's subscription off, then on, in alternating order. History is a
real recorder and SQLite archive on its own thread, already holding a
three-hour session (4,000 lines), and is ticked between pairs - a write
per caption, more often than `main`'s tick - so the worker's writes run
beside the timed updates.

- The updates with History on are judged against the new-caption budget
  (`budgets.NEW_CAPTION`) by `budget_judge.within`.
- The overhead is the median of the pairs' differences over the median
  without History: at most `OVERHEAD`, retried while over, as `within`
  retries a timing (up to `busy_pc.MOST_TRIES`), and noted in the run's
  summary (`budget_judge.NOTES`).
"""

import gc
import statistics
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests import budget_judge
from tests.budget_judge import Sampled, timed, within
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import CaptionArchiveSubscription, caption_archive
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import wire_caption_windows, wire_transcripts
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect
from tools import busy_pc

OVERHEAD = 0.10
"""On Linux CI, overhead ranged from 6.1 % to 11.1 % across four tries.
The last try took 1.704 ms with History on (median). Allow 10 % overhead
while still enforcing the 4 ms new-caption budget."""
PAIRS = 100
"""Pairs a try: at 40, five tries on GitHub's Linux machine ranged -2.3 % to
+7.7 % around -1.0 % (2026-11-28); 100 narrow that noise."""
WARM_PAIRS = 5
KEPT = 4_000
"""The session History already holds: a three-hour lecture's lines, a
caption every 2.7 s (polyglotic-hq 334)."""
EVERY = timedelta(seconds=3)
APP = SourceId("app")
EN, ZH = Language("en"), Language("zh")


def made_up(n: int) -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(f"history-{n}"),
        APP,
        CaptionKind.FINISHED,
        (
            Clause(
                f"Made-up sentence number {n} of an invented lecture.",
                {ZH: f"[zh] invented sentence {n}"},
            ),
        ),
        EN,
        (EN,),
    )


class Live:
    """The live-update path with History's subscription switchable."""

    def __init__(self, path: Path) -> None:
        store = MemorySettingsStore({"apps": ["Video Player"], "targets": ["zh"]})
        self.desktop = DesktopApp(store, None, FakeAppList())
        self.windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
        self.now = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
        found = caption_archive(
            lambda: SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=self.now),
            rules=Retention(KeepFor.FOREVER),
            now=lambda: self.now,
            enabled=True,
        )
        assert found is not None
        self.history: CaptionArchiveSubscription = found
        self.history.describe = lambda _source: SourceFacts(
            AppFacts(AppCategory.VIDEO, ("player.exe",))
        )
        self.on = False
        self.transcripts = Transcripts(
            self.windows, store, finished_caption=self.finished
        )
        wire_caption_windows(self.windows, self.desktop, lambda: None)
        wire_transcripts(self.transcripts, self.desktop)
        self.windows.set_captioned([("Video Player", APP)])
        self.n = 0

    def finished(self, update: CaptionUpdate) -> None:
        if self.on:
            self.history(update)

    def keep_a_long_session(self) -> None:
        for _ in range(KEPT):
            self.now += EVERY
            self.n += 1
            self.history(made_up(self.n))
        self.now += timedelta(minutes=5)
        self.history.tick()
        assert self.history.recorder.flush(30)

    def apply(self, on: bool) -> None:
        self.on = on
        if on:
            self.now += EVERY
        self.n += 1
        self.desktop.feed.apply(made_up(self.n))

    def close(self) -> None:
        self.history.close()
        self.transcripts.close()
        self.windows.close()
        self.desktop.close()


@pytest.fixture
def live(qapp: QApplication, tmp_path: Path) -> Iterator[Live]:
    found = Live(tmp_path / "history.db")
    found.keep_a_long_session()
    yield found
    found.close()


def take(live: Live, qapp: QApplication) -> tuple[Sampled, Sampled]:
    """Interleaved pairs, off and on; the worker ticked between them."""
    collecting = gc.isenabled()
    gc.disable()
    try:
        runs: dict[bool, list[float]] = {False: [], True: []}
        warm: dict[bool, list[float]] = {False: [], True: []}
        for n in range(WARM_PAIRS + PAIRS):
            for on in (False, True) if n % 2 == 0 else (True, False):
                (warm if n < WARM_PAIRS else runs)[on].append(
                    timed(qapp, partial(live.apply, on))
                )
            live.history.tick()  # untimed: a write beside the next pair
        return (
            Sampled(tuple(runs[False]), tuple(warm[False])),
            Sampled(tuple(runs[True]), tuple(warm[True])),
        )
    finally:
        if collecting:
            gc.enable()


def overhead(off: Sampled, on: Sampled) -> float:
    """The median pair's extra time with History on, over the median off."""
    paired = [b - a for a, b in zip(off.runs, on.runs, strict=True)]
    return statistics.median(paired) / off.median


@pytest.mark.timing
def test_a_live_update_with_history_on_stays_within_budget(
    live: Live, qapp: QApplication
) -> None:
    tries: list[tuple[Sampled, Sampled]] = []

    def take_on() -> Sampled:
        tries.append(take(live, qapp))
        return tries[-1][1]

    judge_overhead = not budgets_not_judged()
    within(budgets.NEW_CAPTION, take_on)
    while (
        judge_overhead
        and overhead(*tries[-1]) > OVERHEAD
        and len(tries) < busy_pc.MOST_TRIES
    ):
        take_on()
    found = [overhead(off, on) for off, on in tries]
    off, on = tries[-1]
    verdict = f"budget +{OVERHEAD:.0%}" if judge_overhead else "not judged"
    budget_judge.NOTES.append(
        f"history on a live update: {found[-1]:+.1%} (median {off.median:.3f} ms"
        f" off, {on.median:.3f} ms on, {len(tries)} tries; {verdict})"
    )
    assert not judge_overhead or found[-1] <= OVERHEAD, (
        f"a live update with History on is over {OVERHEAD:.0%} slower in every"
        " try: " + "; ".join(f"{share:+.1%}" for share in found)
    )
    assert live.history.recorder.flush(30)
