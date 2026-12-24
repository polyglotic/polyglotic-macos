"""Regression tests for top-aligned transcript search matches and jump-to-line."""

from __future__ import annotations

from dataclasses import asdict, replace
from datetime import UTC, datetime

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui_next.history_seed import chinese_video, history_archive
from tests.ui_next.made_up import EN, finished_updates
from tests.ui_next.test_side_panel import Session
from tests.ui_next.test_transcript_window import DISCORD
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import CaptionKind, Clause
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ui.theme import MARGIN, palette
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.transcript_canvas import (
    PAD,
    TranscriptColors,
)
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.contrast import contrast
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices


def _seed_grammar_lines(feed, count: int = 24) -> None:
    for idx, update in enumerate(finished_updates(count)):
        text = (
            f"Study grammar rule {idx} today."
            if idx in (2, 6)
            else f"Ordinary line number {idx} spoken clearly."
        )
        feed(replace(update, clauses=(Clause(text),)))


def _transcript_with_grammar() -> Transcript:
    found = Transcript(APP, EN, mic=MIC)
    _seed_grammar_lines(found.apply)
    return found


def test_side_panel_search_top_aligns_and_jumps_on_click_and_enter(
    qapp: QApplication,
) -> None:
    session = Session(qapp)
    try:
        _seed_grammar_lines(session.feed)
        panel = session.open()
        panel.select_tab("transcript")
        panel.resize(380, 520)
        panel.search.setText("grammar")
        qapp.processEvents()
        panel.canvas.repaint()

        assert len(panel.model.lines) == 2
        key_first, key_second = (line.key for line in panel.model.lines)
        # Matches sit directly below search status at top (not bottom-pinned).
        assert panel.canvas.placed
        assert panel.canvas.placed[0][1].top() <= PAD + 24

        # Clicking a match card clears search, restores context, pauses follow, flashes.
        second_rect = next(
            rect for line, rect in panel.canvas.placed if line.key == key_second
        )
        QTest.mouseClick(
            panel.canvas,
            Qt.MouseButton.LeftButton,
            pos=second_rect.center().toPoint(),
        )
        qapp.processEvents()
        assert panel.search.text() == ""
        assert len(panel.model.lines) == 24
        assert not panel.model.scroll.following
        assert panel.model.scroll.anchor is not None
        assert panel.model.scroll.anchor.key == key_second
        assert panel.canvas.focused_line == key_second
        assert panel.canvas._state.flash_key == key_second

        # New live caption after jumping does not yank auto-follow back down.
        latest = list(finished_updates(25))[-1]
        session.feed(
            replace(
                latest,
                kind=CaptionKind.FINISHED,
                clauses=(Clause("Brand new live line"),),
            )
        )
        qapp.processEvents()
        assert not panel.model.scroll.following
        assert panel.model.scroll.anchor.key == key_second

        # Word lookup clicks must NOT jump or clear search.
        panel.search.setText("grammar")
        qapp.processEvents()
        panel.canvas.repaint()
        panel.canvas._input.last_click_was_word = True
        try:
            panel.canvas.line_clicked.emit(key_second)
        finally:
            panel.canvas._input.last_click_was_word = False
        qapp.processEvents()
        assert panel.search.text() == "grammar"
        assert len(panel.model.lines) == 2

        # Drag-selecting text on a match must NOT jump or clear search.
        first_rect = next(
            rect for line, rect in panel.canvas.placed if line.key == key_first
        )
        start = first_rect.topLeft().toPoint()
        end = first_rect.bottomRight().toPoint()
        QTest.mousePress(panel.canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(panel.canvas, end)
        QTest.mouseRelease(panel.canvas, Qt.MouseButton.LeftButton, pos=end)
        qapp.processEvents()
        assert panel.search.text() == "grammar"
        assert len(panel.model.lines) == 2

        # Pressing Enter in search jumps straight to the first match.
        QTest.keyClick(panel.search, Qt.Key.Key_Return)
        qapp.processEvents()
        assert panel.search.text() == ""
        assert len(panel.model.lines) == 25
        assert not panel.model.scroll.following
        assert panel.model.scroll.anchor.key == key_first
        assert panel.canvas.focused_line == key_first
        assert panel.canvas._state.flash_key == key_first
    finally:
        session.close()


def test_transcript_window_search_top_aligns_and_jumps_on_click_and_enter(
    qapp: QApplication,
) -> None:
    window = TranscriptWindow(
        "Discord.exe", _transcript_with_grammar(), DISCORD, TranscriptChoices()
    )
    window.resize(700, 520)
    window.show()
    window._strip.build_secondary_controls()
    qapp.processEvents()
    try:
        window.search.setText("grammar")
        qapp.processEvents()
        window.list.repaint()

        assert len(window.transcript.lines) == 2
        key_first, key_second = (line.key for line in window.transcript.lines)
        assert window.list.placed
        assert window.list.placed[0][1].top() <= PAD + 24

        # Click second match -> clears search, restores all 24 lines, pauses follow.
        second_rect = next(
            rect for line, rect in window.list.placed if line.key == key_second
        )
        QTest.mouseClick(
            window.list,
            Qt.MouseButton.LeftButton,
            pos=second_rect.center().toPoint(),
        )
        qapp.processEvents()
        assert window.search.text() == ""
        assert len(window.transcript.lines) == 24
        assert not window.transcript.scroll.following
        assert window.transcript.scroll.anchor is not None
        assert window.transcript.scroll.anchor.key == key_second
        assert window.list.focused_line == key_second
        assert window.list._state.flash_key == key_second

        # Word lookup click must NOT jump.
        window.search.setText("grammar")
        qapp.processEvents()
        window.list._input.last_click_was_word = True
        try:
            window.list.line_clicked.emit(key_second)
        finally:
            window.list._input.last_click_was_word = False
        qapp.processEvents()
        assert window.search.text() == "grammar"
        assert len(window.transcript.lines) == 2

        # Pressing Enter jumps to the first match.
        QTest.keyClick(window.search, Qt.Key.Key_Return)
        qapp.processEvents()
        assert window.search.text() == ""
        assert len(window.transcript.lines) == 24
        assert not window.transcript.scroll.following
        assert window.transcript.scroll.anchor.key == key_first
        assert window.list.focused_line == key_first
        assert window.list._state.flash_key == key_first
    finally:
        window.close()


def test_match_highlight_keeps_readable_contrast_in_dark_and_light(
    qapp: QApplication,
) -> None:
    window = TranscriptWindow(
        "Discord.exe", _transcript_with_grammar(), DISCORD, TranscriptChoices()
    )
    previous = style.current()
    try:
        dark = style.Theme(tokens=dict(style.MARGIN_DARK), dark=True)
        light = style.Theme(asdict(palette("light")), MARGIN.heading_family, dark=False)
        for theme in (dark, light):
            style.use(theme)
            colors = TranscriptColors.of(theme)
            window.list.colors = colors
            window.list._state.refresh_palette()
            fmt = window.list._paint.format("match", colors.marker)
            fg = fmt.foreground().color().name()
            bg = fmt.background().color().name()
            assert contrast(fg, bg) >= 4.5, f"{theme.dark}: {fg} on {bg}"
    finally:
        style.use(previous)
        window.close()


def test_session_page_find_keeps_full_context_and_cycles_matches(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    header = chinese_video(
        "s1",
        "Grammar review",
        datetime(2026, 12, 22, 10, 0, tzinfo=UTC),
        minutes=5,
        source="Browser",
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                idx,
                header.started_at,
                (
                    f"Study grammar rule {idx}"
                    if idx in (2, 6)
                    else f"Ordinary line {idx}"
                ),
                "",
                spoken_language="en",
            )
            for idx in range(1, 10)
        ],
    )
    page = SessionPage(archive, header)
    page.resize(900, 600)
    page.show()
    qapp.processEvents()
    try:
        page.find_box.setText("grammar")
        qapp.processEvents()
        assert page.transcript.count() == 9
        assert page._nav.found_key == 2
        QTest.keyClick(page.find_box, Qt.Key.Key_Return)
        qapp.processEvents()
        assert page._nav.found_key == 6
    finally:
        page.close()
        archive.close()
