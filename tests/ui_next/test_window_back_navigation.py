"""Tests for mouse Back button and nested WindowAction.BACK routing."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QListWidget,
    QScrollArea,
    QTableView,
    QVBoxLayout,
    QWidget,
)
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import tools_for
from tests.ui_next.history_seed import chinese_video, history_archive
from tests.ui_next.made_up import EN, finished_updates
from tests.ui_next.test_side_panel import Session
from tests.ui_next.test_transcript_window import DISCORD
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.hotkeys import Platform
from polyglotic_desktop.core.listening.window_actions import WindowAction, defaults
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ui_next.heard_lines import WordDetailView
from polyglotic_desktop.ui_next.kit.dictation_key import KeyBox
from polyglotic_desktop.ui_next.kit.line_actions import (
    LocalKeys,
    bind_window_keys,
    key_tooltip,
)
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices
from polyglotic_desktop.ui_next.words_page import (
    OUTER_DETAIL,
    OUTER_OVERVIEW,
    OUTER_SESSION,
    OUTER_WORD,
    TAB_SENTENCES,
    WordsPage,
)


def _send_mouse_back(target: QWidget) -> bool:
    pos = QPointF(target.rect().center())
    global_pos = QPointF(target.mapToGlobal(pos.toPoint()))
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        global_pos,
        Qt.MouseButton.BackButton,
        Qt.MouseButton.BackButton,
        Qt.KeyboardModifier.NoModifier,
    )
    event.ignore()
    QApplication.sendEvent(target, event)
    return event.isAccepted()


def _send_back_shortcut(target: QWidget, keys: LocalKeys) -> None:
    handle = (target.window() or target).windowHandle()
    assert handle is not None
    if keys._platform is Platform.MAC:
        QTest.keyClick(handle, Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier)
    else:
        QTest.keyClick(handle, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)


def _zh_tools():
    return tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")


def _make_session_page(tmp_path: Path) -> SessionPage:
    tmp_path.mkdir(parents=True, exist_ok=True)
    archive = history_archive(tmp_path / "history.sqlite")
    header = chinese_video(
        "sess-back-1",
        "Back review",
        datetime(2026, 12, 23, 10, 0, tzinfo=UTC),
        minutes=5,
        source="Browser",
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                header.started_at,
                "你好",
                "hello",
                spoken_language="zh",
            )
        ],
    )
    return SessionPage(archive, header)


def test_platform_default_back_shortcuts() -> None:
    assert str(defaults(Platform.WINDOWS)[WindowAction.BACK]) == "alt+left"
    assert str(defaults(Platform.LINUX)[WindowAction.BACK]) == "alt+left"
    assert str(defaults(Platform.MAC)[WindowAction.BACK]) == "win+bracket_left"


def test_words_page_collection_detail_back_key_and_mouse_with_saved_sentences(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = LocalKeys()
    page = WordsPage(_zh_tools(), local_keys=keys)
    page.resize(960, 720)
    page.show()
    qapp.processEvents()
    try:
        btn = page.collections_detail.back_button
        expected_tip = key_tooltip(btn.text(), keys.window_key_label(WindowAction.BACK))
        assert btn.toolTip() == expected_tip
        assert keys.window_key_label(WindowAction.BACK) in expected_tip

        page.select_tab(TAB_SENTENCES)
        page._outer.setCurrentIndex(OUTER_DETAIL)
        qapp.processEvents()
        assert page._outer.currentIndex() == OUTER_DETAIL
        sentences = page.sentences
        assert sentences.isVisibleTo(page)
        assert not sentences.back.isVisible()

        # Focus inside SavedSentences.search: Alt+Left / Cmd+[ falls through to ← Library.
        sentences.search.setFocus()
        qapp.processEvents()
        _send_back_shortcut(sentences.search, keys)
        qapp.processEvents()
        assert page._outer.currentIndex() == OUTER_OVERVIEW

        # Re-open detail and activate inner word filter on SavedSentences.
        page._outer.setCurrentIndex(OUTER_DETAIL)
        sentences.back.show()
        sentences.search.setFocus()
        qapp.processEvents()
        inner_calls: list[str] = []

        def fake_inner_back() -> None:
            inner_calls.append("inner")
            sentences.back.hide()

        monkeypatch.setattr(sentences, "_back", fake_inner_back)
        assert _send_mouse_back(sentences.search)
        qapp.processEvents()
        assert inner_calls == ["inner"]
        assert page._outer.currentIndex() == OUTER_DETAIL

        assert _send_mouse_back(sentences.search)
        qapp.processEvents()
        assert page._outer.currentIndex() == OUTER_OVERVIEW
    finally:
        page.close()


def test_mouse_back_works_across_child_controls_and_respects_keybox(
    qapp: QApplication,
) -> None:
    keys = LocalKeys()
    host = QWidget()
    layout = QVBoxLayout(host)
    edit = QLineEdit(host)
    lst = QListWidget(host)
    tbl = QTableView(host)
    scroll = QScrollArea(host)
    scroll_child = QWidget()
    scroll.setWidget(scroll_child)
    key_box = KeyBox("alt+left")
    for w in (edit, lst, tbl, scroll, key_box):
        layout.addWidget(w)

    hits: list[str] = []
    bind_window_keys(host, keys, {WindowAction.BACK: lambda: hits.append("back")})
    host.resize(400, 400)
    host.show()
    qapp.processEvents()
    try:
        for target in (edit, lst.viewport(), tbl.viewport(), scroll_child):
            assert _send_mouse_back(target)
        assert len(hits) == 4

        key_box.setChecked(True)
        key_box.setFocus()
        qapp.processEvents()
        assert key_box.listening
        _send_mouse_back(edit)
        assert len(hits) == 4
        key_box.setChecked(False)
    finally:
        host.close()


def test_nested_ambiguous_find_and_back_dispatch_innermost_first(
    qapp: QApplication,
) -> None:
    keys = LocalKeys()
    outer = QWidget()
    outer_layout = QVBoxLayout(outer)
    inner = QWidget(outer)
    inner_layout = QVBoxLayout(inner)
    leaf = QLineEdit(inner)
    inner_layout.addWidget(leaf)
    outer_layout.addWidget(inner)

    events: list[str] = []
    inner_accepts = True

    def inner_find() -> bool:
        events.append("inner_find")
        return inner_accepts

    def inner_back() -> bool:
        events.append("inner_back")
        return False

    bind_window_keys(
        outer,
        keys,
        {
            WindowAction.FIND: lambda: events.append("outer_find"),
            WindowAction.BACK: lambda: events.append("outer_back"),
        },
    )
    bind_window_keys(
        inner,
        keys,
        {
            WindowAction.FIND: inner_find,
            WindowAction.BACK: inner_back,
        },
    )
    outer.resize(300, 200)
    outer.show()
    leaf.setFocus()
    qapp.processEvents()
    try:
        handle = outer.windowHandle()
        assert handle is not None
        QTest.keyClick(handle, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert events == ["inner_find"]

        events.clear()
        inner_accepts = False
        QTest.keyClick(handle, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        assert events == ["inner_find", "outer_find"]

        events.clear()
        _send_back_shortcut(leaf, keys)
        qapp.processEvents()
        assert events == ["inner_back", "outer_back"]
    finally:
        outer.close()


def test_mouse_back_on_session_word_detail_settings_side_panel_and_transcript(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys = LocalKeys()

    # 1. Standalone SessionPage
    session_page = _make_session_page(tmp_path / "standalone")
    standalone_back = QSignalSpy(session_page.back_wanted)
    session_page.resize(800, 600)
    session_page.show()
    qapp.processEvents()
    try:
        assert _send_mouse_back(session_page.find_box)
        assert standalone_back.count() == 1
    finally:
        session_page.close()

    # 2. Embedded SessionPage inside WordsPage (OUTER_SESSION)
    words = WordsPage(_zh_tools(), local_keys=keys)
    embedded = _make_session_page(tmp_path / "embedded")
    embedded_back = QSignalSpy(embedded.back_wanted)
    words._open_embedded_session(embedded)
    words.resize(900, 700)
    words.show()
    qapp.processEvents()
    try:
        assert words._outer.currentIndex() == OUTER_SESSION
        assert _send_mouse_back(embedded.find_box)
        assert embedded_back.count() == 1
    finally:
        words.close()

    # 3. WordDetailView
    word_backs: list[bool] = []
    detail = WordDetailView(
        on_back=lambda: word_backs.append(True),
        on_toggle_save=lambda: None,
        on_toggle_known=lambda: None,
        on_toggle_ignore=lambda: None,
        on_edit_note=lambda: None,
        on_listen=lambda: None,
        on_find_in_history=lambda: None,
        local_keys=keys,
    )
    detail.resize(600, 500)
    detail.show()
    qapp.processEvents()
    try:
        assert _send_mouse_back(detail.card)
        assert word_backs == [True]
    finally:
        detail.close()

    # 4. WordsPage OUTER_WORD outside WordDetailView
    words2 = WordsPage(_zh_tools(), local_keys=keys)
    words2.resize(900, 700)
    words2.show()
    words2._outer.setCurrentIndex(OUTER_WORD)
    qapp.processEvents()
    try:
        assert _send_mouse_back(words2)
        assert words2._outer.currentIndex() == OUTER_DETAIL
    finally:
        words2.close()

    # 5. SettingsPage (also verifies dual bind_window_keys on one owner)
    settings = SettingsPage(
        [("de", "Deutsch")], look=LookView(CaptionLook()), local_keys=keys
    )
    settings.resize(900, 700)
    settings.show()
    settings.show_section("keys")
    qapp.processEvents()
    try:
        assert settings.is_section_expanded("keys")
        assert _send_mouse_back(settings)
        assert not settings.is_section_expanded("keys")
    finally:
        settings.close()

    # 6. SidePanel
    side_session = Session(qapp)
    try:
        panel = side_session.open()
        panel.select_tab("transcript")
        panel.controls.return_to = ("saved", 1, -1)
        panel.resize(380, 520)
        qapp.processEvents()
        returned: list[bool] = []
        monkeypatch.setattr(
            panel.controls, "return_to_previous", lambda: returned.append(True)
        )
        assert _send_mouse_back(panel.canvas)
        assert returned == [True]
    finally:
        side_session.close()

    # 7. TranscriptWindow
    tx_model = Transcript(APP, EN, mic=MIC)
    for update in finished_updates(2):
        tx_model.apply(update)
    win = TranscriptWindow(
        "Discord.exe", tx_model, DISCORD, TranscriptChoices(), local_keys=keys
    )
    win.resize(700, 520)
    win.show()
    qapp.processEvents()
    try:
        key = win.transcript.lines[0].key
        assert win.show_saved_line(key, [key], row_id="words", offset=0)
        qapp.processEvents()
        back_spy = QSignalSpy(win.back_wanted)
        assert _send_mouse_back(win.list)
        assert back_spy.count() == 1
    finally:
        win.close()
