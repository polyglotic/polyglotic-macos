"""Per-tile History session actions on hover, focus, and keyboard (2882)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QPoint,
    QPointF,
    QRect,
    Qt,
    QTimer,
    QTimeZone,
)
from PySide6.QtGui import QColor, QKeySequence, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QToolTip,
)
from tools.ui_lab.checks import tab_order

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.history_page import (
    TILE_GAP_Y_PX,
    TILE_PAD_X_PX,
    TILE_PAD_Y_PX,
    HistoryPage,
)
from polyglotic_desktop.ui_next.toast import current_toast, hide_toast
from polyglotic_desktop.ui_next.views.history_tiles import TILE_ACTION_INSET_PX

NOW = datetime(2026, 12, 10, 18, tzinfo=UTC)
UTC_ZONE = QTimeZone(b"UTC")


def _archive(tmp_path: Path, retention: Retention | None = None) -> SqliteHistory:
    return SqliteHistory(
        tmp_path / "history.db", rules=retention or Retention(KeepFor.FOREVER), now=NOW
    )


def _add_session(
    archive: SqliteHistory,
    session_id: str,
    started: datetime,
    title: str,
    *,
    source: str = "Video Player",
    languages: str = "es, en",
    keep: bool = True,
    lines: list[tuple[str, str]] | None = None,
) -> SessionHeader:
    header = SessionHeader(
        session_id,
        started.isoformat(),
        (started + timedelta(minutes=5)).isoformat(),
        "video",
        source,
        languages,
        title,
        "",
        keep,
    )
    archive.add_session(header)
    if lines:
        archive.add_lines(
            header,
            [
                SessionLine(
                    session_id,
                    index,
                    (started + timedelta(seconds=index)).isoformat(),
                    text,
                    "",
                    spoken_language=lang,
                    source_id=source,
                )
                for index, (text, lang) in enumerate(lines, start=1)
            ],
        )
    return header


def _show(page: HistoryPage) -> HistoryPage:
    page.setStyleSheet(style.stylesheet(style.Theme()))
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()
    return page


def _row(page: HistoryPage, session_id: str) -> QListWidgetItem:
    for row in range(page.list.count()):
        item = page.list.item(row)
        if item.data(Qt.ItemDataRole.UserRole) == session_id:
            return item
    raise AssertionError(f"missing row {session_id}")


def _hover_row(page: HistoryPage, item: QListWidgetItem) -> None:
    pos = page.list.visualItemRect(item).center()
    viewport = page.list.viewport()
    move = QMouseEvent(
        QEvent.Type.MouseMove,
        QPointF(pos),
        QPointF(viewport.mapToGlobal(pos)),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(viewport, move)
    QApplication.processEvents()


def _flush() -> None:
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _confirm_delete(prompts: list[str] | None = None) -> None:
    def accept() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            if prompts is not None:
                prompts.append(dialog.text())
            delete = next(
                (
                    btn
                    for btn in dialog.buttons()
                    if dialog.buttonRole(btn) == QMessageBox.ButtonRole.DestructiveRole
                ),
                None,
            )
            assert delete is not None
            delete.click()

    QTimer.singleShot(0, accept)


def test_history_has_no_universal_action_bar_and_actions_live_inside_the_tile(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _archive(tmp_path)
    _add_session(archive, "one", NOW - timedelta(hours=1), "Morning review")
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        assert not hasattr(page, "rename")
        assert not hasattr(page, "delete")
        assert not hasattr(page, "keep")
        outside = [
            button.accessibleName() or button.text()
            for button in page.findChildren(QAbstractButton)
            if not page.list.viewport().isAncestorOf(button)
        ]
        assert not ({"Rename", "Delete", "Keep", "Open"} & set(outside))
        assert not page.tile_actions.isVisible()

        # Hovering a day header never reveals session actions.
        _hover_row(page, page.list.item(0))
        assert not page.tile_actions.isVisible()

        # Hovering a session tile reveals its actions inside that tile's rect.
        tile = _row(page, "one")
        _hover_row(page, tile)
        assert page.tile_actions.isVisible()
        assert page.tile_actions.session_id == "one"
        assert page.list.visualItemRect(tile).contains(page.tile_actions.geometry())
        assert page.tile_actions.open_button.isVisible()
        assert page.tile_actions.rename_button.isVisible()
        assert page.tile_actions.delete_button.isVisible()
        assert not page.tile_actions.keep_button.isVisible()
    finally:
        page.close()
        archive.close()


def test_hovering_another_tile_acts_on_the_hovered_tile_not_the_selected_one(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _archive(tmp_path)
    _add_session(
        archive,
        "older",
        NOW - timedelta(hours=2),
        "Older session",
        lines=[("hola", "es")],
    )
    _add_session(
        archive,
        "newer",
        NOW - timedelta(hours=1),
        "Newer session",
        lines=[("buenos dias", "es")],
    )
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        newer = _row(page, "newer")
        older = _row(page, "older")
        page.list.setCurrentItem(newer)
        assert page.tile_actions.session_id == "newer"

        # Hovering the older tile moves the actions onto it and opens it.
        _hover_row(page, older)
        assert page.tile_actions.session_id == "older"
        assert page.list.visualItemRect(older).contains(page.tile_actions.geometry())
        QTest.mouseClick(page.tile_actions.open_button, Qt.MouseButton.LeftButton)
        assert page.session is not None and page.session.header.id == "older"
        page.session.close()
        _flush()

        # Hovering older while newer is selected renames older inline.
        page.list.setCurrentItem(_row(page, "newer"))
        older = _row(page, "older")
        _hover_row(page, older)
        QTest.mouseClick(page.tile_actions.rename_button, Qt.MouseButton.LeftButton)
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(editor, "Hovered rename")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        _flush()
        assert archive.get_session("older").title == "Hovered rename"  # type: ignore[union-attr]
        assert archive.get_session("newer").title == "Newer session"  # type: ignore[union-attr]

        # Hovering older while newer is selected deletes older with Undo.
        page.list.setCurrentItem(_row(page, "newer"))
        older = _row(page, "older")
        _hover_row(page, older)
        _confirm_delete()
        QTest.mouseClick(page.tile_actions.delete_button, Qt.MouseButton.LeftButton)
        assert archive.get_session("older") is None
        assert archive.get_session("newer") is not None
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert archive.get_session("older") is not None
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_tile_actions_are_reachable_by_keyboard_tab_enter_escape_and_delete_key(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _archive(tmp_path, Retention(KeepFor.ASK))
    _add_session(
        archive,
        "one",
        NOW - timedelta(hours=1),
        "Keyboard session",
        keep=False,
        lines=[("hola", "es")],
    )
    page = _show(
        HistoryPage(archive, retention=Retention(KeepFor.ASK), now=NOW, zone=UTC_ZONE)
    )
    try:
        page.activateWindow()
        QTest.qWaitForWindowActive(page)
        assert page.list.currentRow() == -1
        page.list.setFocus()
        QApplication.processEvents()
        assert page.list.currentRow() == 1
        assert page.tile_actions.isVisible()

        chain = tab_order(page)
        list_at = chain.index(page.list)
        assert chain[list_at + 1 : list_at + 5] == [
            page.tile_actions.rename_button,
            page.tile_actions.open_button,
            page.tile_actions.keep_button,
            page.tile_actions.delete_button,
        ]

        # Enter activates focused Open button.
        page.tile_actions.open_button.setFocus()
        QTest.keyClick(page.tile_actions.open_button, Qt.Key.Key_Return)
        assert page.session is not None and page.session.header.id == "one"
        page.session.close()
        _flush()

        # Enter on focused Rename starts inline rename rather than bubbling to open.
        page.tile_actions.rename_button.setFocus()
        QTest.keyClick(page.tile_actions.rename_button, Qt.Key.Key_Return)
        _flush()
        assert page.session is None
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        _flush()

        # Left/Right step across buttons and Escape returns focus to the list.
        page.tile_actions.rename_button.setFocus()
        QTest.keyClick(page.tile_actions.rename_button, Qt.Key.Key_Right)
        assert page.tile_actions.open_button.hasFocus()
        QTest.keyClick(page.tile_actions.open_button, Qt.Key.Key_Left)
        assert page.tile_actions.rename_button.hasFocus()
        QTest.keyClick(page.tile_actions.rename_button, Qt.Key.Key_Escape)
        assert page.list.hasFocus()

        # Delete key on the focused tile deletes with Undo.
        _confirm_delete()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        assert archive.get_session("one") is None
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert archive.get_session("one") is not None
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_ask_mode_offers_keep_on_unkept_tile_and_supersedes_discard(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _archive(tmp_path, Retention(KeepFor.ASK))
    _add_session(archive, "one", NOW - timedelta(hours=1), "Call study", keep=False)
    superseded: list[str] = []
    page = _show(
        HistoryPage(
            archive,
            retention=Retention(KeepFor.ASK),
            supersede_discard=superseded.append,
            now=NOW,
            zone=UTC_ZONE,
        )
    )
    try:
        page.list.setCurrentItem(_row(page, "one"))
        assert page.tile_actions.keep_button.isVisible()
        assert not page.tile_actions.keep_button.isChecked()
        QTest.mouseClick(page.tile_actions.keep_button, Qt.MouseButton.LeftButton)
        assert superseded == ["one"]
        assert archive.get_session("one").keep is True  # type: ignore[union-attr]
        assert page.tile_actions.keep_button.isVisible()
        assert page.tile_actions.keep_button.isChecked()
        assert page.tile_actions.keep_button.toolTip() == "Kept — click to unpin"
        assert "Kept" in _row(page, "one").text()

        # Clicking the pin again unpins the session back to Ask-before-quitting.
        QTest.mouseClick(page.tile_actions.keep_button, Qt.MouseButton.LeftButton)
        assert archive.get_session("one").keep is False  # type: ignore[union-attr]
        assert page.tile_actions.keep_button.isVisible()
        assert not page.tile_actions.keep_button.isChecked()
        assert "Kept" not in _row(page, "one").text()
    finally:
        page.close()
        archive.close()


def test_forever_mode_hides_keep_pin_on_grouped_tiles(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 20: grouped tiles under KeepFor.FOREVER never show the Keep pin."""
    archive = _archive(tmp_path, Retention(KeepFor.FOREVER))
    start = NOW - timedelta(hours=1)
    _add_session(archive, "one", start, "Group first", source="Discord.exe", keep=False)
    _add_session(
        archive,
        "two",
        start + timedelta(minutes=1),
        "Group second",
        source="system",
        keep=False,
    )
    page = _show(
        HistoryPage(
            archive, retention=Retention(KeepFor.FOREVER), now=NOW, zone=UTC_ZONE
        )
    )
    try:
        tile = page.list.item(1)
        _hover_row(page, tile)
        assert page.tile_actions.isVisible()
        assert not page.tile_actions.keep_button.isVisible()
    finally:
        page.close()
        archive.close()


