"""Find, Back, Rename and hotkey reset across caption windows."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
import shiboken6
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QAction, QKeyEvent
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QDialog,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QWidget,
)
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import Built, MemorySettingsStore, tools_for
from tests.ui_next.history_seed import history_archive
from tests.ui_next.test_caption_window import window_of
from tests.ui_next.test_transcript_window import DISCORD, made_up

from polyglotic_desktop import os_words
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.hotkeys import DICTATE, Hotkey
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.hotkeys_card import (
    HotkeysCard,
    fixed_window_shortcut_rows,
)
from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys, SavedOccurrences
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
)
from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices
from polyglotic_desktop.ui_next.words_page import TAB_WORDS, WordsPage

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def cleanup_widgets() -> Iterator[None]:
    yield
    while MADE:
        widget = MADE.pop()
        if shiboken6.isValid(widget):
            widget.close()
            shiboken6.delete(widget)


def _default_back_key() -> tuple[Qt.Key, Qt.KeyboardModifier]:
    """Platform's default WindowAction.BACK chord (⌃[ on Darwin, Alt+Left elsewhere)."""
    return (
        (Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier)
        if sys.platform == "darwin"
        else (Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    )


def _press_key_box(
    box: QWidget, key: Qt.Key, vk: int, modifiers: Qt.KeyboardModifier
) -> None:
    for kind in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease):
        QApplication.sendEvent(box, QKeyEvent(kind, key, modifiers, 0, vk, 0))


def _make_archive() -> tuple[SqliteHistory, str]:
    started = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    archive = history_archive(rules=Retention())
    session_id = "session-2956"
    at = started.isoformat()
    header = SessionHeader(
        id=session_id,
        started_at=at,
        ended_at=at,
        app_category="browser",
        source_id="Browser",
        languages="zh",
        title="Morning news",
        notes="",
        keep=False,
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                session_id=session_id,
                number=1,
                at=at,
                original="你好世界",
                translation="Hello world",
            )
        ],
    )
    return archive, session_id


def _settings_in_window(
    qapp: QApplication, *, local_keys: LocalKeys | None = None
) -> tuple[MainWindow, SettingsPage]:
    keys = local_keys or LocalKeys()
    page = SettingsPage(
        [("en", "English"), ("de", "Deutsch")],
        look=LookView(CaptionLook()),
        session_languages=LanguagesView(SessionLanguages()),
        local_keys=keys,
    )
    window = MainWindow(QAction("Quit"))
    MADE.append(window)
    window.add_page("home", "Home", QWidget())
    window.add_page("settings", "Settings", page, "foot")
    window.resize(1100, 740)
    window.show()
    window.go_to("settings")
    qapp.processEvents()
    return window, page


@pytest.mark.row(51)
def test_row51_reset_all_enables_for_local_keys_and_resets_every_key_group(
    qapp: QApplication,
) -> None:
    """Changing only window_keys, line_keys, or line_keys_on enables Reset all,
    and clicking Reset all resets hotkeys, scopes, window_keys, line_keys, and
    line_keys_on back to defaults."""
    store = MemorySettingsStore(
        {
            "hotkeys": {"lock": "f9"},
            "hotkey_scopes": {"lock": "app"},
            "window_keys": {"find": "f3", "rename": "f4"},
            "line_keys": {"save": "f7"},
            "line_keys_on": False,
        }
    )
    built = Built(store)
    try:
        card = built.hub.settings.hotkeys_card
        assert card.reset.isEnabled()
        card.reset.click()
        qapp.processEvents()

        saved = built.desktop.settings.value
        assert saved.hotkeys == {}
        assert saved.hotkey_scopes == {}
        assert saved.window_keys == {}
        assert saved.line_keys == {}
        assert saved.line_keys_on is True
        assert card.local["window.find"].box.text() != "F3"
        assert card.local["window.rename"].box.text() == "F2"
        assert card.local["line.save"].box.text() == "S"
        assert card.line_switch.switch.isChecked()
        assert not card.reset.isEnabled()

        # Changing ONLY a window key or toggling Line keys off re-enables Reset all.
        built.desktop.settings.update(window_keys={"find": "f3"})
        qapp.processEvents()
        assert card.reset.isEnabled()
        card.reset.click()
        qapp.processEvents()
        assert built.desktop.settings.value.window_keys == {}
        assert not card.reset.isEnabled()

        built.desktop.settings.update(line_keys_on=False)
        qapp.processEvents()
        assert card.reset.isEnabled()
    finally:
        built.close()


