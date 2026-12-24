"""Release timing budgets for the Save / Edit / Adjust Strip."""

from __future__ import annotations

import gc
import json
import time
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt, QTimeZone
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from tests.budget_judge import Sampled, machine_for_budgets, within
from tests.ui_next.test_save_strip import (
    APP,
    _live_history,
    _make_caption_update,
    _MemoryLearning,
    _session_header,
    _show_transcript,
)
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.clause_id import parent_caption_id
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.save_strip_hosts import (
    open_session_page_strip,
    open_transcript_window_strip,
)
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.transcript import Transcript

AT = datetime(2026, 12, 18, 6, 0, 0, tzinfo=UTC)
SESSION_LINES = 200

SAVE_STRIP_OPEN = Budget(
    "save_strip_open",
    16.0,
    "opening the Save Strip on a 200-line session",
)
SAVE_STRIP_DRAG_STEP = Budget(
    "save_strip_drag_step",
    2.0,
    "one handle drag move across words in the Save Strip",
)
SAVE_STRIP_DRAG_STEP_MAX_MS = 16.0
SAVE_STRIP_INLINE_EDIT = Budget(
    "save_strip_inline_edit",
    16.0,
    "applying an inline edit in the Save Strip",
)


def _session_lines_200(session_id: str) -> list[SessionLine]:
    rows: list[SessionLine] = []
    for n in range(1, SESSION_LINES + 1):
        # Mix single-caption and multi-caption sentences with realistic word timings.
        if n % 4 == 2:
            original = f"During line {n} we walked past the quiet station"
        elif n % 4 == 3:
            original = f"and talked about project {n} until late evening."
        else:
            original = f"Caption number {n} has several clear spoken words today."
        translation = f"Translated sentence {n} for testing."
        start_ms = (n - 1) * 2000
        end_ms = start_ms + 1800
        words = []
        cursor = 0
        tokens = original.split(" ")
        step = max(1, (end_ms - start_ms) // len(tokens))
        for idx, tok in enumerate(tokens):
            end_c = cursor + len(tok)
            w_start = start_ms + idx * step
            w_end = end_ms if idx == len(tokens) - 1 else w_start + step - 10
            words.append(
                {"original": [cursor, end_c], "start_ms": w_start, "end_ms": w_end}
            )
            cursor = end_c + 1
        rows.append(
            SessionLine(
                session_id=session_id,
                number=n,
                at=(AT + timedelta(seconds=n * 2)).isoformat(),
                original=original,
                translation=translation,
                spoken_language="en",
                source_id="app",
                start_ms=start_ms,
                end_ms=end_ms,
                words_json=json.dumps(words),
            )
        )
    return rows


def _measure(
    qapp: QApplication,
    count: int,
    action: Callable[[int], None],
    *,
    before_each: Callable[[int], None] | None = None,
    warm: int = 2,
) -> Sampled:
    collecting = gc.isenabled()
    gc.disable()
    try:
        warm_runs: list[float] = []
        for idx in range(warm):
            if before_each is not None:
                before_each(idx)
            start = time.perf_counter()
            action(idx)
            qapp.processEvents()
            warm_runs.append((time.perf_counter() - start) * 1000.0)
        runs: list[float] = []
        for idx in range(count):
            if before_each is not None:
                before_each(idx)
            start = time.perf_counter()
            action(idx)
            qapp.processEvents()
            runs.append((time.perf_counter() - start) * 1000.0)
        return Sampled(tuple(runs), tuple(warm_runs))
    finally:
        if collecting:
            gc.enable()


def _mouse(
    widget: object, kind: QEvent.Type, pos: QPointF, *, held: bool = True
) -> None:
    button = (
        Qt.MouseButton.NoButton
        if kind == QEvent.Type.MouseMove
        else Qt.MouseButton.LeftButton
    )
    buttons = Qt.MouseButton.LeftButton if held else Qt.MouseButton.NoButton
    event = QMouseEvent(
        kind,
        pos,
        pos,
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, event)  # type: ignore[arg-type]


def _make_200_caption_window(
    qapp: QApplication, learner: _MemoryLearning, rows: list[SessionLine]
) -> CaptionWindow:
    win = CaptionWindow(
        "app",
        APP,
        WindowChoices(translate_into="en"),
        SourceLabel("Video", "#4dd0e1"),
        CaptionLook(),
        learner=learner,  # type: ignore[arg-type]
    )
    win.view.set_limits(SESSION_LINES)
    for row in rows:
        win._into_view(
            _make_caption_update(f"c-{row.number}", row.original, row.translation)
        )
    win.apply_changed(new_caption=True)
    win.resize(760, 440)
    win.show()
    qapp.processEvents()
    win.canvas.repaint()
    return win


def _wire_all_archive_rows(
    host: CaptionWindow, history: SqliteHistory, sid: str
) -> None:
    def line_for(cid: object) -> LineRef | None:
        text = str(cid)
        if text.startswith("c-"):
            return LineRef(sid, int(text[2:]))
        return None

    def lookup_row(ref: LineRef) -> SessionLine | None:
        rows = history.open_at(ref.session_id, ref.line_number, limit=1)
        return rows[0] if rows and rows[0].number == ref.line_number else None

    host.line_for = line_for
    host.archive_row_for = lookup_row


@pytest.mark.timing
def test_save_strip_open_200_line_caption_window_within_budget(
    qapp: QApplication,
) -> None:
    sid = "budget-cap-200"
    rows = _session_lines_200(sid)
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(_make_200_caption_window(qapp, learner, rows)) as win,
    ):
        _wire_all_archive_rows(win, history, sid)
        finished = win._finished_lines()
        assert len(finished) == SESSION_LINES
        targets = [finished[i].key for i in (100, 101, 140, 150, 180, 195, 198)]

        def reset(_idx: int) -> None:
            win.close_save_strip()
            qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            qapp.processEvents()

        def open_strip(idx: int) -> None:
            strip = win.open_save_strip(targets[idx % len(targets)])
            assert strip is not None and strip.isVisible()
            strip.repaint()

        def take() -> Sampled:
            sample = _measure(qapp, len(targets), open_strip, before_each=reset)
            print(f"\nopen_caption_window_200: {sample.describe()}")
            return sample

        within(SAVE_STRIP_OPEN, take)


