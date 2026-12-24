"""Regression tests for session title inline edit, History menu, and Ctrl+F find."""

from __future__ import annotations

from datetime import UTC, datetime

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui_next.history_seed import chinese_video, history_archive
from tests.ui_next.test_side_panel import Session
from tests.ui_next.test_transcript_window import DISCORD, made_up

from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.session_chrome import SessionHeaderBar
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices


def test_session_title_enter_focus_out_and_escape(qapp: QApplication) -> None:
    saved: list[str] = []
    header = SessionHeaderBar(
        "Original title",
        "Today",
        can_export=True,
        on_back=lambda: None,
        on_export=lambda: None,
        on_more=lambda: None,
        on_rename=saved.append,
    )
    header.show()
    header.activateWindow()
    qapp.processEvents()
    try:
        # Enter commits exactly once and clears focus cleanly.
        header.focus_title()
        assert header.title.hasFocus()
        header.title.setText("Renamed via Enter")
        QTest.keyClick(header.title, Qt.Key.Key_Return)
        qapp.processEvents()
        assert saved == ["Renamed via Enter"]
        assert not header.title.hasFocus()

        # Esc reverts without saving and clears focus cleanly.
        header.focus_title()
        header.title.setText("Should revert")
        QTest.keyClick(header.title, Qt.Key.Key_Escape)
        qapp.processEvents()
        assert header.title.text() == "Renamed via Enter"
        assert not header.title.hasFocus()
        assert saved == ["Renamed via Enter"]

        # Clicking away (focusOut) commits once.
        header.focus_title()
        header.title.setText("Renamed via blur")
        header.title.clearFocus()
        qapp.processEvents()
        assert saved == ["Renamed via Enter", "Renamed via blur"]
        assert not header.title.hasFocus()
    finally:
        header.close()


def test_history_row_context_menu_includes_rename_and_opens_editor(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    header = chinese_video(
        "s1",
        "First session",
        datetime(2026, 12, 22, 10, 0, tzinfo=UTC),
        minutes=5,
        source="Browser",
    )
    archive.add_session(header)
    page = HistoryPage(archive)
    page.resize(900, 700)
    page.show()
    qapp.processEvents()
    try:
        menu = page._build_row_menu("s1")
        actions = {action.text(): action for action in menu.actions() if action.text()}
        assert "Open" in actions
        assert "Rename" in actions
        assert "Delete" in actions
        actions["Rename"].trigger()
        qapp.processEvents()
        assert page._editing is True
    finally:
        page.close()
        archive.close()


def test_ctrl_f_focuses_and_selects_find_in_side_panel_and_transcript(
    qapp: QApplication,
) -> None:
    session = Session(qapp)
    try:
        panel = session.open()
        panel.search.setText("hello")
        panel.select_tab("saved")
        panel.activateWindow()
        qapp.processEvents()
        QTest.keyClick(panel, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert panel.controls.tab == "transcript"
        assert panel.search.isVisible()
        assert panel.search.hasFocus()
        assert panel.search.selectedText() == "hello"
    finally:
        session.close()

    window = TranscriptWindow("Discord.exe", made_up(2), DISCORD, TranscriptChoices())
    window.resize(700, 500)
    window.show()
    window.activateWindow()
    qapp.processEvents()
    try:
        QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert window.search.isVisible()
        assert window.search.hasFocus()
        window.search.setText("world")
        window.list.setFocus()
        QTest.keyClick(window, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert window.search.hasFocus()
        assert window.search.selectedText() == "world"
    finally:
        window.close()