def test_grouped_tile_actions_open_rename_keep_and_delete_the_whole_group(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _archive(tmp_path, Retention(KeepFor.ASK))
    start = NOW - timedelta(hours=1)
    _add_session(
        archive,
        "one",
        start,
        "Group first",
        source="Discord.exe",
        keep=False,
        lines=[("uno", "es")],
    )
    _add_session(
        archive,
        "two",
        start + timedelta(minutes=1),
        "Group second",
        source="system",
        keep=False,
        lines=[("dos", "es")],
    )
    page = _show(
        HistoryPage(archive, retention=Retention(KeepFor.ASK), now=NOW, zone=UTC_ZONE)
    )
    try:
        tile = page.list.item(1)
        _hover_row(page, tile)
        assert page.tile_actions.isVisible()
        assert page.tile_actions.keep_button.isVisible()
        assert not page.tile_actions.keep_button.isChecked()

        QTest.mouseClick(page.tile_actions.keep_button, Qt.MouseButton.LeftButton)
        assert all(header.keep for header in archive.list_sessions())
        assert page.tile_actions.keep_button.isVisible()
        assert page.tile_actions.keep_button.isChecked()
        assert "Kept" in page.list.item(1).text()

        # Unpinning a grouped tile unpins every member, then re-pin works again.
        QTest.mouseClick(page.tile_actions.keep_button, Qt.MouseButton.LeftButton)
        assert all(not header.keep for header in archive.list_sessions())
        assert not page.tile_actions.keep_button.isChecked()
        QTest.mouseClick(page.tile_actions.keep_button, Qt.MouseButton.LeftButton)
        assert all(header.keep for header in archive.list_sessions())

        QTest.mouseClick(page.tile_actions.rename_button, Qt.MouseButton.LeftButton)
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClicks(editor, "Shared session")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        _flush()
        assert {header.title for header in archive.list_sessions()} == {
            "Shared session"
        }

        QTest.mouseClick(page.tile_actions.open_button, Qt.MouseButton.LeftButton)
        assert page.session is not None
        assert page.session.transcript.count() == 2
        page.session.close()
        _flush()

        prompts: list[str] = []
        page.list.setCurrentRow(1)
        _confirm_delete(prompts)
        QTest.mouseClick(page.tile_actions.delete_button, Qt.MouseButton.LeftButton)
        assert prompts and "2" in prompts[0]
        assert archive.list_sessions() == []
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert {header.id for header in archive.list_sessions()} == {"one", "two"}
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_header_only_session_keeps_its_language_pills_while_spoken_counts_still_filter(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _archive(tmp_path)
    _add_session(
        archive,
        "header_only",
        NOW - timedelta(hours=1),
        "Header only",
        languages="es, en",
    )
    _add_session(
        archive,
        "spoken",
        NOW - timedelta(hours=2),
        "Spoken lines",
        languages="fr, en, es",
        lines=[("hola", "es")] * 11 + [("salut", "fr")],
    )
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        header_row = _row(page, "header_only").text()
        spoken_row = _row(page, "spoken").text()
        assert "Spanish, English" in header_row
        assert "Spanish" in spoken_row and "French" not in spoken_row
    finally:
        page.close()
        archive.close()


def test_inline_rename_hides_tile_actions_and_clears_metadata_row(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = _archive(tmp_path)
    _add_session(archive, "one", NOW - timedelta(hours=1), "Spanish language practice")
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        tile = _row(page, "one")
        page.list.setCurrentItem(tile)
        assert page.tile_actions.isVisible()
        QTest.mouseClick(page.tile_actions.rename_button, Qt.MouseButton.LeftButton)
        _flush()
        assert not page.tile_actions.isVisible()
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        row_rect = page.list.visualItemRect(tile)
        assert row_rect.contains(editor.geometry())
        # Leave vertical room below the editor for the metadata row (no overlap).
        assert row_rect.bottom() - editor.geometry().bottom() >= 20
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        _flush()
        assert page.tile_actions.isVisible()
    finally:
        page.close()
        archive.close()


def test_tile_actions_are_icon_buttons_with_tooltips_centred_on_the_title(
    qapp: QApplication, tmp_path: Path
) -> None:
    """1017's mock draws a pencil, a pin and a bin at the tile's right, by the
    name: never words floating over the tile (the founder, 2026-12-10)."""
    archive = _archive(tmp_path, Retention(KeepFor.ASK))
    _add_session(archive, "one", NOW - timedelta(hours=1), "Icons", keep=False)
    page = _show(
        HistoryPage(archive, retention=Retention(KeepFor.ASK), now=NOW, zone=UTC_ZONE)
    )
    try:
        tile = _row(page, "one")
        _hover_row(page, tile)
        actions = page.tile_actions
        delete_key = QKeySequence(Qt.Key.Key_Delete).toString(
            QKeySequence.SequenceFormat.NativeText
        )
        expected = (
            (actions.open_button, Glyph.SHOW_IN_TRANSCRIPT, "Open", "Open (Enter)"),
            (actions.rename_button, Glyph.EDIT, "Rename", "Rename (F2)"),
            (actions.keep_button, Glyph.PIN, "Keep", "Keep"),
            (
                actions.delete_button,
                Glyph.DELETE,
                "Delete",
                f"Delete ({delete_key})",
            ),
        )
        for button, glyph, name, tip in expected:
            assert isinstance(button, GlyphButton), name
            assert button.isVisible(), name
            assert button.text() == "", name
            assert button.glyph is glyph, name
            assert button.toolTip() == tip
            assert button.accessibleName() == name
            assert button.height() >= GlyphButton.TARGET, name

        card = page.list.visualItemRect(tile).adjusted(
            0, TILE_GAP_Y_PX.value, 0, -TILE_GAP_Y_PX.value
        )
        strip = actions.geometry()
        assert strip.x() + strip.width() + TILE_ACTION_INSET_PX.value == card.right()
        title_h = page._delegate.title_height(page.list.font())
        title_centre = card.top() + TILE_PAD_Y_PX.value + title_h / 2
        assert abs(strip.top() + strip.height() / 2 - title_centre) <= 0.5
    finally:
        page.close()
        archive.close()


def test_a_tile_is_the_page_until_hovered_as_the_mock(
    qapp: QApplication, tmp_path: Path
) -> None:
    """The mock fills a tile only on hover and focus (`.sess:hover`), so a
    long History isn't a stack of boxes."""
    archive = _archive(tmp_path)
    _add_session(archive, "older", NOW - timedelta(hours=2), "Older")
    _add_session(archive, "newer", NOW - timedelta(hours=1), "Newer")
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        newer, older = _row(page, "newer"), _row(page, "older")
        _hover_row(page, newer)
        QApplication.processEvents()
        picture = page.list.viewport().grab().toImage()
        ratio = picture.devicePixelRatio()

        def fill(item: QListWidgetItem) -> str:
            # Inside the tile's left padding: no text is drawn there.
            rect = page.list.visualItemRect(item)
            x = rect.left() + TILE_PAD_X_PX.value // 2
            y = rect.center().y()
            return picture.pixelColor(round(x * ratio), round(y * ratio)).name()

        theme = style.current()
        assert fill(older) == QColor(style.page_colour(theme)).name()
        assert fill(newer) == QColor(theme["SURFACE_2"]).name()
    finally:
        page.close()
        archive.close()


def test_tile_action_tooltips_show_with_keys_on_keyboard_focus(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Row 40: History tile action buttons show their name + key tooltip beside
    the button on keyboard focus and dismiss it when focus leaves."""
    archive = _archive(tmp_path, Retention(KeepFor.ASK))
    _add_session(archive, "one", NOW - timedelta(hours=1), "Keyboard tips", keep=False)
    page = _show(
        HistoryPage(archive, retention=Retention(KeepFor.ASK), now=NOW, zone=UTC_ZONE)
    )
    try:
        page.activateWindow()
        QTest.qWaitForWindowActive(page)
        page.list.setFocus()
        QApplication.processEvents()
        actions = page.tile_actions
        assert actions.isVisible()

        actions.open_button.setFocus(Qt.FocusReason.TabFocusReason)
        QApplication.processEvents()
        assert QToolTip.isVisible()
        assert QToolTip.text() == "Open (Enter)"
        tip = next(
            (
                w
                for w in QApplication.topLevelWidgets()
                if w.isVisible() and w.inherits("QTipLabel")
            ),
            None,
        )
        assert tip is not None
        btn_rect = QRect(
            actions.open_button.mapToGlobal(QPoint()), actions.open_button.size()
        )
        tip_rect = tip.frameGeometry()
        assert tip_rect.left() > btn_rect.right() or tip_rect.right() < btn_rect.left()

        QTest.keyClick(actions.open_button, Qt.Key.Key_Left)
        QApplication.processEvents()
        assert actions.rename_button.hasFocus()
        assert QToolTip.isVisible()
        assert QToolTip.text() == "Rename (F2)"

        page.list.setFocus()
        QApplication.processEvents()
        assert not QToolTip.isVisible()
    finally:
        QToolTip.hideText()
        page.close()
        archive.close()
