"""Regression tests for Save Strip windowed loading, lazy expansion, and drag caching."""

from __future__ import annotations

from contextlib import closing

from PySide6.QtCore import QEvent, QPointF, Qt, QTimeZone
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_save_strip import (
    _live_history,
    _MemoryLearning,
    _session_header,
)
from tests.ui_next.test_save_strip_budgets import (
    _session_lines_200,
)

from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.save_strip_hosts import open_session_page_strip
from polyglotic_desktop.ui_next.session_page import SessionPage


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


def test_session_page_open_windows_archive_reads_and_expands_lazily(
    qapp: QApplication,
) -> None:
    sid = "win-lazy-sp"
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
        # Open on line 100 (punctuated single-caption sentence).
        strip = open_session_page_strip(page, line_key=100)
        qapp.processEvents()
        assert isinstance(strip, SaveStripWidget)
        # Only target + 1 neighbour on each side converted (far below 200).
        assert len(strip.state.lines) <= 6
        assert strip.prev_line_button.isEnabled()
        assert strip.next_line_button.isEnabled()

        # Expanding across 4 previous lines and 4 next lines loads neighbours on demand.
        for _ in range(4):
            strip.prev_line_button.click()
        for _ in range(4):
            strip.next_line_button.click()
        qapp.processEvents()
        assert strip.state.caption_count == 9
        assert strip.state.start_word.line_key == 96
        assert strip.state.end_word.line_key == 104
        assert strip.state.clip_span() == (rows[95].start_ms, rows[103].end_ms)

        # Inline edit + Undo after lazy prepend and append restores exact bounds.
        before_text = strip.state.selected_original()
        edited = "One two three four five six seven eight nine ten."
        strip.open_inline_edit()
        strip.edit_original.setText(edited)
        strip.edit_apply_button.click()
        qapp.processEvents()
        assert strip.state.selected_original() == edited
        assert strip.state.can_undo_edit
        assert strip.undo_edit()
        qapp.processEvents()
        assert strip.state.selected_original() == before_text

        # Confirm save records every lazily expanded occurrence.
        strip.save_button.click()
        qapp.processEvents()
        (saved,) = learner.vocabulary.sentences
        assert saved.original == before_text
        assert (saved.clip_start_ms, saved.clip_end_ms) == (
            rows[95].start_ms,
            rows[103].end_ms,
        )


def test_lazy_expansion_reaches_real_session_edges_and_disables_buttons(
    qapp: QApplication,
) -> None:
    sid = "win-lazy-edges"
    rows = _session_lines_200(sid)[:8]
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
        strip = open_session_page_strip(page, line_key=4)
        qapp.processEvents()
        assert strip is not None
        assert len(strip.state.lines) <= 4
        assert strip.prev_line_button.isEnabled()
        assert strip.next_line_button.isEnabled()

        for _ in range(len(rows) + 2):
            if not strip.prev_line_button.isEnabled():
                break
            strip.prev_line_button.click()
        assert strip.state.touched_lines()[0].line_number == 1
        assert not strip.prev_line_button.isEnabled()

        for _ in range(len(rows) + 2):
            if not strip.next_line_button.isEnabled():
                break
            strip.next_line_button.click()
        assert strip.state.touched_lines()[-1].line_number == 8
        assert not strip.next_line_button.isEnabled()
        assert strip.state.caption_count == 8


def test_handle_drag_reuses_cached_layout_and_loads_next_context_on_release(
    qapp: QApplication,
) -> None:
    sid = "win-drag-cache"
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
        strip = open_session_page_strip(page, line_key=100)
        qapp.processEvents()
        assert isinstance(strip, SaveStripWidget)
        bar = strip.word_bar
        assert bar._word_widths

        # Drag start handle across words into the greyed-out previous caption (line 99).
        first_ctx_word, first_ctx_rect = bar._word_rects[0]
        assert first_ctx_word.line_key == 99
        initial_geom = strip.geometry()
        initial_layout_key = bar._layout_key
        initial_rect_ids = [id(rect) for _, rect in bar._word_rects]
        cached_words_before = dict(bar._word_widths)

        _mouse(bar, QEvent.Type.MouseButtonPress, bar._start_handle.center(), held=True)
        for _, rect in reversed(bar._word_rects[:10]):
            _mouse(bar, QEvent.Type.MouseMove, rect.center(), held=True)
        # During drag, context range stays frozen and cached word rects are reused in place.
        assert bar._layout_key == initial_layout_key
        assert [id(rect) for _, rect in bar._word_rects] == initial_rect_ids
        assert bar._word_widths == cached_words_before
        assert strip.state.start_word.line_key == 99
        assert strip.geometry().width() == initial_geom.width()

        # Releasing mouse lazily loads line 98 as the new greyed-out previous context.
        _mouse(bar, QEvent.Type.MouseButtonRelease, first_ctx_rect.center(), held=False)
        qapp.processEvents()
        assert strip.state.lines[0].line_key == 98
        assert strip.state.start_word.line_key == 99