@pytest.mark.row(51)
def test_row51_every_key_shows_in_hotkeys_and_in_settings_search(
    qapp: QApplication,
) -> None:
    """Every global hotkey, window key, line key, Line keys switch, Dictate,
    and fixed window shortcut appears in Hotkeys AND in Settings search, and
    clicking a result lands on and lights its row."""
    keys = LocalKeys()
    _window, page = _settings_in_window(qapp, local_keys=keys)
    card: HotkeysCard = page.hotkeys_card
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None

    expected: list[tuple[str, str]] = [
        *((f"hotkey.{hotkey.value}", card.names[hotkey.value]) for hotkey in Hotkey),
        *(
            (
                f"hotkey.window.{action.value}",
                card.local_names[f"window.{action.value}"],
            )
            for action in WindowAction
        ),
        *(
            (f"hotkey.line.{line.value}", card.local_names[f"line.{line.value}"])
            for line in LineKey
        ),
        ("hotkey.line_keys", card.line_switch.switch.text()),
        ("hotkey.dictate", card.names[DICTATE]),
        *(
            (f"hotkey.fixed.{idx}", what)
            for idx, (what, _key) in enumerate(fixed_window_shortcut_rows())
        ),
    ]

    # 1. Every key is visible in Settings > Keys and dictation (Hotkeys).
    page.show_section("keys")
    qapp.processEvents()
    for hotkey in Hotkey:
        assert card.lines[hotkey.value].isVisible()
    for action in WindowAction:
        assert card.local[f"window.{action.value}"].isVisible()
    for line in LineKey:
        assert card.local[f"line.{line.value}"].isVisible()
    assert card.line_switch.isVisible()
    assert card.fixed_shortcuts.isVisible()
    assert page.dictation_card.isVisible()

    # 2. Every key is found in Settings search by its title.
    page.show_rows()
    qapp.processEvents()
    for result_key, title in expected:
        field.setText(title)
        qapp.processEvents()
        button = page.findChild(QAbstractButton, f"settings.result.{result_key}")
        assert button is not None and button.isVisible(), (result_key, title)

    # 3. Searching by a key binding (e.g. "F2" or "Ctrl+F") finds Rename / Find.
    field.setText("F2")
    qapp.processEvents()
    rename_result = page.findChild(
        QAbstractButton, "settings.result.hotkey.window.rename"
    )
    assert rename_result is not None and rename_result.isVisible()
    assert "F2" in rename_result.text()

    field.setText("Ctrl+F")
    qapp.processEvents()
    find_result = page.findChild(QAbstractButton, "settings.result.hotkey.window.find")
    assert find_result is not None and find_result.isVisible()

    # 4. Opening a search result lands on Keys, focuses that key box, and lights its row.
    QTest.mouseClick(rename_result, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    rename_row = card.local["window.rename"]
    assert rename_row.isVisible()
    assert rename_row.box.hasFocus()
    assert rename_row.property("lit") is True


@pytest.mark.row(54)
def test_row54_settings_find_and_back_follow_rebinds_and_never_steal_from_key_box(
    qapp: QApplication,
) -> None:
    keys = LocalKeys()
    _window, page = _settings_in_window(qapp, local_keys=keys)
    field = page.findChild(QLineEdit, "settings.search")
    hint = page.findChild(QLabel, "settings.search_hint")
    assert field is not None and hint is not None
    assert "F" in hint.text()

    # Rebind Find -> F3, Back -> F4
    keys.follow({"find": "f3", "back": "f4"}, {}, True)
    qapp.processEvents()
    assert hint.text() == "F3"

    # Old Ctrl+F no longer focuses search; F3 does.
    page.show_section("languages")
    qapp.processEvents()
    page.language_picker.setFocus()
    QTest.keyClick(
        page.language_picker, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier
    )
    assert not field.hasFocus()
    QTest.keyClick(page.language_picker, Qt.Key.Key_F3)
    assert field.hasFocus()

    # Inside an expanded section, old default Back does nothing; F4 collapses to overview.
    page.show_section("keys")
    qapp.processEvents()
    assert page.is_section_expanded("keys")
    back_key, back_mods = _default_back_key()
    QTest.keyClick(page, back_key, back_mods)
    assert page.is_section_expanded("keys")
    QTest.keyClick(page, Qt.Key.Key_F4)
    assert not page.is_section_expanded("keys")

    # While a KeyBox is listening inside Settings > Shortcuts & Dictation, pressing Find/Back
    # is captured by the KeyBox rather than stolen by Settings.
    page.show_section("keys")
    qapp.processEvents()
    asked: list[tuple[str, str]] = []
    page.hotkeys_card.window_key_wanted.connect(lambda n, k: asked.append((n, k)))
    box = page.hotkeys_card.local["window.rename"].box
    box.click()
    assert box.listening
    _press_key_box(box, Qt.Key.Key_F3, 0x72, Qt.KeyboardModifier.NoModifier)
    qapp.processEvents()
    assert not field.hasFocus()
    assert page.is_section_expanded("keys")
    assert not box.listening

    # Clearing Find hides the hint and disables F3.
    keys.follow({"find": ""}, {}, True)
    qapp.processEvents()
    assert hint.isHidden()
    page.show_section("languages")
    page.language_picker.setFocus()
    QTest.keyClick(page.language_picker, Qt.Key.Key_F3)
    assert not field.hasFocus()


@pytest.mark.row(54)
def test_row54_history_and_session_page_follow_rebound_find_back_and_rename(
    qapp: QApplication,
) -> None:
    archive, session_id = _make_archive()
    keys = LocalKeys()
    history = HistoryPage(archive, local_keys=keys)
    MADE.append(history)
    history.resize(900, 620)
    history.show()
    qapp.processEvents()
    assert "F2" in history.tile_actions.rename_button.toolTip()

    # Rebind Find -> F3, Back -> F4, Rename -> F5
    keys.follow({"find": "f3", "back": "f4", "rename": "f5"}, {}, True)
    qapp.processEvents()
    assert "F5" in history.tile_actions.rename_button.toolTip()

    # History: Ctrl+F does nothing, F3 focuses search.
    history.list.setFocus()
    QTest.keyClick(history.list, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert not history.search.hasFocus()
    QTest.keyClick(history.list, Qt.Key.Key_F3)
    assert history.search.hasFocus()

    # History: F2 does not rename; F5 starts inline rename.
    history.list.setFocus()
    history._select_session(session_id)
    QTest.keyClick(history.list, Qt.Key.Key_F2)
    assert not history._editing
    QTest.keyClick(history.list, Qt.Key.Key_F5)
    assert history._editing
    editor = history.list.findChild(QLineEdit)
    if editor is not None:
        QTest.keyClick(editor, Qt.Key.Key_Escape)
    qapp.processEvents()

    # SessionPage opened from History shares LocalKeys for Find, Back, and Rename.
    assert history.open_session(session_id)
    session = history.session
    assert session is not None
    qapp.processEvents()
    assert "F4" in session.back.toolTip()

    session.transcript.setFocus()
    QTest.keyClick(
        session.transcript, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier
    )
    assert not session.find_box.hasFocus()
    QTest.keyClick(session.transcript, Qt.Key.Key_F3)
    assert session.find_box.hasFocus()

    # Typing a letter rebound to Rename inside find_box types text, not Rename.
    keys.follow({"find": "f3", "back": "f4", "rename": "r"}, {}, True)
    QTest.keyClicks(session.find_box, "r")
    assert session.find_box.text() == "r"
    assert not session.title.hasFocus()

    # Pressing rebound Rename outside a text field focuses session title.
    session.transcript.setFocus()
    QTest.keyClick(session.transcript, Qt.Key.Key_R)
    assert session.title.hasFocus()

    # Old default Back does not go back; F4 emits back_wanted.
    back_spy = QSignalSpy(session.back_wanted)
    session.transcript.setFocus()
    back_key, back_mods = _default_back_key()
    QTest.keyClick(session.transcript, back_key, back_mods)
    assert back_spy.count() == 0
    QTest.keyClick(session.transcript, Qt.Key.Key_F4)
    assert back_spy.count() == 1
    archive.close()


@pytest.mark.row(54)
def test_row54_side_panel_respects_rebound_and_cleared_find_and_back(
    qapp: QApplication,
) -> None:
    keys = LocalKeys()
    host = window_of(qapp)
    MADE.append(host)
    panel = SidePanel(
        host,
        CaptionLook(),
        None,
        SourceLabel("You", "#4dd0e1"),
        SavedOccurrences(),
        local_keys=keys,
    )
    panel.resize(360, 480)
    panel.show()
    qapp.processEvents()

    keys.follow({"find": "f3", "back": "f4"}, {}, True)
    qapp.processEvents()
    assert "F4" in panel.back.toolTip()

    # Old Ctrl+F must NOT switch to transcript or focus search when rebound.
    panel.select_tab("saved")
    panel.setFocus()
    QTest.keyClick(panel, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert panel.controls.tab == "saved"
    assert not panel.search.hasFocus()

    # Rebound F3 switches to transcript and focuses search.
    QTest.keyClick(panel, Qt.Key.Key_F3)
    assert panel.controls.tab == "transcript"
    assert panel.search.hasFocus()

    # Old default Back must NOT trigger Back when rebound to F4.
    panel.controls.return_to = ("saved", None, -1)
    panel.controls.sync_controls()
    panel.canvas.setFocus()
    back_key, back_mods = _default_back_key()
    QTest.keyClick(panel.canvas, back_key, back_mods)
    assert panel.controls.tab == "transcript"
    QTest.keyClick(panel.canvas, Qt.Key.Key_F4)
    assert panel.controls.tab == "saved"


@pytest.mark.row(54)
def test_row54_transcript_window_follows_rebound_find_and_back(
    qapp: QApplication,
) -> None:
    keys = LocalKeys()
    window = TranscriptWindow(
        "Discord.exe",
        made_up(),
        DISCORD,
        TranscriptChoices(),
        local_keys=keys,
    )
    MADE.append(window)
    window.show()
    qapp.processEvents()

    keys.follow({"find": "f3", "back": "f4"}, {}, True)

    window.list.setFocus()
    QTest.keyClick(window.list, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert not window.search.hasFocus()
    QTest.keyClick(window.list, Qt.Key.Key_F3)
    assert window.search.hasFocus()

    key = window.transcript.lines[0].key
    assert window.show_saved_line(key, [key], row_id="words", offset=0)
    qapp.processEvents()
    assert window.line_navigation.isVisible()
    back_spy = QSignalSpy(window.back_wanted)
    window.list.setFocus()
    back_key, back_mods = _default_back_key()
    QTest.keyClick(window.list, back_key, back_mods)
    assert back_spy.count() == 0
    QTest.keyClick(window.list, Qt.Key.Key_F4)
    assert back_spy.count() == 1


@pytest.mark.row(54)
def test_row54_words_page_table_and_detail_follow_find_back_and_rename(
    qapp: QApplication,
) -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.caption_finished("c1", tools.words_in("研究"), False)
    entry_id = EntryId(tools.dictionary.lookup("电脑")[0].entry_id)
    tools.vocabulary.save(
        entry_id,
        "电脑",
        "電腦",
        "diàn nǎo",
        "computer",
        LookupContext(sentence="我的电脑"),
    )
    tools.vocabulary.save_sentence(
        (SentencePart("我的电脑", "My computer", (), "Discord"),),
        "我的电脑",
        "My computer",
        "zh",
        spoken_language="zh",
    )

    keys = LocalKeys()
    page = WordsPage(tools, local_keys=keys)
    MADE.append(page)
    page.resize(960, 680)
    page.show()
    page.select_tab(0)
    qapp.processEvents()

    keys.follow({"find": "f3", "back": "f4", "rename": "f5"}, {}, True)
    qapp.processEvents()
    assert "F4" in page.word_detail.back.toolTip()

    # Sentences tab: Ctrl+F ignored, F3 focuses sentences.search.
    page.activateWindow()
    page.sentences.sort.setFocus()
    qapp.processEvents()
    QTest.keyClick(
        page.sentences.sort, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier
    )
    assert not page.sentences.search.hasFocus()
    _press_window_shortcut(page, Qt.Key.Key_F3)
    qapp.processEvents()
    focused = qapp.focusWidget()
    active = qapp.activeWindow()
    assert page.sentences.search.hasFocus(), (
        f"focus={focused.objectName() if focused else None!r} "
        f"active={active is page} isActive={page.isActiveWindow()} "
        f"sortVis={page.sentences.sort.isVisible()} "
        f"sortEn={page.sentences.sort.isEnabled()} "
        f"sortFocus={page.sentences.sort.hasFocus()} "
        f"searchVis={page.sentences.search.isVisible()} "
        f"searchEn={page.sentences.search.isEnabled()} "
        f"winFocus={page.focusWidget().objectName() if page.focusWidget() else None!r} "
        f"focusWin={qapp.focusWindow() is page.windowHandle()} "
        f"outer={page._outer.currentIndex()} tab={page.tabs.currentIndex()}"
    )

    # Words tab: F3 focuses words.search; F5 (not F2) activates Rename/Edit on table.
    page.select_tab(TAB_WORDS)
    qapp.processEvents()
    page.words.setFocus()
    page.words.setCurrentIndex(page.words.words.index(0, 0))
    QTest.keyClick(page.words, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    assert not page.search.hasFocus()
    QTest.keyClick(page.words, Qt.Key.Key_F3)
    assert page.search.hasFocus()

    def save_note() -> None:
        dialog = qapp.activeModalWidget()
        if isinstance(dialog, QDialog):
            editor = dialog.findChild(QPlainTextEdit, "words.note_editor.text")
            if editor is not None:
                editor.setPlainText("keyboard note")
            dialog.accept()

    timer = QTimer(singleShot=True)
    timer.timeout.connect(save_note)
    page.words.setFocus()
    timer.start(0)
    QTest.keyClick(page.words, Qt.Key.Key_F2)
    assert timer.isActive()
    assert not page.word_detail.isVisible()
    QTest.keyClick(page.words, Qt.Key.Key_F5)
    timer.stop()
    saved = tools.vocabulary.saved_word(entry_id)
    assert saved is not None and saved.note == "keyboard note"
    assert not page.word_detail.isVisible()

    page.show_filter.buttons[3].click()  # All
    row = next(i for i, item in enumerate(page.words.words.items) if not item.saved)
    page.words.setCurrentIndex(page.words.words.index(row, 0))
    page.words.setFocus()
    timer.start(0)
    QTest.keyClick(page.words, Qt.Key.Key_F5)
    assert timer.isActive()
    timer.stop()
    assert not page.word_detail.isVisible()

    # WordDetailView: old default Back ignored, F4 returns to list.
    page.open_word(entry_id)
    qapp.processEvents()
    assert page.word_detail.isVisible()
    back_key, back_mods = _default_back_key()
    QTest.keyClick(page.word_detail, back_key, back_mods)
    assert page.word_detail.isVisible()
    QTest.keyClick(page.word_detail, Qt.Key.Key_F4)
    qapp.processEvents()
    assert not page.word_detail.isVisible()


def test_typing_into_unfocused_line_edit_does_not_trigger_window_keys(
    qapp: QApplication,
) -> None:
    """QTest.keyClicks / direct key delivery to a QLineEdit inside a window must treat
    the target edit as typing so single-letter window keys (P, O) never steal
    characters."""
    from PySide6.QtWidgets import QLineEdit, QVBoxLayout, QWidget

    from polyglotic_desktop.core.listening.window_actions import WindowAction
    from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys, bind_window_keys

    keys = LocalKeys()
    host = QWidget()
    MADE.append(host)
    layout = QVBoxLayout(host)
    other = QWidget(host)
    other.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    search = QLineEdit(host)
    layout.addWidget(other)
    layout.addWidget(search)
    fired: list[WindowAction] = []
    bind_window_keys(
        host,
        keys,
        {
            WindowAction.SIDE_PANEL: lambda: fired.append(WindowAction.SIDE_PANEL),
            WindowAction.OPEN: lambda: fired.append(WindowAction.OPEN),
        },
    )
    host.show()
    other.setFocus()
    qapp.processEvents()
    assert not search.hasFocus()

    QTest.keyClicks(search, "Synthetic caption")
    qapp.processEvents()
    assert search.text() == "Synthetic caption"
    assert fired == []


def test_bind_window_keys_uses_owner_filter_not_app_wide_dispatcher(
    qapp: QApplication,
) -> None:
    """bind_window_keys must attach its filter to the owner widget rather than
    installing an application-wide QApplication event filter."""
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.core.listening.window_actions import WindowAction
    from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys, bind_window_keys

    keys = LocalKeys()
    host = QWidget()
    MADE.append(host)
    before = len(
        qapp.findChildren(QObject, options=Qt.FindChildOption.FindDirectChildrenOnly)
    )
    filt = bind_window_keys(host, keys, {WindowAction.FIND: lambda: None})
    after = len(
        qapp.findChildren(QObject, options=Qt.FindChildOption.FindDirectChildrenOnly)
    )
    assert filt is not None
    assert filt.parent() is host
    assert after == before


def _press_window_shortcut(
    window: QWidget,
    key: Qt.Key,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    """Deliver a real window-level key event through Qt's QShortcutMap."""
    handle = (window.window() or window).windowHandle()
    assert handle is not None
    QTest.keyClick(handle, key, modifiers)


def test_duplicate_window_keys_resolve_by_order_without_shortcut_ambiguity(
    qapp: QApplication,
) -> None:
    """Binding two WindowActions to the same key must resolve in window_actions.ORDER
    without triggering QShortcut ambiguity — on a single owner (SessionPage), dual
    bindings on one owner (SettingsPage), and nested owners (WordsPage +
    WordDetail)."""
    archive, session_id = _make_archive()
    try:
        # 1. Single owner with multiple actions (SessionPage: FIND + BACK + RENAME).
        keys = LocalKeys()
        history = HistoryPage(archive, local_keys=keys)
        MADE.append(history)
        history.resize(900, 620)
        history.show()
        assert history.open_session(session_id)
        session = history.session
        assert session is not None
        qapp.processEvents()

        # Rebind FIND and BACK (and RENAME) to the SAME key (F3).
        # ORDER puts FIND before BACK and RENAME, so FIND must fire, not ambiguity.
        keys.follow({"find": "f3", "back": "f3", "rename": "f3"}, {}, True)
        qapp.processEvents()
        back_spy = QSignalSpy(session.back_wanted)
        session.window().activateWindow()
        session.transcript.setFocus()
        qapp.processEvents()
        _press_window_shortcut(session, Qt.Key.Key_F3)
        qapp.processEvents()
        assert session.find_box.hasFocus()
        assert back_spy.count() == 0
        assert not session.title.hasFocus()

        # 2. Same owner bound twice (SettingsPage: _SettingsFinder FIND + page BACK).
        s_keys = LocalKeys()
        s_window, s_page = _settings_in_window(qapp, local_keys=s_keys)
        s_page.show_section("keys")
        qapp.processEvents()
        s_keys.follow({"find": "f3", "back": "f3"}, {}, True)
        qapp.processEvents()
        field = s_page.findChild(QLineEdit, "settings.search")
        assert field is not None
        s_window.activateWindow()
        keys_header = s_page.findChild(QAbstractButton, "settings.group.keys")
        assert keys_header is not None
        keys_header.setFocus()
        qapp.processEvents()
        _press_window_shortcut(s_window, Qt.Key.Key_F3)
        qapp.processEvents()
        assert field.hasFocus()
        assert s_page.is_section_expanded("keys")

        # 3. Nested owners (WordsPage FIND + child SavedSentences BACK).
        tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
        tools.vocabulary.save_sentence(
            (SentencePart("我的电脑", "My computer", (), "Discord"),),
            "我的电脑",
            "My computer",
            "zh",
            spoken_language="zh",
        )
        w_keys = LocalKeys()
        w_page = WordsPage(tools, local_keys=w_keys)
        MADE.append(w_page)
        w_page.resize(960, 680)
        w_page.show()
        w_page.select_tab(0)
        qapp.processEvents()
        w_keys.follow({"find": "f3", "back": "f3"}, {}, True)
        qapp.processEvents()
        w_page.activateWindow()
        w_page.sentences.sort.setFocus()
        qapp.processEvents()
        _press_window_shortcut(w_page, Qt.Key.Key_F3)
        qapp.processEvents()
        # FIND wins over BACK in ORDER, so no ambiguous shortcut swallows F3.
        assert w_page.sentences.search.hasFocus()
    finally:
        archive.close()


def test_real_shortcut_dispatch_never_steals_editing_chords_from_text_fields(
    qapp: QApplication,
) -> None:
    """When a WindowAction is bound to an editing chord that a text field does not
    accept in ShortcutOverride (e.g. Ctrl+Up, Alt+Backspace) or a typing key, real
    QShortcutMap dispatch must yield via ShortcutOverride so the text widget receives
    the KeyPress instead of having it swallowed."""
    from PySide6.QtWidgets import QPlainTextEdit, QVBoxLayout

    from polyglotic_desktop.ui_next.kit.line_actions import bind_window_keys

    received: list[tuple[int, Qt.KeyboardModifier]] = []

    class RecordingEdit(QPlainTextEdit):
        def keyPressEvent(self, event: QKeyEvent) -> None:
            received.append((event.key(), event.modifiers()))
            super().keyPressEvent(event)

    keys = LocalKeys()
    keys.follow(
        {"find": "ctrl+up", "back": "alt+backspace", "rename": "r"},
        {},
        True,
    )
    host = QWidget()
    MADE.append(host)
    layout = QVBoxLayout(host)
    edit = RecordingEdit(host)
    other = QWidget(host)
    other.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    layout.addWidget(edit)
    layout.addWidget(other)
    fired: list[WindowAction] = []
    bind_window_keys(
        host,
        keys,
        {
            WindowAction.FIND: lambda: fired.append(WindowAction.FIND),
            WindowAction.BACK: lambda: fired.append(WindowAction.BACK),
            WindowAction.RENAME: lambda: fired.append(WindowAction.RENAME),
        },
    )
    host.resize(400, 300)
    host.show()
    host.activateWindow()
    edit.setFocus()
    qapp.processEvents()

    _press_window_shortcut(host, Qt.Key.Key_Up, Qt.KeyboardModifier.ControlModifier)
    _press_window_shortcut(host, Qt.Key.Key_Backspace, Qt.KeyboardModifier.AltModifier)
    _press_window_shortcut(host, Qt.Key.Key_R)
    qapp.processEvents()

    assert fired == []
    assert (Qt.Key.Key_Up, Qt.KeyboardModifier.ControlModifier) in received
    assert (Qt.Key.Key_Backspace, Qt.KeyboardModifier.AltModifier) in received
    assert edit.toPlainText() == "r"

    # Outside the text field, all three shortcuts still fire via QShortcutMap.
    other.setFocus()
    qapp.processEvents()
    _press_window_shortcut(host, Qt.Key.Key_Up, Qt.KeyboardModifier.ControlModifier)
    _press_window_shortcut(host, Qt.Key.Key_Backspace, Qt.KeyboardModifier.AltModifier)
    _press_window_shortcut(host, Qt.Key.Key_R)
    qapp.processEvents()
    assert fired == [WindowAction.FIND, WindowAction.BACK, WindowAction.RENAME]


def test_window_keys_shifted_punctuation_numpad_enter_and_no_hotkey_clash(
    qapp: QApplication,
) -> None:
    """Shifted punctuation (shift+slash -> Key_Question) and numpad Key_Enter work via
    real QShortcutMap dispatch, clearing a key removes its shortcut live, and
    app-scoped LocalHotkeys never clash ambiguously."""
    from PySide6.QtWidgets import QVBoxLayout

    from polyglotic_desktop.core.listening.dictation_keys import DictationKey
    from polyglotic_desktop.main import LocalHotkeys
    from polyglotic_desktop.ui_next.kit.line_actions import bind_window_keys

    class ConsumingChild(QWidget):
        def keyPressEvent(self, event: QKeyEvent) -> None:
            event.accept()

    keys = LocalKeys()
    keys.follow({"find": "shift+slash", "rename": "enter"}, {}, True)
    host = QWidget()
    MADE.append(host)
    layout = QVBoxLayout(host)
    focus_target = ConsumingChild(host)
    focus_target.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    layout.addWidget(focus_target)
    fired: list[WindowAction] = []
    bind_window_keys(
        host,
        keys,
        {
            WindowAction.FIND: lambda: fired.append(WindowAction.FIND),
            WindowAction.RENAME: lambda: fired.append(WindowAction.RENAME),
        },
    )
    host.resize(320, 200)
    host.show()
    host.activateWindow()
    focus_target.setFocus()
    qapp.processEvents()

    # Shifted slash arrives as Key_Question + ShiftModifier; numpad Enter as Key_Enter.
    _press_window_shortcut(host, Qt.Key.Key_Question, Qt.KeyboardModifier.ShiftModifier)
    _press_window_shortcut(host, Qt.Key.Key_Enter)
    qapp.processEvents()
    assert fired == [WindowAction.FIND, WindowAction.RENAME]

    # Clearing FIND removes its shortcut live.
    fired.clear()
    keys.follow({"find": "", "rename": "enter"}, {}, True)
    qapp.processEvents()
    _press_window_shortcut(host, Qt.Key.Key_Question, Qt.KeyboardModifier.ShiftModifier)
    qapp.processEvents()
    assert fired == []

    # App-scoped LocalHotkeys on a MainWindow takes precedence without ambiguous clash.
    hotkey_fired: list[str] = []
    local_hotkeys = LocalHotkeys(qapp, hotkey_fired.append)
    window = MainWindow(QAction("Quit"))
    MADE.append(window)
    page = QWidget()
    page.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    window.add_page("home", "Home", page)
    window_fired: list[WindowAction] = []
    keys.follow({"find": "f9"}, {}, True)
    bind_window_keys(
        page, keys, {WindowAction.FIND: lambda: window_fired.append(WindowAction.FIND)}
    )
    f9 = DictationKey.parse("f9")
    assert f9 is not None
    local_hotkeys.set_bindings({f9: "lock"})
    try:
        window.resize(600, 400)
        window.show()
        window.activateWindow()
        page.setFocus()
        qapp.processEvents()
        _press_window_shortcut(window, Qt.Key.Key_F9)
        qapp.processEvents()
        assert hotkey_fired == ["lock"]
        assert window_fired == []
    finally:
        local_hotkeys.set_bindings({})
        qapp.removeEventFilter(local_hotkeys)
        shiboken6.delete(local_hotkeys)


def test_window_keys_work_in_caption_and_joined_windows(qapp: QApplication) -> None:
    """WindowAction.SIDE_PANEL and OPEN still work in standalone CaptionWindow and
    JoinedWindow and follow live rebinds."""
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.views.caption_window import JoinedChoices

    keys = LocalKeys()
    host = window_of(qapp)
    host.local_keys = keys
    MADE.append(host)
    panel_spy = QSignalSpy(host.transcript_wanted)
    open_spy = QSignalSpy(host.saved_sentences_wanted)
    host.show()
    host.setFocus()
    qapp.processEvents()

    QTest.keyClick(host, Qt.Key.Key_P)
    QTest.keyClick(host, Qt.Key.Key_O)
    assert panel_spy.count() == 1
    assert open_spy.count() == 1

    # Rebind live and clear OPEN.
    keys.follow({"side_panel": "f6", "open": ""}, {}, True)
    QTest.keyClick(host, Qt.Key.Key_P)
    QTest.keyClick(host, Qt.Key.Key_O)
    assert panel_spy.count() == 1
    assert open_spy.count() == 1
    QTest.keyClick(host, Qt.Key.Key_F6)
    assert panel_spy.count() == 2

    # JoinedWindow hosts CaptionWindow columns; keys still reach column when focused.
    joined = JoinedWindow(JoinedChoices())
    MADE.append(joined)
    col = window_of(qapp)
    col.local_keys = keys
    col_spy = QSignalSpy(col.transcript_wanted)
    joined.set_columns([col])
    joined.show()
    col.setFocus()
    qapp.processEvents()
    QTest.keyClick(col, Qt.Key.Key_F6)
    assert col_spy.count() == 1


@pytest.mark.row(51)
def test_row51_mac_shortcut_modifier_aliases_match_in_settings_search(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS, HotkeysCard renders Apple modifier symbols (⌘F, ⌃[, ⌃⌘D, ⌥←, ⌘↩,
    etc.). Searching with ASCII modifier names, plus-joined, spaced, or native symbols
    finds the matching hotkey without falsely matching unrelated settings."""
    monkeypatch.setattr(os_words, "on_a_mac", lambda: True)
    keys = LocalKeys()
    _window, page = _settings_in_window(qapp, local_keys=keys)
    card: HotkeysCard = page.hotkeys_card
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None

    # Confirm macOS symbol formatting is active on the real HotkeysCard boxes.
    assert card.local["window.find"].box.text() == "⌘F"
    assert card.local["window.back"].box.text() == "⌃["

    # Rebind Lock to Control+Command+D (⌃⌘D), Pause to Option+Left, Hide to Shift+P.
    card.show_keys(
        {"lock": "ctrl+win+d", "pause": "alt+left", "hide": "shift+p"},
        (),
    )
    assert card.lines["lock"].box.text() == "⌃⌘D"
    assert card.lines["pause"].box.text() == "⌥Left arrow"
    assert card.lines["hide"].box.text() == "⇧P"

    def visible_results(query: str) -> list[str]:
        field.setText(query)
        qapp.processEvents()
        return sorted(
            btn.objectName()
            for btn in page.findChildren(QAbstractButton)
            if btn.objectName().startswith("settings.result.") and btn.isVisible()
        )

    # 1. Find (⌘F) matches Ctrl+F, Cmd+F, Command+F, ⌘F, spaced forms, and
    #    unrelated settings do not falsely match Ctrl+F.
    assert visible_results("Ctrl+F") == ["settings.result.hotkey.window.find"]
    for query in ("Cmd+F", "Command+F", "⌘F", "Ctrl + F", "Cmd F", "Ctrl F"):
        assert "settings.result.hotkey.window.find" in visible_results(query), query
    assert "settings.result.hotkey.window.back" not in visible_results("Ctrl+F")
    assert "settings.result.hotkey.lock" not in visible_results("Ctrl+F")

    # 2. Back (⌃[) matches Control+[ and Ctrl+[.
    for query in ("Control+[", "Ctrl+[", "Ctrl + [", "⌃["):
        assert "settings.result.hotkey.window.back" in visible_results(query), query

    # 3. Multi-modifier chord (⌃⌘D) matches Apple and standard modifier orders.
    for query in (
        "Control+Command+D",
        "Ctrl+Cmd+D",
        "Ctrl+Command+D",
        "Cmd+Ctrl+D",
        "Ctrl + Cmd + D",
        "Control Command D",
        "⌃⌘D",
    ):
        assert "settings.result.hotkey.lock" in visible_results(query), query

    # 4. Option / Alt and Shift modifiers match displayed Mac shortcuts.
    for query in ("Opt+Left", "Option+Left", "Alt+Left"):
        assert "settings.result.hotkey.pause" in visible_results(query), query
    assert "settings.result.hotkey.hide" in visible_results("Shift+P")

    # 5. Arrow and return symbols paired with modifiers (e.g. Qt NativeText ⌥←, ⌘↩).
    card.local["window.open"].box.setText("⌥←")
    card.local["window.side_panel"].box.setText("⌘↩")
    for query in ("Opt+Left", "Option+Left", "Alt+Left", "⌥←"):
        assert "settings.result.hotkey.window.open" in visible_results(query), query
    for query in ("Cmd+Return", "Cmd+Enter", "Command+Return", "Ctrl+Enter", "⌘↩"):
        assert "settings.result.hotkey.window.side_panel" in visible_results(query), (
            query
        )

    # 6. Slash key (⌘/), side-prefixed modifier (Right ⌘), and non-shortcut arrow text.
    card.local["window.open"].box.setText("⌘/")
    for query in ("Cmd+/", "Ctrl+/", "Command+/"):
        assert "settings.result.hotkey.window.open" in visible_results(query), query

    card.local["window.side_panel"].box.setText("Right ⌘")
    for query in ("Right Ctrl", "Right Cmd", "Right Command", "Right ⌘"):
        assert "settings.result.hotkey.window.side_panel" in visible_results(query), (
            query
        )

    card.local["window.rename"].box.setText("Japanese → English")
    assert "settings.result.hotkey.window.rename" not in visible_results("right")


@pytest.mark.row(54)
def test_mac_window_action_back_uses_control_left_bracket_across_surfaces(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On macOS, WindowAction.BACK is ⌃[ (MetaModifier + [), Option+Left (Alt+Left)
    never triggers Back or hijacks editing, and SessionPage's Ctrl+[ (⌘[ on Mac)
    Previous caption shortcut stays intact."""
    import numpy as np

    from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
    from polyglotic_desktop.ports.history import SessionMark
    from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

    class _SilentSpeaker:
        def voices(self) -> tuple[Voice, ...]:
            return (Voice("v1", "English", "en"),)

        def say(
            self,
            text: str,
            voice: Voice,
            rate: float,
            sounding: Sounding,
            ended: Ended,
        ) -> None:
            ended(True)

        def play_clip(
            self,
            load: LocalPlayback,
            sounding: Sounding,
            ended: Ended,
            fallback: tuple[str, Voice] | None = None,
        ) -> None:
            pass

        def stop(self) -> None:
            pass

    monkeypatch.setattr(os_words, "on_a_mac", lambda: True)
    keys = LocalKeys()
    assert keys.window_key_label(WindowAction.BACK) == "⌃["

    started = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    archive = history_archive(rules=Retention())
    session_id = "session-mac-back"
    at = started.isoformat()
    header = SessionHeader(
        id=session_id,
        started_at=at,
        ended_at=at,
        app_category="browser",
        source_id="Browser",
        languages="zh",
        title="Morning news",
        notes="",
        keep=True,
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                session_id=session_id,
                number=1,
                at=at,
                original="第一句",
                translation="First line",
                start_ms=1_000,
                end_ms=3_000,
            ),
            SessionLine(
                session_id=session_id,
                number=2,
                at=at,
                original="第二句",
                translation="Second line",
                start_ms=15_000,
                end_ms=18_000,
            ),
        ],
    )
    archive.add_mark(SessionMark(session_id, 1, "sentence", "saved-1", 0, 3))

    rate = 8_000
    pcm = np.zeros(30 * rate, dtype=np.float32)
    stretch = Stretch(
        "Browser", 0.0, rate, len(pcm), lambda off, cnt: pcm[off : off + cnt]
    )
    audio = RecordedSession((stretch,), rate, has_history_timing=True)

    history = HistoryPage(archive, local_keys=keys)
    history.playback_for = lambda _sid: SessionPlayback(
        audio, _SilentSpeaker(), lambda *_: None
    )
    main = MainWindow(QAction("Quit"))
    MADE.append(main)
    main.add_page("home", "Home", QWidget())
    main.add_history_page(history, history_kept=True)
    main.go_to("history")
    main.resize(1120, 740)
    main.show()
    main.activateWindow()
    qapp.processEvents()

    try:
        # 1. SessionPage: Option+Left does not trigger Back; Ctrl+[ keeps Previous
        # caption working; ⌃[ triggers Back and restores focus to history.list.
        assert history.open_session(session_id, open_saved=True)
        qapp.processEvents()
        session = history.session
        assert session is not None and session.playback is not None
        assert "⌃[" in session.back.toolTip()

        QTest.mouseClick(session.playback.next_caption, Qt.MouseButton.LeftButton)
        QTest.mouseClick(session.playback.next_caption, Qt.MouseButton.LeftButton)
        assert session.playback.timeline.value() == 15_000

        session.transcript.setFocus()
        qapp.processEvents()
        QTest.keyClick(
            session.transcript, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier
        )
        qapp.processEvents()
        assert history.session is session

        # Ctrl+[ (⌘[ on macOS) jumps to the previous caption without closing SessionPage.
        QTest.keyClick(
            session.transcript,
            Qt.Key.Key_BracketLeft,
            Qt.KeyboardModifier.ControlModifier,
        )
        qapp.processEvents()
        assert history.session is session
        assert session.playback.timeline.value() == 1_000

        # Option+Left while editing inside find_box stays an editing chord, not Back.
        session.find_box.setFocus()
        session.find_box.setText("hello world")
        session.find_box.setCursorPosition(len("hello world"))
        QTest.keyClick(
            session.find_box, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier
        )
        qapp.processEvents()
        assert history.session is session

        # ⌃[ (MetaModifier + [) triggers Back and restores focus to history.list.
        session.transcript.setFocus()
        qapp.processEvents()
        QTest.keyClick(
            session.transcript,
            Qt.Key.Key_BracketLeft,
            Qt.KeyboardModifier.MetaModifier,
        )
        qapp.processEvents()
        assert history.session is None and history.list.isVisible()
        assert QApplication.activeWindow() is main
        assert main.focusWidget() is history.list

        # ⌃[ also triggers Back when focus is on session.saved.
        assert history.open_session(session_id, open_saved=True)
        qapp.processEvents()
        session = history.session
        assert session is not None
        session.saved.setFocus()
        qapp.processEvents()
        QTest.keyClick(
            session.saved,
            Qt.Key.Key_BracketLeft,
            Qt.KeyboardModifier.MetaModifier,
        )
        qapp.processEvents()
        assert history.session is None and history.list.isVisible()
        assert main.focusWidget() is history.list

        # 2. SidePanel: Alt+Left does not trigger Back; ⌃[ returns to Saved tab.
        host = window_of(qapp)
        MADE.append(host)
        panel = SidePanel(
            host,
            CaptionLook(),
            None,
            SourceLabel("You", "#4dd0e1"),
            SavedOccurrences(),
            local_keys=keys,
        )
        MADE.append(panel)
        panel.resize(360, 480)
        panel.show()
        panel.activateWindow()
        qapp.processEvents()
        assert "⌃[" in panel.back.toolTip()
        panel.select_tab("transcript")
        panel.controls.return_to = ("saved", None, -1)
        panel.controls.sync_controls()
        panel.canvas.setFocus()
        QTest.keyClick(panel.canvas, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
        qapp.processEvents()
        assert panel.controls.tab == "transcript"
        QTest.keyClick(
            panel.canvas, Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier
        )
        qapp.processEvents()
        assert panel.controls.tab == "saved"

        # 3. TranscriptWindow: Alt+Left does not trigger Back; ⌃[ emits back_wanted.
        transcript_window = TranscriptWindow(
            "Discord.exe",
            made_up(),
            DISCORD,
            TranscriptChoices(),
            local_keys=keys,
        )
        MADE.append(transcript_window)
        transcript_window.show()
        transcript_window.activateWindow()
        qapp.processEvents()
        key = transcript_window.transcript.lines[0].key
        assert transcript_window.show_saved_line(key, [key], row_id="words", offset=0)
        qapp.processEvents()
        back_spy = QSignalSpy(transcript_window.back_wanted)
        transcript_window.list.setFocus()
        QTest.keyClick(
            transcript_window.list, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier
        )
        qapp.processEvents()
        assert back_spy.count() == 0
        QTest.keyClick(
            transcript_window.list,
            Qt.Key.Key_BracketLeft,
            Qt.KeyboardModifier.MetaModifier,
        )
        qapp.processEvents()
        assert back_spy.count() == 1
    finally:
        archive.close()


@pytest.mark.row(54)
def test_mac_window_action_back_rebind_unbinds_control_left_bracket_across_surfaces(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under simulated macOS (`os_words.on_a_mac -> True`), rebinding Back to F4
    unbinds the Mac default ⌃[ (`MetaModifier + Key_BracketLeft`) across Settings,
    SessionPage, SidePanel, TranscriptWindow, and WordsPage."""
    monkeypatch.setattr(os_words, "on_a_mac", lambda: True)
    mac_back = (Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier)

    # 1. SettingsPage
    keys = LocalKeys()
    assert keys.window_key_label(WindowAction.BACK) == "⌃["
    settings_win, settings = _settings_in_window(qapp, local_keys=keys)
    settings_win.activateWindow()
    qapp.processEvents()
    keys.follow({"back": "f4"}, {}, True)
    qapp.processEvents()
    settings.show_section("keys")
    qapp.processEvents()
    assert settings.is_section_expanded("keys")
    QTest.keyClick(settings, *mac_back)
    qapp.processEvents()
    assert settings.is_section_expanded("keys")
    QTest.keyClick(settings, Qt.Key.Key_F4)
    qapp.processEvents()
    assert not settings.is_section_expanded("keys")
    settings_win.close()

    # 2. SessionPage
    archive, session_id = _make_archive()
    try:
        keys = LocalKeys()
        history = HistoryPage(archive, local_keys=keys)
        MADE.append(history)
        history.resize(900, 620)
        history.show()
        history.activateWindow()
        qapp.processEvents()
        assert history.open_session(session_id)
        session = history.session
        assert session is not None
        qapp.processEvents()
        keys.follow({"back": "f4"}, {}, True)
        qapp.processEvents()
        back_spy = QSignalSpy(session.back_wanted)
        session.transcript.setFocus()
        QTest.keyClick(session.transcript, *mac_back)
        qapp.processEvents()
        assert back_spy.count() == 0
        QTest.keyClick(session.transcript, Qt.Key.Key_F4)
        qapp.processEvents()
        assert back_spy.count() == 1
        history.close()

        # 3. SidePanel
        keys = LocalKeys()
        host = window_of(qapp)
        MADE.append(host)
        panel = SidePanel(
            host,
            CaptionLook(),
            None,
            SourceLabel("You", "#4dd0e1"),
            SavedOccurrences(),
            local_keys=keys,
        )
        MADE.append(panel)
        panel.resize(360, 480)
        panel.show()
        panel.activateWindow()
        qapp.processEvents()
        keys.follow({"back": "f4"}, {}, True)
        qapp.processEvents()
        panel.select_tab("transcript")
        panel.controls.return_to = ("saved", None, -1)
        panel.controls.sync_controls()
        panel.canvas.setFocus()
        QTest.keyClick(panel.canvas, *mac_back)
        qapp.processEvents()
        assert panel.controls.tab == "transcript"
        QTest.keyClick(panel.canvas, Qt.Key.Key_F4)
        qapp.processEvents()
        assert panel.controls.tab == "saved"
        panel.close()
        host.close()

        # 4. TranscriptWindow
        keys = LocalKeys()
        transcript_window = TranscriptWindow(
            "Discord.exe",
            made_up(),
            DISCORD,
            TranscriptChoices(),
            local_keys=keys,
        )
        MADE.append(transcript_window)
        transcript_window.show()
        transcript_window.activateWindow()
        qapp.processEvents()
        keys.follow({"back": "f4"}, {}, True)
        qapp.processEvents()
        key = transcript_window.transcript.lines[0].key
        assert transcript_window.show_saved_line(key, [key], row_id="words", offset=0)
        qapp.processEvents()
        tw_back = QSignalSpy(transcript_window.back_wanted)
        transcript_window.list.setFocus()
        QTest.keyClick(transcript_window.list, *mac_back)
        qapp.processEvents()
        assert tw_back.count() == 0
        QTest.keyClick(transcript_window.list, Qt.Key.Key_F4)
        qapp.processEvents()
        assert tw_back.count() == 1
        transcript_window.close()

        # 5. WordsPage WordDetailView
        keys = LocalKeys()
        tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
        entry_id = EntryId(tools.dictionary.lookup("电脑")[0].entry_id)
        tools.vocabulary.save(
            entry_id,
            "电脑",
            "電腦",
            "diàn nǎo",
            "computer",
            LookupContext(sentence="我的电脑"),
        )
        words_page = WordsPage(tools, local_keys=keys)
        MADE.append(words_page)
        words_page.resize(960, 680)
        words_page.show()
        words_page.activateWindow()
        qapp.processEvents()
        keys.follow({"back": "f4"}, {}, True)
        qapp.processEvents()
        words_page.open_word(entry_id)
        qapp.processEvents()
        assert words_page.word_detail.isVisible()
        QTest.keyClick(words_page.word_detail, *mac_back)
        qapp.processEvents()
        assert words_page.word_detail.isVisible()
        QTest.keyClick(words_page.word_detail, Qt.Key.Key_F4)
        qapp.processEvents()
        assert not words_page.word_detail.isVisible()
        words_page.close()
    finally:
        archive.close()
