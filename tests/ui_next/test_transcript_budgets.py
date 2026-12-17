"""Transcript interaction budgets for 1,000 and 4,000 lines."""

from collections.abc import Iterator
from dataclasses import replace
from functools import partial

import pytest
from PySide6.QtWidgets import QApplication
from tests import budget_judge
from tests.budget_judge import sampled, within
from tests.ui_next.made_up import EN, arriving, finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import CaptionKind, Clause
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.transcript_window import (
    LINES_LAID_OUT,
    TranscriptWindow,
)
from polyglotic_desktop.ui_next.views.caption_window import WindowChoices
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices
from tools import busy_pc

LINES = 1_000
THREE_HOURS = 4_000
"""A three-hour lecture's lines: a caption every 2.7 s."""
DISCORD = SourceLabel("Discord", "#4dd0e1")


def kept(count: int) -> Transcript:
    """A transcript retaining `count` lines with its bounded live viewport."""
    lines = Transcript(APP, EN, mic=MIC)
    # Fill this fresh model first, then evict the older rows in one pass before
    # timing. Subsequent arrivals still use the real 1,000-line limit.
    lines.captions.set_limits(count)
    for update in finished_updates(count):
        lines.apply(update)
    lines.captions.set_limits(LINES)
    assert len(lines.lines) == min(count, LINES)
    assert len(lines.captions_kept()) == count
    return lines


@pytest.fixture(params=[LINES, THREE_HOURS], ids=["1000-lines", "three-hours"])
def window(
    qapp: QApplication, request: pytest.FixtureRequest
) -> Iterator[TranscriptWindow]:
    lines = kept(request.param)
    shown = TranscriptWindow("Discord.exe", lines, DISCORD, TranscriptChoices())
    shown.animate = False
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    shown.list.repaint()
    yield shown
    shown.close()


@pytest.mark.timing
def test_w2_a_resize_step(window: TranscriptWindow, qapp: QApplication) -> None:
    def step(n: int) -> None:
        window.resize(750 + n * 9, 600 + n)
        window.repaint()

    steps = [partial(step, n) for n in range(30)]
    within(budgets.FRAME, lambda: sampled(qapp, steps))


@pytest.mark.timing
def test_w2_a_scroll_step(window: TranscriptWindow, qapp: QApplication) -> None:
    def step(dy: float) -> None:
        window.list.scroll_by(dy)
        window.list.repaint()

    steps = [partial(step, 60 if n < 15 else -60) for n in range(20)]
    within(budgets.FRAME, lambda: sampled(qapp, steps))


