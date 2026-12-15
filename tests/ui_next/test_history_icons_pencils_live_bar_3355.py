"""Track C (3355 / DECISIONS #386): History icons, inline edit pencils, clear
View original/Show edited toggle, and pulsing/clickable Live bar."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QByteArray, QPoint, QSize, Qt, QTimeZone
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLineEdit,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.theme import MARGIN
from polyglotic_desktop.ui_next import live_strip as live_strip_module
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.line_actions import LineActionKey
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.transcript_controls import TranscriptLineActions

NOW = datetime(2026, 12, 16, 1, 30, tzinfo=UTC)
UTC_ZONE = QTimeZone(QByteArray(b"UTC"))


def _theme(dark: bool) -> style.Theme:
    palette = MARGIN.dark if dark else MARGIN.light
    return style.Theme(palette.__dict__, MARGIN.heading_family, dark=dark)


def _archive(tmp_path: Path) -> SqliteHistory:
    return SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )


def _seed_session(
    archive: SqliteHistory,
    session_id: str,
    title: str,
    lines: list[tuple[str, str]],
) -> SessionHeader:
    started = (NOW - timedelta(hours=1)).isoformat()
    ended = (NOW - timedelta(minutes=30)).isoformat()
    header = SessionHeader(
        session_id,
        started,
        ended,
        "video",
        "Video player",
        "es,en",
        title,
        "",
        True,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                session_id,
                idx,
                (NOW - timedelta(minutes=59 - idx)).isoformat(),
                original,
                translation,
                spoken_language="es",
            )
            for idx, (original, translation) in enumerate(lines, start=1)
        ],
    )
    return header


def _show_history(archive: SqliteHistory) -> HistoryPage:
    page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
    page.resize(1000, 680)
    page.show()
    QApplication.processEvents()
    return page


def _hover_row(page: HistoryPage, session_id: str) -> None:
    row = next(
        page.list.item(i)
        for i in range(page.list.count())
        if page.list.item(i).data(Qt.ItemDataRole.UserRole) == session_id
    )
    pos = page.list.visualItemRect(row).center()
    QTest.mouseMove(page.list.viewport(), pos - QPoint(4, 1))
    QTest.mouseMove(page.list.viewport(), pos)
    QApplication.processEvents()


def test_session_header_back_and_export_have_theme_aware_icons(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Req 1: SessionHeaderBar Back & Export have crisp glyphs that follow Light/Dark theme."""
    assert hasattr(Glyph, "BACK")
    assert hasattr(Glyph, "EXPORT")
    archive = _archive(tmp_path)
    _seed_session(archive, "s1", "Morning lesson", [("hola", "hello")])
    previous = style.current()
    style.use(_theme(dark=True))
    page = _show_history(archive)
    try:
        assert page.open_session("s1")
        session = page.session
        assert session is not None
        QApplication.processEvents()

        assert session.back.text() == "Back"
        assert session.back.property("kind") == "quiet"
        assert not session.back.icon().isNull()

        assert session.save_button.text() == "Export"
        assert not session.save_button.icon().isNull()

        assert not session.pop_out_button.icon().isNull()

        dark_back = session.back.icon().pixmap(QSize(16, 16)).toImage()
        dark_export = session.save_button.icon().pixmap(QSize(16, 16)).toImage()

        light_theme = _theme(dark=False)
        style.use(light_theme)
        session.set_theme(light_theme)
        QApplication.processEvents()

        light_back = session.back.icon().pixmap(QSize(16, 16)).toImage()
        light_export = session.save_button.icon().pixmap(QSize(16, 16)).toImage()

        assert dark_back != light_back
        assert dark_export != light_export
    finally:
        page.close()
        archive.close()
        style.use(previous)


