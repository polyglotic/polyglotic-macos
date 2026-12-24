"""UI tests for Collections v1 History tiles, Session header, and Saved sentence rows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from PySide6.QtCore import QEvent, QPointF, Qt, QTimer, QTimeZone
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QListWidgetItem,
    QMessageBox,
    QWidget,
)
from tests.ui_next.history_seed import history_archive

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.panel_cards import SavedCardKeys
from polyglotic_desktop.ui_next.panel_saved import PanelSavedView
from polyglotic_desktop.ui_next.saved_sentence_row import SentenceRow
from polyglotic_desktop.ui_next.session_parts.document_io import (
    confirm_delete_session,
)
from polyglotic_desktop.ui_next.session_parts.header import SessionHeaderBar
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.side_panel import PanelTranscript

NOW = datetime(2026, 12, 22, 12, tzinfo=UTC)
UTC_ZONE = QTimeZone(b"UTC")


def _add_session(
    archive: SqliteHistory,
    session_id: str,
    started: datetime,
    title: str,
    *,
    source: str = "Video Player",
    keep: bool = False,
) -> SessionHeader:
    header = SessionHeader(
        session_id,
        started.isoformat(),
        (started + timedelta(minutes=10)).isoformat(),
        "video",
        source,
        "zh",
        title,
        "",
        keep,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                session_id,
                1,
                started.isoformat(),
                "你好世界",
                "Hello world",
                spoken_language="zh",
                source_id=source,
            )
        ],
    )
    return header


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


def _capture_delete_box(texts: list[str], *, click_cancel: bool = True) -> QTimer:
    timer = QTimer()
    timer.setSingleShot(True)

    def answer() -> None:
        box = QApplication.activeModalWidget()
        if not isinstance(box, QMessageBox):
            timer.start(10)
            return
        texts.append(box.informativeText())
        role = (
            QMessageBox.ButtonRole.RejectRole
            if click_cancel
            else QMessageBox.ButtonRole.DestructiveRole
        )
        button = next(
            (b for b in box.buttons() if box.buttonRole(b) == role),
            box.buttons()[-1],
        )
        button.click()

    timer.timeout.connect(answer)
    timer.start(10)
    return timer


def test_history_tile_collection_action_and_pinned_badge(qapp: QApplication) -> None:
    assert hasattr(Glyph, "SHIELD")
    archive = history_archive(rules=Retention(KeepFor.FOREVER))
    _add_session(archive, "pinned-1", NOW - timedelta(hours=1), "Standup Meeting")
    _add_session(archive, "plain-2", NOW - timedelta(hours=2), "Casual Chat")
    requested: list[str] = []
    emitted: list[str] = []
    page = HistoryPage(
        archive,
        retention=Retention(KeepFor.FOREVER),
        now=NOW,
        zone=UTC_ZONE,
        on_collection=requested.append,
    )
    page.collection_requested.connect(emitted.append)
    page.set_session_collections({"pinned-1": ("Business Mandarin", "Arcane S2")})
    page.setStyleSheet(style.stylesheet(style.Theme()))
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()
    try:
        pinned_item = _row(page, "pinned-1")
        plain_item = _row(page, "plain-2")
        assert "Pinned" in pinned_item.text()
        assert "Business Mandarin" in pinned_item.toolTip()
        assert "Pinned" not in plain_item.text()
        assert plain_item.toolTip() == ""

        _hover_row(page, pinned_item)
        assert page.tile_actions.isVisible()
        assert page.tile_actions.collection_button.isVisible()
        assert page.tile_actions.collection_button.glyph is Glyph.PLUS
        assert (
            page.tile_actions.collection_button.accessibleName() == "Add to collection"
        )
        QTest.mouseClick(page.tile_actions.collection_button, Qt.MouseButton.LeftButton)
        assert requested == ["pinned-1"]
        assert emitted == ["pinned-1"]
    finally:
        page.close()
        archive.close()


def test_history_tile_hides_collection_button_without_handler(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    _add_session(archive, "s1", NOW - timedelta(hours=1), "Solo")
    page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()
    try:
        _hover_row(page, _row(page, "s1"))
        assert not page.tile_actions.collection_button.isVisible()
    finally:
        page.close()
        archive.close()


def test_history_delete_warns_when_session_belongs_to_collections(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    _add_session(archive, "c1", NOW - timedelta(hours=1), "Collected")
    _add_session(archive, "u1", NOW - timedelta(hours=2), "Uncollected")
    page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
    page.set_session_collections({"c1": ("Business Mandarin", "Arcane S2")})
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()
    try:
        collected_texts: list[str] = []
        timer = _capture_delete_box(collected_texts, click_cancel=True)
        page.delete_sessions(("c1",))
        timer.stop()
        assert collected_texts
        assert "Business Mandarin" in collected_texts[0]
        assert "Arcane S2" in collected_texts[0]
        assert "removed from" in collected_texts[0]
        assert archive.get_session("c1") is not None

        plain_texts: list[str] = []
        timer2 = _capture_delete_box(plain_texts, click_cancel=True)
        page.delete_sessions(("u1",))
        timer2.stop()
        assert plain_texts
        assert "removed from" not in plain_texts[0]
    finally:
        page.close()
        archive.close()


def test_history_delete_warns_across_grouped_and_multi_selected_sessions(
    qapp: QApplication,
) -> None:
    archive = history_archive()
    start = NOW - timedelta(hours=1)
    _add_session(archive, "g1", start, "Group A", source="Discord.exe")
    _add_session(
        archive,
        "g2",
        start + timedelta(minutes=1),
        "Group B",
        source="system",
    )
    page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
    page.set_session_collections({"g2": ("Podcast Ep 4",)})
    page.resize(900, 600)
    page.show()
    QApplication.processEvents()
    try:
        # Grouped tile reflects collection membership on either member.
        group_item = page.list.item(1)
        group_id = str(group_item.data(Qt.ItemDataRole.UserRole))
        assert "Pinned" in group_item.text()
        assert "Podcast Ep 4" in group_item.toolTip()

        texts: list[str] = []
        timer = _capture_delete_box(texts, click_cancel=True)
        page.delete_sessions((group_id,))
        timer.stop()
        assert texts
        assert "These sessions will also be removed from: Podcast Ep 4." in texts[0]
    finally:
        page.close()
        archive.close()


def test_session_header_bar_collection_button_and_pinned_chip(
    qapp: QApplication,
) -> None:
    clicked: list[bool] = []
    bar = SessionHeaderBar(
        "Standup Meeting",
        "Mon 22 Dec",
        can_export=True,
        on_back=lambda: None,
        on_export=lambda: None,
        on_more=lambda: None,
        on_rename=lambda _t: None,
        collections=("Business Mandarin",),
        on_collection=lambda: clicked.append(True),
    )
    bar.setStyleSheet(style.stylesheet(style.Theme()))
    bar.resize(800, 120)
    bar.show()
    QApplication.processEvents()
    try:
        assert bar.collection_button.isVisible()
        assert bar.collection_button.text() == "Collection"
        assert bar.collection_button.accessibleName() == "Add to collection"
        QTest.mouseClick(bar.collection_button, Qt.MouseButton.LeftButton)
        assert clicked == [True]

        pinned = bar.status.findChild(QWidget, "session_page.chip.pinned")
        assert pinned is not None
        assert "Business Mandarin" in pinned.toolTip()
        assert any(lbl.text() == "Pinned" for lbl in pinned.findChildren(QLabel))

        bar.set_collections(())
        QApplication.processEvents()
        assert bar.status.findChild(QWidget, "session_page.chip.pinned") is None
    finally:
        bar.close()


def test_confirm_delete_session_warns_when_collected(qapp: QApplication) -> None:
    parent = QWidget()
    parent.show()
    QApplication.processEvents()
    try:
        texts: list[str] = []
        timer = _capture_delete_box(texts, click_cancel=True)
        assert confirm_delete_session(parent, collections=("Arcane S2",)) is False
        timer.stop()
        assert texts
        assert "Arcane S2" in texts[0]
        assert "removed from" in texts[0]
    finally:
        parent.close()


def test_saved_sentence_row_chips_and_menu_action(qapp: QApplication) -> None:
    parent = QWidget()
    parent.setStyleSheet(style.stylesheet(style.Theme()))
    sentence = SavedSentence(
        "s-1",
        "我们明天下午开会讨论这个项目。",
        "We'll meet tomorrow.",
        (SentencePart("我们明天下午开会讨论这个项目。", "We'll meet tomorrow."),),
        NOW,
    )
    clicked: list[bool] = []
    row = SentenceRow(
        sentence,
        "2026-12-22 12:00",
        parent,
        collections=("Business Mandarin", "Arcane S2"),
        on_collection=lambda: clicked.append(True),
    )
    parent.resize(360, 240)
    row.resize(340, row.sizeHint().height())
    parent.show()
    row.show()
    QApplication.processEvents()
    try:
        assert row.collections_bar.isVisible()
        chips = [
            lbl.text()
            for lbl in row.collections_bar.findChildren(
                QLabel, "words.sentence_collection_chip"
            )
        ]
        assert chips == ["Business Mandarin", "Arcane S2"]
        assert row.collection_button is not None
        assert row.collection_button.isVisible()
        assert row.add_to_collection.isVisible()
        assert row.add_to_collection.text() == "Add to collection…"

        row.add_to_collection.trigger()
        QTest.mouseClick(row.collection_button, Qt.MouseButton.LeftButton)
        assert clicked == [True, True]

        # Hides during inline edit and restores on cancel.
        row.begin_edit(
            can_fix_transcript=False,
            on_save=lambda _o, _t, _f: None,
            on_restore=lambda: None,
            on_cancel=lambda: None,
        )
        assert not row.collections_bar.isVisible()
        row.cancel_edit()
        assert row.collections_bar.isVisible()

        row.set_collections(())
        row.set_on_collection(None)
        QApplication.processEvents()
        assert not row.collections_bar.isVisible()
        assert row.add_to_collection not in row.menu.actions()
    finally:
        parent.close()


def test_panel_saved_view_shows_collection_chips_and_emits_signal(
    qapp: QApplication,
) -> None:
    view = PanelSavedView()
    view.setStyleSheet(style.stylesheet(style.Theme()))
    view.resize(320, 420)
    view.show()
    QApplication.processEvents()
    wanted: list[Line] = []
    view.collection_wanted.connect(wanted.append)
    line = Line(
        key=1,
        source=SourceId("video"),
        by_you=False,
        rows=(
            CaptionRow("你好世界", RowKind.ORIGINAL, Language("zh"), 0, True),
            CaptionRow("Hello world", RowKind.TRANSLATION, Language("en"), 0, False),
        ),
        live=False,
        provisional=False,
        started_at=NOW,
        heard=(Language("zh"),),
    )
    model = PanelTranscript()
    try:
        view.show_items(
            model=model,
            saved_lines=(line,),
            saved_words=(),
            occurrences={},
            you=SourceLabel("You", "#7c9cff"),
            keys=SavedCardKeys(),
            empty_text="Nothing saved.",
            selected_line=None,
            selected_word=None,
            collections_for=lambda ln: ("Business Mandarin",) if ln.key == 1 else (),
            show_collection_action=True,
        )
        QApplication.processEvents()
        assert len(view.cards) == 1
        card = view.cards[0]
        chips = [
            lbl.text()
            for lbl in card.findChildren(
                QLabel, "side_panel.saved_card.collection_chip"
            )
        ]
        assert chips == ["Business Mandarin"]
        button = card.findChild(QWidget, "side_panel.saved_card.collection")
        assert button is not None and button.isVisible()
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        assert wanted == [line]
    finally:
        view.close()