@pytest.mark.timing
def test_save_strip_open_200_line_transcript_window_within_budget(
    qapp: QApplication,
) -> None:
    sid = "budget-tw-200"
    rows = _session_lines_200(sid)
    transcript = Transcript(APP, Language("en"))
    for row in rows:
        transcript.apply(
            _make_caption_update(f"c-{row.number}", row.original, row.translation)
        )
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(_show_transcript(transcript, learner)) as tw,
    ):
        tw.list.line_for = lambda cid: LineRef(
            sid, int(parent_caption_id(str(cid))[2:])
        )
        tw.list.archive_row_for = lambda ref: (
            found[0]
            if (found := history.open_at(ref.session_id, ref.line_number, limit=1))
            and found[0].number == ref.line_number
            else None
        )
        qapp.processEvents()
        all_lines = [ln for ln in transcript.all_lines if not ln.live]
        assert len(all_lines) == SESSION_LINES
        targets = [ln.key for ln in all_lines[-7:]]

        def reset(_idx: int) -> None:
            tw.close_save_strip()
            qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            qapp.processEvents()

        def open_strip(idx: int) -> None:
            strip = open_transcript_window_strip(
                tw, line_key=targets[idx % len(targets)]
            )
            assert strip is not None and strip.isVisible()
            strip.repaint()

        def take() -> Sampled:
            sample = _measure(qapp, len(targets), open_strip, before_each=reset)
            print(f"\nopen_transcript_window_200: {sample.describe()}")
            return sample

        within(SAVE_STRIP_OPEN, take)


@pytest.mark.timing
def test_save_strip_open_200_line_session_page_within_budget(
    qapp: QApplication,
) -> None:
    sid = "budget-sp-200"
    rows = _session_lines_200(sid)
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(
            SessionPage(
                history,
                _session_header(sid),
                learner=learner,  # type: ignore[arg-type]
                zone=QTimeZone(b"UTC"),
            )
        ) as page,
    ):
        page.resize(980, 760)
        page.show()
        qapp.processEvents()
        targets = [100, 101, 140, 150, 180, 195, 198]

        def reset(_idx: int) -> None:
            page.close_save_strip()
            qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            qapp.processEvents()

        def open_strip(idx: int) -> None:
            strip = open_session_page_strip(page, line_key=targets[idx % len(targets)])
            assert strip is not None and strip.isVisible()
            strip.repaint()

        def take() -> Sampled:
            sample = _measure(qapp, len(targets), open_strip, before_each=reset)
            print(f"\nopen_session_page_200: {sample.describe()}")
            return sample

        within(SAVE_STRIP_OPEN, take)