def test_inline_edit_pencils_sit_beside_history_and_session_titles(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Req 2: Edit pencil sits directly beside the title on History rows AND Session header."""
    archive = _archive(tmp_path)
    _seed_session(archive, "s1", "Morning review", [("hola", "hello")])
    page = _show_history(archive)
    try:
        _hover_row(page, "s1")
        rename_btn = page.tile_actions.rename_button
        assert rename_btn.isVisible()
        assert rename_btn.glyph is Glyph.EDIT

        # Rename pencil must NOT be detached inside the far-right HistoryTileActions cluster.
        assert rename_btn not in page.tile_actions.findChildren(QAbstractButton)
        assert rename_btn.parentWidget() is page.list.viewport()
        # With a short title on a 1000px list, the pencil sits well to the left of the trailing cluster.
        assert rename_btn.geometry().right() + 40 < page.tile_actions.geometry().left()

        # Clicking the inline pencil renames the History row cleanly.
        QTest.mouseClick(rename_btn, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(editor, "Edited inline")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        QApplication.processEvents()
        saved = archive.get_session("s1")
        assert saved is not None and saved.title == "Edited inline"

        # Now open the session and verify the inline pencil sits right beside the header title text.
        assert page.open_session("s1")
        session = page.session
        assert session is not None
        QApplication.processEvents()

        edit_title = session.edit_title_button
        assert isinstance(edit_title, GlyphButton)
        assert edit_title.isVisible()
        assert edit_title.glyph is Glyph.EDIT

        title_geo = session.title.geometry()
        pencil_geo = edit_title.geometry()
        # Pencil sits directly to the right of the title text (not detached at the far right edge).
        assert 0 <= pencil_geo.left() - title_geo.right() <= 20
        assert pencil_geo.right() < session.width() - 200
        # Vertically aligned on the same title line.
        assert abs(pencil_geo.center().y() - title_geo.center().y()) <= 6

        # Clicking the session header pencil focuses & selects the title for inline rename.
        QTest.mouseClick(edit_title, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert session.title.hasFocus()
        assert session.title.selectedText() == "Edited inline"
        QTest.keyClicks(session.title, "Session title updated")
        QTest.keyClick(session.title, Qt.Key.Key_Return)
        QApplication.processEvents()
        updated = archive.get_session("s1")
        assert updated is not None and updated.title == "Session title updated"
    finally:
        page.close()
        archive.close()


def test_session_page_moves_edit_to_per_caption_inline_pencil(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Req 3: Remove bottom-bar Edit button; add per-caption inline Edit pencil."""
    archive = _archive(tmp_path)
    _seed_session(
        archive,
        "s1",
        "Dialogue",
        [("primera frase", "first line"), ("segunda frase", "second line")],
    )
    page = _show_history(archive)
    try:
        assert page.open_session("s1")
        session = page.session
        assert session is not None
        QApplication.processEvents()

        # Bottom bar Edit button is gone.
        assert not hasattr(session, "edit_line")
        bottom_edit_buttons = [
            b
            for b in session.findChildren(QPushButton)
            if b.text() == "Edit" and b.isVisible()
        ]
        assert bottom_edit_buttons == []

        # Hovering caption #2 reveals the inline action pill with Edit pencil beside Save/Play/Copy.
        row2 = session.transcript.item(1)
        pos2 = session.transcript.visualItemRect(row2).center()
        QTest.mouseMove(session.transcript, pos2 - QPoint(3, 1))
        QTest.mouseMove(session.transcript, pos2)
        QApplication.processEvents()

        pill = session.transcript.findChild(TranscriptLineActions)
        assert pill is not None and pill.isVisible()
        assert LineActionKey.EDIT in pill.buttons
        edit_btn = pill.buttons[LineActionKey.EDIT]
        assert edit_btn.isVisible()
        assert edit_btn.glyph is Glyph.EDIT

        # Clicking the inline pencil opens the editor for that exact second caption line.
        QTest.mouseClick(edit_btn, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert session.editor.isVisible()
        assert session.editor_original.text() == "segunda frase"
        session.editor_original.setText("segunda frase corregida")
        session.save_edit.click()
        QApplication.processEvents()

        stored = archive.lines_after("s1", None, limit=10)
        assert stored[0].edited_original is None
        assert stored[1].edited_original == "segunda frase corregida"

        # Keyboard shortcut E still opens the inline editor on the selected line.
        session.transcript.setCurrentRow(0)
        session.transcript.setFocus()
        QTest.keyClick(session.transcript, Qt.Key.Key_E)
        QApplication.processEvents()
        assert session.editor.isVisible()
        assert session.editor_original.text() == "primera frase"
    finally:
        page.close()
        archive.close()


def test_view_original_toggle_hidden_on_unedited_and_clear_on_edited(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Req 4: Hide toggle completely on unedited lines; show View original / Show edited on edited."""
    archive = _archive(tmp_path)
    header = _seed_session(
        archive,
        "s1",
        "Edits check",
        [("linea uno", "line one"), ("linea dos", "line two")],
    )
    archive.edit_line(
        "s1", 2, "linea dos corregida", "line two fixed", header.started_at
    )

    page = _show_history(archive)
    try:
        assert page.open_session("s1")
        session = page.session
        assert session is not None
        QApplication.processEvents()

        # Hidden initially before selection.
        assert not session.show_as_heard.isVisible()

        # Selecting an unedited line keeps the button completely hidden (never visible & disabled).
        session.transcript.setCurrentRow(0)
        QApplication.processEvents()
        assert not session.show_as_heard.isVisible()

        # Selecting an edited line reveals the toggle with clear "View original" wording.
        session.transcript.setCurrentRow(1)
        QApplication.processEvents()
        assert session.show_as_heard.isVisible()
        assert session.show_as_heard.isEnabled()
        assert session.show_as_heard.text() == "View original"

        # Clicking toggles to original heard text and updates label to "Show edited".
        QTest.mouseClick(session.show_as_heard, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert "linea dos" in session.transcript.item(1).text()
        assert "corregida" not in session.transcript.item(1).text()
        assert session.show_as_heard.text() == "Show edited"

        # Clicking again returns to the edited text and "View original".
        QTest.mouseClick(session.show_as_heard, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert "linea dos corregida" in session.transcript.item(1).text()
        assert session.show_as_heard.text() == "View original"

        # Selecting back to the unedited line hides it again.
        session.transcript.setCurrentRow(0)
        QApplication.processEvents()
        assert not session.show_as_heard.isVisible()
    finally:
        page.close()
        archive.close()


def test_live_bar_and_sidebar_strip_pulse_and_show_return_affordance(
    qapp: QApplication,
) -> None:
    """Req 5: LiveSessionBar & SidebarLiveStrip pulse cleanly when visible, stop when hidden,
    and show explicit 'Return to captions' clickable affordance."""
    previous = style.current()
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_page("settings", "Settings", QWidget(), place="foot")
    window.add_page("study", "Study", QWidget(), place=None)
    window.resize(1000, 680)
    window.show()
    QApplication.processEvents()
    try:
        assert not window.live_bar.isVisible()
        assert not window.live_bar.pulsing
        assert not window.live_strip.isVisible()
        assert not window.live_strip.pulsing

        window.set_live_sessions((("system", "PC audio", ""),))
        window.go_to("settings")
        QApplication.processEvents()

        assert window.live_bar.isVisible()
        assert window.live_strip.isVisible()
        assert window.live_bar.pulsing
        assert window.live_strip.pulsing
        assert window.live_bar.return_cue_text == "Return to captions"

        # Verify Light and Dark theme repaints succeed cleanly.
        for dark in (True, False):
            window.set_theme(_theme(dark=dark))
            QApplication.processEvents()
            assert not window.live_bar.grab().isNull()
            assert not window.live_strip.grab().isNull()

        # Navigating to Study hides live_bar and stops its pulse timer cleanly.
        window.go_to("study")
        QApplication.processEvents()
        assert not window.live_bar.isVisible()
        assert not window.live_bar.pulsing
        assert window.live_strip.isVisible()
        assert window.live_strip.pulsing

        # Reduced-motion disables pulsing without hiding the bar.
        window.go_to("settings")
        QApplication.processEvents()
        assert window.live_bar.pulsing
        window.live_bar.set_reduced_motion(True)
        window.live_strip.set_reduced_motion(True)
        assert not window.live_bar.pulsing
        assert not window.live_strip.pulsing

        # Clearing live sessions hides both and leaves zero active pulse timers.
        window.live_bar.set_reduced_motion(False)
        window.live_strip.set_reduced_motion(False)
        window.set_live_sessions(())
        QApplication.processEvents()
        assert not window.live_bar.isVisible()
        assert not window.live_strip.isVisible()
        assert not window.live_bar.pulsing
        assert not window.live_strip.pulsing
    finally:
        window.close()
        style.use(previous)


def test_live_bar_and_sidebar_strip_respect_os_reduced_motion(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M1 (3358): LiveSessionBar & SidebarLiveStrip stay static when OS ReducedMotion is active."""
    reduced = True
    accessibility = SimpleNamespace(
        motionPreference=lambda: (
            Qt.MotionPreference.ReducedMotion
            if reduced
            else Qt.MotionPreference.NoPreference
        )
    )
    hints = SimpleNamespace(accessibility=lambda: accessibility)
    monkeypatch.setattr(
        live_strip_module,
        "QGuiApplication",
        SimpleNamespace(styleHints=lambda: hints),
    )

    previous = style.current()
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_page("settings", "Settings", QWidget(), place="foot")
    window.resize(1000, 680)
    window.show()
    QApplication.processEvents()
    try:
        # 1. Showing live indicators while OS ReducedMotion is active stays static without set_reduced_motion(True).
        window.set_live_sessions((("system", "PC audio", ""),))
        window.go_to("settings")
        QApplication.processEvents()

        assert window.live_bar.isVisible()
        assert window.live_strip.isVisible()
        assert window.live_bar._pulse.active is False
        assert window.live_strip._pulse.active is False
        assert window.live_bar._pulse.phase == 0.5
        assert window.live_strip._pulse.phase == 0.5

        # 2. When OS ReducedMotion turns off, showing/syncing starts pulsing; turning it back on stops on tick.
        reduced = False
        window.live_bar.hide()
        window.live_strip.hide()
        QApplication.processEvents()
        window.live_bar.show()
        window.live_strip.show()
        QApplication.processEvents()

        assert window.live_bar._pulse.active is True
        assert window.live_strip._pulse.active is True

        reduced = True
        QTest.qWait(live_strip_module.LIVE_DOT_PULSE_MS.value * 3)
        QApplication.processEvents()

        assert window.live_bar._pulse.active is False
        assert window.live_strip._pulse.active is False
        assert window.live_bar._pulse.phase == 0.5
        assert window.live_strip._pulse.phase == 0.5
    finally:
        window.close()
        style.use(previous)