@pytest.mark.timing
def test_w2_a_scroll_step_past_the_lines_kept_laid_out(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    """Back at the oldest of the 1,000 lines, far past the layouts it keeps: each step
    towards the newest lays out the lines it brings into view for the first time -
    judged as first times, never warmed up."""
    window.list.go_to_oldest()
    window.list.repaint()
    assert window.list.engine.held <= LINES_LAID_OUT

    def step() -> None:
        window.list.scroll_by(-60)
        window.list.repaint()

    within(budgets.FRAME, lambda: sampled(qapp, [step] * 20, warm=False))


@pytest.mark.timing
def test_w2_a_new_caption_with_its_caption_window_showing(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    caption = CaptionWindow(
        "Discord.exe",
        APP,
        WindowChoices(),
        DISCORD,
        areas=lambda: [Rect(0, 0, 1920, 1040)],
    )
    for update in finished_updates(LINES):
        caption.view.apply(update)
    caption.apply_changed(new_caption=True)
    caption.show()
    qapp.processEvents()
    updates = arriving(10, start=window.transcript.kept)

    def arrive() -> None:
        update = next(updates)
        if caption.view.apply(update):
            caption.apply_changed(new_caption=True)
        caption.canvas.repaint()
        if window.transcript.apply(update):
            window.refresh()
        window.list.repaint()

    try:
        within(
            budgets.NEW_CAPTION_WITH_TRANSCRIPT, lambda: sampled(qapp, [arrive] * 10)
        )
    finally:
        caption.close()


@pytest.mark.timing
def test_live_revisions_with_both_transcript_views(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    from tests.ui_next.test_side_panel import LEFT, Session

    session = Session(qapp)
    try:
        session.windows.separate()
        session.transcripts.transcripts[LEFT] = window.transcript
        panel = session.open()
        panel.tabs["transcript"].click()
        draft = replace(
            finished_updates(1, start=window.transcript.kept)[0], kind=CaptionKind.LIVE
        )
        session.feed(draft)
        qapp.processEvents()
        updates = iter(
            [
                replace(draft, clauses=(Clause(f"Still speaking {n}"),))
                for n in range(20 * busy_pc.MOST_TRIES)
            ]
        )

        def revise() -> None:
            session.feed(next(updates))
            window.refresh()
            qapp.processEvents()
            session.left.canvas.repaint()
            window.list.repaint()
            panel.canvas.repaint()

        within(
            budgets.NEW_CAPTION_WITH_TRANSCRIPT, lambda: sampled(qapp, [revise] * 10)
        )
        assert panel.canvas.drawn[-1][0].live and window.list.drawn[-1][0].live
    finally:
        session.close()


def test_w2_a_new_caption_has_new_captions_for_every_try(
    window: TranscriptWindow, qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Supply enough captions for every retry on a busy runner."""
    monkeypatch.setattr(budget_judge, "fits", lambda budget, sample: False)
    monkeypatch.setattr(busy_pc, "saturated", lambda share, level=0.0: True)
    monkeypatch.setattr(budget_judge, "beside_main", lambda *_: "")
    monkeypatch.setattr(budget_judge, "JUDGED", [])  # not in the run's summary
    with pytest.raises(AssertionError, match=f"in all {busy_pc.MOST_TRIES} tries"):
        test_w2_a_new_caption_with_its_caption_window_showing(window, qapp)


@pytest.mark.timing
def test_w2_a_search(window: TranscriptWindow, qapp: QApplication) -> None:
    def search(query: str) -> None:
        window.search.setText(query)
        window.list.repaint()

    queries = ("f", "fr", "fru", "fruit", "", "水果", "x", "")
    searches = [partial(search, q) for q in queries]
    within(budgets.CLICK, lambda: sampled(qapp, searches))


@pytest.mark.timing
def test_w2_a_text_size_step(window: TranscriptWindow, qapp: QApplication) -> None:
    def step(steps: int) -> None:
        window.step_text(steps)
        window.list.repaint()

    steps = [partial(step, s) for s in (3, -2, 4, -5, 2, -2)]
    within(budgets.DISPLAY_CHANGE, lambda: sampled(qapp, steps))


@pytest.mark.timing
def test_w2_opened_on_three_hours_of_lines(qapp: QApplication) -> None:
    """Opened from a caption window (a click), on a three-hour lecture's
    4,000 lines: made, shown and painted within a click's budget - only
    the lines in view are laid out."""
    lines = kept(THREE_HOURS)
    opened: list[TranscriptWindow] = []

    def open_it() -> None:
        shown = TranscriptWindow("Discord.exe", lines, DISCORD, TranscriptChoices())
        shown.animate = False
        shown.resize(900, 600)
        shown.show()
        shown.list.repaint()
        opened.append(shown)

    try:
        within(budgets.CLICK, lambda: sampled(qapp, [open_it] * 4))
    finally:
        for shown in opened:
            shown.close()
            shown.deleteLater()
        qapp.processEvents()


@pytest.mark.timing
def test_w2_the_rail_opened_or_closed(
    window: TranscriptWindow, qapp: QApplication
) -> None:
    def toggle() -> None:
        window.toggle_rail()
        window.repaint()

    within(budgets.CLICK, lambda: sampled(qapp, [toggle] * 6))