@pytest.mark.timing
def test_save_strip_handle_drag_across_20_words_within_budget(
    qapp: QApplication,
) -> None:
    sid = "budget-drag-20"
    rows = _session_lines_200(sid)
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(_make_200_caption_window(qapp, learner, rows)) as win,
    ):
        _wire_all_archive_rows(win, history, sid)
        # Line 102 + 103 form a multi-caption sentence; extend once so >20 words are visible in context.
        finished = win._finished_lines()
        strip = win.open_save_strip(finished[101].key)
        assert isinstance(strip, SaveStripWidget)
        strip.prev_line_button.click()
        strip.next_line_button.click()
        qapp.processEvents()
        bar = strip.word_bar
        assert len(bar._word_rects) >= 22

        word_centers = [rect.center() for _, rect in bar._word_rects]
        # Drag end handle across 20 words, then start handle across 20 words.
        drag_targets_end = list(reversed(word_centers[2:22]))
        drag_targets_start = list(word_centers[0:20])

        def take() -> Sampled:
            collecting = gc.isenabled()
            gc.disable()
            try:
                warm_runs: list[float] = []
                # Warm up one drag cycle.
                _mouse(
                    bar,
                    QEvent.Type.MouseButtonPress,
                    bar._end_handle.center(),
                    held=True,
                )
                for pt in drag_targets_end[:5]:
                    t0 = time.perf_counter()
                    _mouse(bar, QEvent.Type.MouseMove, pt, held=True)
                    bar.repaint()
                    qapp.processEvents()
                    warm_runs.append((time.perf_counter() - t0) * 1000.0)
                _mouse(
                    bar, QEvent.Type.MouseButtonRelease, drag_targets_end[4], held=False
                )
                qapp.processEvents()

                # Reset selection to cover all 22 context words before timed drags.
                strip.state.set_start(bar._word_rects[0][0].index)
                strip.state.set_end(bar._word_rects[21][0].index)
                strip._sync_ui(request_translation=False)
                qapp.processEvents()

                runs: list[float] = []
                # 10 steps dragging end handle backward, then 10 steps forward (20 steps).
                end_path = [*drag_targets_end[:10], *reversed(drag_targets_end[:10])]
                _mouse(
                    bar,
                    QEvent.Type.MouseButtonPress,
                    bar._end_handle.center(),
                    held=True,
                )
                for pt in end_path:
                    t0 = time.perf_counter()
                    _mouse(bar, QEvent.Type.MouseMove, pt, held=True)
                    bar.repaint()
                    qapp.processEvents()
                    runs.append((time.perf_counter() - t0) * 1000.0)
                _mouse(bar, QEvent.Type.MouseButtonRelease, end_path[-1], held=False)
                qapp.processEvents()

                # 10 steps dragging start handle forward, then 10 steps backward (20 steps).
                start_path = [
                    *drag_targets_start[1:11],
                    *reversed(drag_targets_start[0:10]),
                ]
                _mouse(
                    bar,
                    QEvent.Type.MouseButtonPress,
                    bar._start_handle.center(),
                    held=True,
                )
                for pt in start_path:
                    t0 = time.perf_counter()
                    _mouse(bar, QEvent.Type.MouseMove, pt, held=True)
                    bar.repaint()
                    qapp.processEvents()
                    runs.append((time.perf_counter() - t0) * 1000.0)
                _mouse(bar, QEvent.Type.MouseButtonRelease, start_path[-1], held=False)
                qapp.processEvents()

                sample = Sampled(tuple(runs), tuple(warm_runs))
                print(f"\nhandle_drag_20_words: {sample.describe()}")
                return sample
            finally:
                if collecting:
                    gc.enable()

        last_sample: list[Sampled] = []

        def tracked_take() -> Sampled:
            sample = take()
            last_sample.append(sample)
            return sample

        within(SAVE_STRIP_DRAG_STEP, tracked_take)
        if not budgets_not_judged():
            machine = machine_for_budgets()
            factor = machine.timing_factor if machine is not None else 1.0
            assert last_sample[-1].longest < SAVE_STRIP_DRAG_STEP_MAX_MS * factor


@pytest.mark.timing
def test_save_strip_inline_edit_apply_within_budget(
    qapp: QApplication,
) -> None:
    sid = "budget-edit-200"
    rows = _session_lines_200(sid)
    with (
        closing(_MemoryLearning()) as learner,
        closing(_live_history(sid, rows)) as history,
        closing(_make_200_caption_window(qapp, learner, rows)) as win,
    ):
        _wire_all_archive_rows(win, history, sid)
        finished = win._finished_lines()
        strip = win.open_save_strip(finished[100].key)
        assert isinstance(strip, SaveStripWidget)
        qapp.processEvents()

        edits = [
            f"Edited caption variant {i} with several clear spoken words today."
            for i in range(9)
        ]

        def prepare(idx: int) -> None:
            strip.open_inline_edit()
            strip.edit_original.setText(edits[idx % len(edits)])
            qapp.processEvents()

        def apply_edit(_idx: int) -> None:
            strip.edit_apply_button.click()
            strip.repaint()

        def take() -> Sampled:
            sample = _measure(qapp, 7, apply_edit, before_each=prepare)
            print(f"\ninline_edit_apply_200: {sample.describe()}")
            return sample

        within(SAVE_STRIP_INLINE_EDIT, take)
        assert strip.state.selected_original() == edits[6 % len(edits)]
