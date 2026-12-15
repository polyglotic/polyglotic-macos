"""A saved sentence's card in Words (0.2.0 crosswalk rows 31 and 35,
signed): Save, Listen, Copy and Edit as icons with their keys, Show in
transcript as a labelled button with `T` that opens the kept session at the
sentence's line, with Back returning to Words; and a saved word opened lists
each sentence it was heard in, each with Listen and Show in transcript
(polyglotic-hq 1887). The app is built through `main.new_interface` where
the path runs through `main`. Made-up sentences and sessions; offscreen."""

import sqlite3
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QAction, QColor, QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui.test_main_wiring import ChangingAppList
from tests.ui_next.test_words import (
    entry,
    open_tab,
    page,
    settle,
    tools,
    wait_until,
    windows_deleted,
)
from tests.ui_next.test_words_sentences import _speech, originals, rows
from tools.dictionaries.tatoeba import Pick, add_to_pack

from polyglotic_desktop.adapters.sqlite_dictionary import (
    GuardedDictionary,
    write_dictionary,
)
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory, history_path
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.main import Interface, new_interface
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.language_tags import LanguageTag, tag_colours
from polyglotic_desktop.ui_next.line_actions import LineActionKey, actions, by_key
from polyglotic_desktop.ui_next.saved_sentence_readings import ReadingAppearance
from polyglotic_desktop.ui_next.saved_sentences import SentenceRow
from polyglotic_desktop.ui_next.toast import toast_text
from polyglotic_desktop.ui_next.word_table import Column
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = ["page", "tools", "windows_deleted"]  # the fixtures, shared

SESSION = "made-up-session"


def keep_session(archive: SqliteHistory, lines: int = 5) -> None:
    """A kept session of `lines` made-up lines, numbered from 1."""
    start = datetime(2026, 12, 1, 9, tzinfo=UTC)
    header = SessionHeader(
        SESSION,
        start.isoformat(),
        (start + timedelta(minutes=5)).isoformat(),
        "video",
        "made-up-player",
        "zh,en",
        "Made-up lesson",
        "",
        True,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(SESSION, n, start.isoformat(), f"第{n}句", f"Line {n}")
            for n in range(1, lines + 1)
        ],
    )


def save_from(
    tools: LearningTools,
    original: str,
    session_id: str | None = None,
    line: int | None = None,
    spoken_language: str = "",
) -> SavedSentence:
    return tools.vocabulary.save_sentence(
        (SentencePart(original, "Made up", (), "Made-up player"),),
        original,
        "Made up",
        "en",
        session_id,
        line,
        spoken_language,
    )


def row_of(page: WordsPage, original: str) -> SentenceRow:
    return next(r for r in rows(page) if r.sentence.original == original)


@pytest.fixture
def local_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`history_path()` on every OS, pointed into the test's folder."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    path = history_path()
    assert tmp_path in path.parents
    return path


@pytest.fixture
def app(
    qapp: QApplication, local_data: Path
) -> Iterator[tuple[Interface, LearningTools]]:
    """The app as `main`'s start builds it, with History keeping transcripts."""
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    learning = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    desktop = DesktopApp(store, learning, ChangingAppList())
    built = new_interface(desktop, store, learning, per_app=True)
    window = built.hub.window
    window.resize(1100, 800)
    window.show()
    window.activateWindow()
    QApplication.processEvents()
    yield built, learning
    window.keep_in_tray = False
    built.close()
    desktop.close()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def words_with_a_kept_line(
    built: Interface, learning: LearningTools, *, deleted: bool = False
) -> tuple[WordsPage, SentenceRow]:
    archive = built.history_archive
    assert archive is not None
    keep_session(archive)
    save_from(learning, "第3句", SESSION, 3)
    if deleted:
        archive.delete_session(SESSION)
    words = built.hub.words
    assert words is not None
    built.hub.window.go_to("words")
    settle()
    row = row_of(words, "第3句")
    assert row.more.isVisible()
    assert row.show_in_transcript.isEnabled() is (not deleted)
    return words, row


# -- 1. Show in transcript opens the kept session at the line -------------------------


def click_menu_action(row: SentenceRow, action: QAction) -> None:
    QTest.mouseClick(row.more, Qt.MouseButton.LeftButton)
    assert row.menu.isVisible()
    QTest.mouseClick(
        row.menu,
        Qt.MouseButton.LeftButton,
        pos=row.menu.actionGeometry(action).center(),
    )


