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
from polyglotic_desktop.ui_next.transcript_canvas import (
    LINES_LAID_OUT,
    CaptionLineCanvas,
)
from polyglotic_desktop.ui_next.views.caption_window import WindowChoices, stepped
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.transcript import Transcript
from tools import busy_pc

LINES = 1_000
THREE_HOURS = 4_000
"""A three-hour lecture's lines: a caption every 2.7 s."""
DISCORD = SourceLabel("Discord", "#4dd0e1")


def kept(count: int) -> Transcript:
    """A transcript retaining `count` lines with its bounded live viewport."""
    lines = Transcript(APP, EN, mic=MIC)
    lines.captions.set_limits(count)
    for update in finished_updates(count):
        lines.apply(update)
    lines.captions.set_limits(LINES)
    assert len(lines.lines) == min(count, LINES)
    assert len(lines.captions_kept()) == count
    return lines


@pytest.fixture(params=[LINES, THREE_HOURS], ids=["1000-lines", "three-hours"])
def canvas(
    qapp: QApplication, request: pytest.FixtureRequest
) -> Iterator[CaptionLineCanvas[Transcript]]:
    lines = kept(request.param)
    shown = CaptionLineCanvas(lines)
    shown.motion_reduced = lambda: True
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    shown.repaint()
    yield shown
    shown.close()


@pytest.mark.timing
def test_w2_a_resize_step(
    canvas: CaptionLineCanvas[Transcript], qapp: QApplication
) -> None:
    def step(n: int) -> None:
        canvas.resize(750 + n * 9, 600 + n)
        canvas.repaint()

    steps = [partial(step, n) for n in range(30)]
    within(budgets.FRAME, lambda: sampled(qapp, steps))


@pytest.mark.timing
def test_w2_a_scroll_step(
    canvas: CaptionLineCanvas[Transcript], qapp: QApplication
) -> None:
    def step(dy: float) -> None:
        canvas.scroll_by(dy)
        canvas.repaint()

    steps = [partial(step, 60 if n < 15 else -60) for n in range(20)]
    within(budgets.FRAME, lambda: sampled(qapp, steps))


@pytest.mark.timing
def test_w2_a_scroll_step_past_the_lines_kept_laid_out(
    canvas: CaptionLineCanvas[Transcript], qapp: QApplication
) -> None:
    """Back at the oldest of the 1,000 lines, far past the layouts it keeps: each step
    towards the newest lays out the lines it brings into view for the first time -
    judged as first times, never warmed up."""
    canvas.go_to_oldest()
    canvas.repaint()
    assert canvas.engine.held <= LINES_LAID_OUT

    def step() -> None:
        canvas.scroll_by(-60)
        canvas.repaint()

    within(budgets.FRAME, lambda: sampled(qapp, [step] * 20, warm=False))


@pytest.mark.timing
def test_w2_a_new_caption_with_its_caption_window_showing(
    canvas: CaptionLineCanvas[Transcript], qapp: QApplication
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
    updates = arriving(10, start=canvas.transcript.kept)

    def arrive() -> None:
        update = next(updates)
        if caption.view.apply(update):
            caption.apply_changed(new_caption=True)
        caption.canvas.repaint()
        if canvas.transcript.apply(update):
            canvas.changed()
        canvas.repaint()

    try:
        within(
            budgets.NEW_CAPTION_WITH_TRANSCRIPT, lambda: sampled(qapp, [arrive] * 10)
        )
    finally:
        caption.close()


@pytest.mark.timing
def test_live_revisions_with_both_transcript_views(
    canvas: CaptionLineCanvas[Transcript], qapp: QApplication
) -> None:
    from tests.ui_next.test_side_panel import LEFT, Session

    session = Session(qapp)
    try:
        session.windows.separate()
        session.transcripts.transcripts[LEFT] = canvas.transcript
        panel = session.open()
        panel.tabs["transcript"].click()
        draft = replace(
            finished_updates(1, start=canvas.transcript.kept)[0], kind=CaptionKind.LIVE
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
            canvas.changed()
            qapp.processEvents()
            session.left.canvas.repaint()
            canvas.repaint()
            panel.canvas.repaint()

        within(
            budgets.NEW_CAPTION_WITH_TRANSCRIPT, lambda: sampled(qapp, [revise] * 10)
        )
        assert panel.canvas.drawn[-1][0].live and canvas.drawn[-1][0].live
    finally:
        session.close()


def test_w2_a_new_caption_has_new_captions_for_every_try(
    canvas: CaptionLineCanvas[Transcript],
    qapp: QApplication,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Supply enough captions for every retry on a busy runner."""
    monkeypatch.setattr(budget_judge, "fits", lambda budget, sample: False)
    monkeypatch.setattr(busy_pc, "saturated", lambda share, level=0.0: True)
    monkeypatch.setattr(budget_judge, "beside_main", lambda *_: "")
    monkeypatch.setattr(budget_judge, "JUDGED", [])  # not in the run's summary
    with pytest.raises(AssertionError, match=f"in all {busy_pc.MOST_TRIES} tries"):
        test_w2_a_new_caption_with_its_caption_window_showing(canvas, qapp)


@pytest.mark.timing
def test_w2_a_search(canvas: CaptionLineCanvas[Transcript], qapp: QApplication) -> None:
    def search(query: str) -> None:
        canvas.transcript.search(query)
        canvas.changed()
        canvas.repaint()

    queries = ("f", "fr", "fru", "fruit", "", "水果", "x", "")
    searches = [partial(search, q) for q in queries]
    within(budgets.CLICK, lambda: sampled(qapp, searches))


@pytest.mark.timing
def test_w2_a_text_size_step(
    canvas: CaptionLineCanvas[Transcript], qapp: QApplication
) -> None:
    def step(steps: int) -> None:
        canvas.transcript.set_text_size(stepped(canvas.transcript.text_size, steps))
        canvas._paint.drawn_revision = -1
        canvas.repaint()

    steps = [partial(step, s) for s in (3, -2, 4, -5, 2, -2)]
    within(budgets.DISPLAY_CHANGE, lambda: sampled(qapp, steps))


@pytest.mark.timing
def test_w2_opened_on_three_hours_of_lines(qapp: QApplication) -> None:
    """Opened on a three-hour lecture's 4,000 lines: made, shown and painted
    within a click's budget - only the lines in view are laid out."""
    lines = kept(THREE_HOURS)
    opened: list[CaptionLineCanvas[Transcript]] = []

    def open_it() -> None:
        shown = CaptionLineCanvas(lines)
        shown.motion_reduced = lambda: True
        shown.resize(900, 600)
        shown.show()
        shown.repaint()
        opened.append(shown)

    try:
        within(budgets.CLICK, lambda: sampled(qapp, [open_it] * 4))
    finally:
        for shown in opened:
            shown.close()
            shown.deleteLater()
        qapp.processEvents()