@pytest.mark.row(31)
@pytest.mark.row(35)
def test_row31_show_in_transcript_opens_the_kept_session_at_the_line_and_back_returns(
    app: tuple[Interface, LearningTools],
) -> None:
    built, learning = app
    window = built.hub.window
    words, row = words_with_a_kept_line(built, learning)
    save_from(learning, "another saved occurrence", SESSION, 1)
    for number in range(14):
        save_from(learning, f"synthetic filler {number}")
    settle()
    words.ensureWidgetVisible(row)
    bar = words.verticalScrollBar()
    where = bar.value()
    assert where > 0

    click_menu_action(row, row.show_in_transcript)
    settle()

    history = window.pages["history"]
    assert isinstance(history, HistoryPage)
    assert window.current == "history"
    session = history.session
    assert session is not None and session.window() is window and session.isVisible()
    current = session.transcript.currentItem()
    assert current is not None
    assert current.data(Qt.ItemDataRole.UserRole) == 3
    assert bar.value() == where

    if not session._split_review():
        QTest.mouseClick(session.narrow_review_tab, Qt.MouseButton.LeftButton)
    saved = next(
        session.saved.item(i)
        for i in range(session.saved.count())
        if session.saved.item(i).data(Qt.ItemDataRole.UserRole) == 1
    )
    session.saved.setCurrentItem(saved)
    QTest.keyClick(session.saved, Qt.Key.Key_Return)
    assert session.transcript.isVisible()
    current = session.transcript.currentItem()
    assert current is not None and current.data(Qt.ItemDataRole.UserRole) == 1

    window.activateWindow()
    assert QTest.qWaitForWindowActive(window)
    back_key, back_mods = (
        (Qt.Key.Key_BracketLeft, Qt.KeyboardModifier.MetaModifier)
        if sys.platform == "darwin"
        else (Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    )
    QTest.keyClick(session, back_key, back_mods)
    settle()
    assert window.current == "words"
    assert history.session is None
    assert QApplication.activeWindow() is window
    assert bar.value() == where
    assert row.more.isVisible()


@pytest.mark.row(31)
def test_show_in_transcript_for_a_session_no_longer_kept_says_why_and_stays(
    app: tuple[Interface, LearningTools],
) -> None:
    built, learning = app
    window = built.hub.window
    _, row = words_with_a_kept_line(built, learning)
    assert row.findChild(QLabel, "words.sentence_no_transcript") is None

    # A session can disappear after the card was last rendered.
    archive = built.history_archive
    assert archive is not None
    archive.delete_session(SESSION)
    click_menu_action(row, row.show_in_transcript)
    settle()

    assert window.current == "words"
    assert toast_text() == "This session wasn't kept"


def test_an_expired_transcript_is_disabled_with_its_reason_on_open(
    app: tuple[Interface, LearningTools],
) -> None:
    built, learning = app
    _, row = words_with_a_kept_line(built, learning, deleted=True)
    QTest.mouseClick(row.more, Qt.MouseButton.LeftButton)
    assert row.menu.isVisible()
    assert row.show_in_transcript in row.menu.actions()
    assert not row.show_in_transcript.isEnabled()
    assert row.show_in_transcript.text() == (
        "Show in transcript — This session wasn't kept"
    )
    row.menu.close()


# -- 2. The card: four icons with keys, one labelled button ---------------------------


@pytest.mark.row(31)
def test_row31_save_listen_copy_edit_are_icons_and_show_in_transcript_is_labelled(
    page: WordsPage, tools: LearningTools
) -> None:
    """1017 §5 / 2872 / 2934: Delete (trash icon) sits on the right with
    Listen, Edit and More; Copy and Show in transcript are in the menu."""
    save_from(tools, "纸船停在蓝色码头", SESSION, 2)
    settle()
    row = rows(page)[0]
    declared = actions(saved=True, has_line=False, session_was_kept=False)
    for key, control, glyph in (
        (LineActionKey.LISTEN, row.play, Glyph.PLAY),
        (LineActionKey.EDIT, row.edit, Glyph.EDIT),
    ):
        action = by_key(declared, key)
        assert isinstance(control, GlyphButton), key
        assert control.glyph is glyph, key
        assert control.text() == "", key
        assert control.accessibleName() == action.name
        assert control.toolTip() == action.tooltip
        assert control.isVisible()
    assert isinstance(row.remove, GlyphButton)
    assert row.remove.glyph is Glyph.DELETE
    assert row.remove.text() == ""
    assert row.remove.accessibleName() == "Delete"
    assert row.remove.toolTip() == "Delete"
    assert row.remove.isVisible()
    x_of = lambda w: w.mapTo(row, w.rect().topLeft()).x()
    assert (
        x_of(row.original)
        < x_of(row.play)
        < x_of(row.edit)
        < x_of(row.remove)
        < x_of(row.more)
    )
    assert row.more.glyph is Glyph.MORE and row.more.toolTip() == "More actions"
    QTest.mouseClick(row.more, Qt.MouseButton.LeftButton)
    assert row.menu.isVisible()
    assert row.menu.actions() == [row.copy, row.show_in_transcript]
    assert row.copy.text() == "Copy"
    assert not row.show_in_transcript.isEnabled()
    assert "This session wasn't kept" in row.show_in_transcript.text()
    row.menu.close()

    page.use_transcript_opener(lambda _session, _line: True)
    settle()
    show = rows(page)[0].show_in_transcript
    assert show.isEnabled() and show.text() == "Show in transcript"


@pytest.mark.row(31)
def test_row31_each_declared_key_acts_on_the_selected_sentence(
    page: WordsPage, tools: LearningTools
) -> None:
    opened: list[tuple[str, int]] = []

    def opener(session_id: str, line: int) -> bool:
        opened.append((session_id, line))
        return True

    page.use_transcript_opener(opener)
    speaker, _, _ = _speech(page)
    save_from(tools, "纸船停在蓝色码头", SESSION, 2)
    settle()
    card = page.sentences
    QTest.mouseClick(rows(page)[0].original, Qt.MouseButton.LeftButton)
    assert rows(page)[0].selected

    QTest.keyClick(card, Qt.Key.Key_L)
    assert speaker.reads == [(("纸船停在蓝色码头",), "zh-CN")]
    QTest.keyClick(card, Qt.Key.Key_L)  # and L again stops it

    QTest.keyClick(card, Qt.Key.Key_T)
    assert opened == [(SESSION, 2)]

    QGuiApplication.clipboard().clear()
    QTest.keyClick(card, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
    assert "纸船停在蓝色码头" in QGuiApplication.clipboard().text()

    QTest.keyClick(card, Qt.Key.Key_E)
    settle()
    assert QApplication.activeModalWidget() is None
    inline = rows(page)[0].findChild(QWidget, "words.sentence_editor")
    assert inline is not None and inline.isVisible()
    edit_field = inline.findChild(QLineEdit, "words.sentence_editor.original")
    assert edit_field is not None
    QTest.keyClick(edit_field, Qt.Key.Key_Escape)
    settle()
    assert rows(page)[0].findChild(QWidget, "words.sentence_editor") is None
    assert originals(page) == ["纸船停在蓝色码头"]

    QTest.mouseClick(rows(page)[0].original, Qt.MouseButton.LeftButton)
    QTest.keyClick(card, Qt.Key.Key_S)
    settle()
    assert originals(page) == []
    QTest.keyClick(card, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    settle()
    assert originals(page) == ["纸船停在蓝色码头"]


@pytest.mark.row(30)
@pytest.mark.row(31)
def test_row31_the_language_tag_names_the_spoken_language(
    app: tuple[Interface, LearningTools],
) -> None:
    built, learning = app
    archive = built.history_archive
    assert archive is not None
    keep_session(archive, lines=0)
    header = archive.get_session(SESSION)
    assert header is not None
    archive.add_lines(
        header,
        [
            SessionLine(
                SESSION,
                number,
                header.started_at,
                f"第{number}句",
                "Made up",
                spoken_language=spoken,
            )
            for number, spoken in ((1, "zh-hant"), (3, "yue"), (4, ""))
        ],
    )
    for number in (1, 2, 3, 4):
        save_from(learning, f"第{number}句", SESSION, number)
    save_from(learning, "較舊的句子")
    built.hub.window.go_to("words")
    page = built.hub.words
    assert page is not None
    settle()

    def label_of(text: str) -> str | None:
        tag = row_of(page, text).findChild(QLabel, "words.sentence_language")
        return tag.text() if tag is not None else None

    assert label_of("第1句") == "Mandarin"
    assert label_of("第3句") == "Cantonese"
    assert label_of("第2句") is None  # the next archived line is Cantonese
    assert label_of("第4句") is None  # a legacy archived line without a code
    assert label_of("較舊的句子") is None  # a save without a transcript link
    mandarin_pill = row_of(page, "第1句").findChild(
        LanguageTag, "words.sentence_language"
    )
    assert mandarin_pill is not None
    theme = style.current()
    assert (mandarin_pill.pill_bg, mandarin_pill.pill_fg) == tag_colours(
        "zh-hant", theme, theme["SURFACE"]
    )
    all_rows = originals(page)
    card = page.sentences
    assert card.spoken.isVisible()
    card.spoken.showPopup()
    card.spoken.hidePopup()

    def choose(code: str, title: str) -> None:
        index = card.spoken.findData(code)
        assert index > 0 and card.spoken.itemText(index) == title
        card.spoken.setCurrentIndex(index)
        settle()

    choose("zh", "Mandarin")
    assert originals(page) == ["第1句"]
    choose("yue", "Cantonese")
    assert originals(page) == ["第3句"]
    assert row_of(page, "第3句").show_in_transcript.isEnabled()
    choose("", "Unknown language")
    assert set(originals(page)) == {"第2句", "第4句", "較舊的句子"}
    assert card.spoken.currentData() == ""
    card.spoken.setCurrentIndex(0)
    assert originals(page) == all_rows

    # DECISIONS #348: backfilled spoken_language survives History deletion,
    # while rows unknown to both column and SessionIndex show no pill.
    archive.delete_session(SESSION)
    card.refresh()
    assert originals(page) == all_rows
    assert label_of("第1句") == "Mandarin"
    assert label_of("第3句") == "Cantonese"
    assert label_of("第2句") is None
    assert label_of("第4句") is None
    assert label_of("較舊的句子") is None


def test_saved_sentence_renders_readings_and_colour_readings_hook(
    page: WordsPage, tools: LearningTools
) -> None:
    """1017 §7 / 2872: saved sentences render readings above original text and
    expose a hook for 2866's Colour readings setting."""
    save_from(tools, "我的电脑又卡了", spoken_language="zh")
    settle()
    row = rows(page)[0]
    assert row.original.font().pixelSize() == style.px(16)
    translation = row.translation
    assert translation is not None and translation.text() == "Made up"
    assert translation.y() - row.original.geometry().bottom() >= style.px(6)
    assert row.original.readings
    assert row.original.hasHeightForWidth()
    assert row.original.heightForWidth(320) > row.original.fontMetrics().height()

    seen: list[int] = []

    def colour_for(_text, placed, _base, _theme):
        seen.append(len(placed))
        return [QColor("#38bdf8")] * len(placed)

    page.use_reading_options(
        appearance=ReadingAppearance(colour_readings=True, colour_for=colour_for)
    )
    settle()
    row = rows(page)[0]
    row.original.grab()
    assert seen and seen[-1] == len(row.original.readings)
    assert row.original.reading_colours_used == (QColor("#38bdf8"),) * len(
        row.original.readings
    )


def test_saved_sentence_pill_uses_column_first_supports_varieties_and_omits_empty(
    app: tuple[Interface, LearningTools],
) -> None:
    """DECISIONS #348 & 1017 §7: column wins over SessionIndex, varieties share
    their base colour ('Arabic · Egyptian'), and empty has no pill."""
    built, tools = app
    archive = built.history_archive
    page = built.hub.words
    assert archive is not None and page is not None
    keep_session(archive, lines=0)
    header = archive.get_session(SESSION)
    assert header is not None
    archive.add_lines(
        header,
        [
            SessionLine(
                SESSION,
                1,
                header.started_at,
                "Stored Japanese",
                "Made up",
                spoken_language="en",
            )
        ],
    )
    save_from(tools, "Stored Japanese", SESSION, 1, spoken_language="ja")
    save_from(tools, "Egyptian dialect", spoken_language="ar-eg")
    save_from(tools, "No language stored", spoken_language="")
    built.hub.window.go_to("words")
    settle()

    ja_tag = row_of(page, "Stored Japanese").findChild(
        LanguageTag, "words.sentence_language"
    )
    eg_tag = row_of(page, "Egyptian dialect").findChild(
        LanguageTag, "words.sentence_language"
    )
    empty_tag = row_of(page, "No language stored").findChild(
        LanguageTag, "words.sentence_language"
    )
    assert ja_tag is not None and ja_tag.text() == "Japanese"
    assert eg_tag is not None and eg_tag.text() == "Arabic · Egyptian"
    assert empty_tag is None
    theme = style.current()
    assert (eg_tag.pill_bg, eg_tag.pill_fg) == tag_colours(
        "ar", theme, theme["SURFACE"]
    )
    page.use_history_lines(None)
    settle()
    assert page.sentences.spoken.isVisible()


def test_words_has_zero_1013_tooltip_violations(
    page: WordsPage, tools: LearningTools
) -> None:
    """1013 / 1017 §7: icon-only controls get 'Name (Key)'; labelled tabs,
    buttons and table cells get no tooltip."""
    save_from(tools, "我的电脑又卡了", spoken_language="zh")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    settle()

    for index in range(page.tabs.count()):
        assert page.tabs.tabToolTip(index) == ""
    row = rows(page)[0]
    assert row.more.toolTip() == "More actions"

    open_tab(page, 1)
    settle()
    model = page.words.words
    for col_index, column in enumerate(model.columns):
        tip = model.index(0, col_index).data(Qt.ItemDataRole.ToolTipRole)
        if column in (Column.SAVE, Column.KNOWN, Column.MORE):
            assert tip
        else:
            assert tip == "", column


def test_saved_word_row_icons_have_faces_at_rest(
    page: WordsPage, tools: LearningTools
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    open_tab(page, 1)
    settle()
    table = page.words
    QTest.mouseMove(table.viewport(), table.viewport().rect().topLeft())
    picture = table.viewport().grab().toImage()
    ratio = picture.devicePixelRatio()
    for column in (Column.SAVE, Column.KNOWN, Column.MORE):
        cell = table.visualRect(table.words.index(0, table.words.columns.index(column)))
        y = round(cell.center().y() * ratio)
        margin = picture.pixelColor(round(cell.left() * ratio), y)
        assert any(
            picture.pixelColor(round((cell.left() + offset) * ratio), y) != margin
            for offset in range(2, 7)
        ), column


# -- 3. A saved word opened: each sentence it was heard in ----------------------------


@pytest.mark.row(35)
def test_row35_clicking_a_saved_word_lists_its_sentences_each_with_listen_and_show_in_transcript(
    page: WordsPage, tools: LearningTools
) -> None:
    opened: list[tuple[str, int]] = []

    def opener(session_id: str, line: int) -> bool:
        opened.append((session_id, line))
        return True

    page.use_transcript_opener(opener)
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    football = entry(tools, "足球")
    tools.vocabulary.save(football, "足球", "", "", "football", LookupContext(""))
    save_from(tools, "我的电脑又卡了", SESSION, 4)
    save_from(tools, "电脑游戏很好玩")
    save_from(tools, "我们去吃饭吧", SESSION, 1)
    settle()
    card = page.sentences
    card.search.setFocus()
    QTest.keyClicks(card.search, "a previous search")
    assert wait_until(
        lambda: not card._searching.isActive() and originals(page) == [],
        timeout_ms=2000,
    )
    assert originals(page) == []
    open_tab(page, 1)
    table = page.words
    at = [item.entry_id for item in table.words.items].index(computer)
    cell = table.visualRect(
        table.words.index(at, table.words.columns.index(Column.WORD))
    )
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
    settle()

    assert page.word_detail.isVisible()
    assert page.word_detail.headword.text() == "电脑"
    heard = page.word_detail.heard
    assert sorted(h.line.original for h in heard.shown) == [
        "我的电脑又卡了",
        "电脑游戏很好玩",
    ]
    sources = heard.findChildren(QWidget, "words.heard_line.source")
    for btn in heard.findChildren(QWidget, "words.heard_line.listen"):
        assert btn.isVisible()
    linked = next(
        src
        for src, h in zip(sources, heard.shown, strict=False)
        if h.line.original == "我的电脑又卡了"
    )
    QTest.mouseClick(linked, Qt.MouseButton.LeftButton)
    assert opened == [(SESSION, 4)]


@pytest.mark.row(36)
@pytest.mark.parametrize(
    ("theme", "examples"),
    [
        ("light", "complete"),
        ("dark", "complete"),
        ("light", "absent"),
        ("light", "early"),
    ],
)
def test_row36_an_unheard_saved_word_shows_its_local_credited_examples(
    qapp: QApplication,
    tmp_path: Path,
    local_data: Path,
    theme: str,
    examples: str,
) -> None:
    path = tmp_path / "words.sqlite"
    words = [
        EntryRecord("zh:computer", "电脑", "電腦", "dian4 nao3", ("computer",), 1),
        EntryRecord("zh:football", "足球", "", "zu2 qiu2", ("football",), 2),
    ]
    write_dictionary(
        path, {}, words, {word.headword: [word.entry_id] for word in words}
    )
    if examples == "complete":
        add_to_pack(
            path,
            [
                Pick(
                    "zh:computer",
                    "我每天用电脑学习。",
                    "I use a computer to study every day.",
                    70,
                    "Example author",
                    "CC BY 2.0 FR",
                    71,
                    "Example translator",
                    "CC0 1.0",
                )
            ],
        )
    elif examples == "early":
        with sqlite3.connect(path) as db:
            db.execute(
                "CREATE TABLE examples (entry_id TEXT, position INTEGER, text TEXT, "
                "translation TEXT, sentence_id INTEGER, author TEXT, licence TEXT)"
            )
        db.close()
    file = GuardedDictionary(path)
    learning = tools_for(ChineseDictionary(file), "hsk-2025")
    for word in words:
        learning.vocabulary.save(
            entry(learning, word.headword),
            word.headword,
            word.traditional,
            word.reading,
            word.meanings[0],
            LookupContext(""),
        )
    store = MemorySettingsStore({"learning": "zh", "window_theme": theme})
    desktop = DesktopApp(store, learning, ChangingAppList())
    built = new_interface(desktop, store, learning, per_app=True)
    window = built.hub.window
    window.keep_in_tray = False
    window.resize(600, 720)
    window.show()
    try:
        window.go_to("words")
        page = built.hub.words
        assert page is not None

        def open_saved(word: str) -> None:
            open_tab(page, 1)
            table = page.words
            index = [item.entry_id for item in table.words.items].index(
                entry(learning, word)
            )
            pos = table.visualRect(
                table.words.index(index, table.words.columns.index(Column.WORD))
            ).center()
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
            settle()

        open_saved("电脑")
        assert page.word_detail.isVisible()
        assert page.word_detail.headword.text() == "电脑"
        section = page.word_detail.findChild(QWidget, "words.detail.examples")
        assert section is not None
        if examples == "complete":
            assert section.isVisible()
            labels = section.findChildren(QLabel)
            assert [each.text() for each in labels] == [
                "Examples",
                "我每天用电脑学习。",
                "I use a computer to study every day.",
                "Example author · Tatoeba #70 · CC BY 2.0 FR / Example translator · Tatoeba #71 · CC0 1.0",
            ]
            assert len(section.findChildren(QLabel, "words.example.credit")) == 1
            assert all(each.width() > 100 and each.height() > 10 for each in labels)
            assert window.grab().save(str(tmp_path / f"words-examples-{theme}.png"))
        else:
            assert not section.isVisible()
            assert not section.findChildren(QLabel)
        page.close_word()
        open_saved("足球")
        assert page.word_detail.headword.text() == "足球"
        assert not section.isVisible()
    finally:
        built.close()
        desktop.close()
        file.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.row(36)
def test_row36_examples_credit_never_duplicates_when_translation_absent_or_same(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "words.sqlite"
    words = [EntryRecord("zh:computer", "电脑", "電腦", "dian4 nao3", ("computer",), 1)]
    write_dictionary(
        path, {}, words, {word.headword: [word.entry_id] for word in words}
    )
    add_to_pack(
        path,
        [
            Pick(
                "zh:computer",
                "我每天用电脑学习。",
                "",
                70,
                "Example author",
                "CC BY 2.0 FR",
                70,
                "Example author",
                "CC BY 2.0 FR",
            ),
            Pick(
                "zh:computer",
                "我的电脑很快。",
                "My computer is fast.",
                80,
                "Same author",
                "CC BY 2.0 FR",
                80,
                "Same author",
                "CC BY 2.0 FR",
            ),
        ],
    )
    file = GuardedDictionary(path)
    learning = tools_for(ChineseDictionary(file), "hsk-2025")
    learning.vocabulary.save(
        entry(learning, "电脑"),
        "电脑",
        "電腦",
        "diàn nǎo",
        "computer",
        LookupContext(""),
    )
    page = WordsPage(learning)
    page.resize(640, 640)
    page.show()
    try:
        page.open_word(entry(learning, "电脑"))
        settle()
        section = page.word_detail.findChild(QWidget, "words.detail.examples")
        assert section is not None and section.isVisible()
        credits = [
            each.text() for each in section.findChildren(QLabel, "words.example.credit")
        ]
        assert credits == [
            "Example author · Tatoeba #70 · CC BY 2.0 FR",
            "Same author · Tatoeba #80 · CC BY 2.0 FR",
        ]
    finally:
        page.close()
        page.deleteLater()
        file.close()
        settle()
