"""A saved sentence's card in Words (0.2.0 crosswalk rows 31 and 35,
signed): Save, Listen, Copy and Edit as icons with their keys, Show in
transcript as a labelled button with `T` that opens the kept session at the
sentence's line, with Back returning to Words; and a saved word opened lists
each sentence it was heard in, each with Listen and Show in transcript
(polyglotic-hq 1887). The app is built through `main.new_interface` where
the path runs through `main`. Made-up sentences and sessions; offscreen."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QPushButton, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui.test_main_wiring import ChangingAppList
from tests.ui_next.test_words import (
    entry,
    open_tab,
    page,
    settle,
    tools,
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
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.line_actions import LineActionKey, actions, by_key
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
) -> SavedSentence:
    return tools.vocabulary.save_sentence(
        (SentencePart(original, "Made up", (), "Made-up player"),),
        original,
        "Made up",
        "saved",
        "en",
        session_id,
        line,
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
    assert row.show_in_transcript.isVisible() and row.show_in_transcript.isEnabled()
    return words, row


# -- 1. Show in transcript opens the kept session at the line -------------------------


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

    QTest.mouseClick(row.show_in_transcript, Qt.MouseButton.LeftButton)
    settle()

    history = window.pages["history"]
    assert isinstance(history, HistoryPage)
    assert window.current == "words"
    session = history.session
    assert session is not None and session.isWindow() and session.isVisible()
    current = session.transcript.currentItem()
    assert current is not None
    assert current.data(Qt.ItemDataRole.UserRole)[2] == 3
    assert bar.value() == where

    QTest.mouseClick(session.saved_tab, Qt.MouseButton.LeftButton)
    saved = next(
        session.saved.item(i)
        for i in range(session.saved.count())
        if session.saved.item(i).data(Qt.ItemDataRole.UserRole) == 1
    )
    session.saved.setCurrentItem(saved)
    QTest.keyClick(session.saved, Qt.Key.Key_Return)
    assert session.transcript.isVisible()
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)[2] == 1

    session.activateWindow()
    assert QTest.qWaitForWindowActive(session)
    QTest.keyClick(session, Qt.Key.Key_Left, Qt.KeyboardModifier.AltModifier)
    settle()
    assert window.current == "words"
    assert history.session is None
    assert bar.value() == where
    assert row.show_in_transcript.isVisible()


@pytest.mark.row(31)
def test_show_in_transcript_for_a_session_no_longer_kept_says_why_and_stays(
    app: tuple[Interface, LearningTools],
) -> None:
    built, learning = app
    window = built.hub.window
    _, row = words_with_a_kept_line(built, learning, deleted=True)

    QTest.mouseClick(row.show_in_transcript, Qt.MouseButton.LeftButton)
    settle()

    assert window.current == "words"
    assert toast_text() == "This session wasn't kept"


# -- 2. The card: four icons with keys, one labelled button ---------------------------


@pytest.mark.row(31)
def test_row31_save_listen_copy_edit_are_icons_and_show_in_transcript_is_labelled(
    page: WordsPage, tools: LearningTools
) -> None:
    save_from(tools, "纸船停在蓝色码头", SESSION, 2)
    settle()
    row = rows(page)[0]
    declared = actions(saved=True)
    for key, control in (
        (LineActionKey.SAVE, row.remove),
        (LineActionKey.LISTEN, row.play),
        (LineActionKey.COPY, row.copy),
        (LineActionKey.EDIT, row.edit),
    ):
        action = by_key(declared, key)
        assert not control.icon().isNull(), key
        assert control.text() == "", key
        assert control.accessibleName() == action.name
        assert control.toolTip() == action.tooltip
        assert control.isVisible()
    show = row.show_in_transcript
    assert isinstance(show, QPushButton)
    assert show.text() == "Show in transcript" and show.isVisible()
    # No opener (History doesn't keep transcripts): off, and it says why.
    assert not show.isEnabled()
    assert "This session wasn't kept" in show.toolTip()

    page.use_transcript_opener(lambda _session, _line: True)
    settle()
    show = rows(page)[0].show_in_transcript
    # Its tooltip names its key like the other actions (#1616, 1800-4).
    shown = by_key(declared, LineActionKey.SHOW_IN_TRANSCRIPT).tooltip
    assert show.isEnabled() and show.toolTip() == shown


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
    card = page.first.sentences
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

    editor: list[str] = []

    def press_escape_in_the_editor() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog):
            editor.append(dialog.windowTitle())
            QTest.keyClick(dialog, Qt.Key.Key_Escape)

    def stop_a_hang() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QDialog):
            dialog.reject()

    hang = QTimer(singleShot=True, interval=2000)
    hang.timeout.connect(stop_a_hang)
    hang.start()
    QTimer.singleShot(0, press_escape_in_the_editor)
    QTest.keyClick(card, Qt.Key.Key_E)
    hang.stop()
    settle()
    assert editor == ["Edit"]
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
        saved = save_from(learning, f"第{number}句", SESSION, number)
        if number == 2:
            category = learning.vocabulary.add_category("Review")
            learning.vocabulary.move_sentence(saved.id, category.id)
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
    all_rows = originals(page)
    card = page.first.sentences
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
    card.category.setCurrentIndex(card.category.findData(category.id))
    assert originals(page) == ["第2句"]
    assert card.spoken.currentData() == ""
    card.category.setCurrentIndex(0)
    card.spoken.setCurrentIndex(0)
    assert originals(page) == all_rows

    archive.delete_session(SESSION)
    card.refresh()
    assert originals(page) == all_rows
    assert all(label_of(text) is None for text in all_rows)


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
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    save_from(tools, "我的电脑又卡了", SESSION, 4)
    save_from(tools, "电脑游戏很好玩")
    save_from(tools, "我们去吃饭吧", SESSION, 1)
    other = tools.vocabulary.add_category("Another category")
    settle()
    card = page.first.sentences
    QTest.keyClicks(card.search, "a previous search")
    card.category.setCurrentIndex(card.category.findData(other.id))
    assert originals(page) == []
    open_tab(page, 1)
    table = page.first.saved
    at = [item.entry_id for item in table.words.items].index(computer)
    cell = table.visualRect(
        table.words.index(at, table.words.columns.index(Column.WORD))
    )
    # a click picks the row; a double-click opens the word (1424)
    QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=cell.center())
    settle()

    assert page.tabs.currentIndex() == 0
    assert card.title is not None and card.title.text() == "Heard in: 电脑"
    assert not card.search.text() and card.category.currentData() is None
    assert sorted(originals(page)) == ["我的电脑又卡了", "电脑游戏很好玩"]
    for row in rows(page):
        assert row.play.isVisible() and row.play.accessibleName() == "Listen"
    with_line = row_of(page, "我的电脑又卡了")
    assert with_line.show_in_transcript.isEnabled()
    assert not row_of(page, "电脑游戏很好玩").show_in_transcript.isEnabled()

    QTest.mouseClick(with_line.show_in_transcript, Qt.MouseButton.LeftButton)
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
            "saved",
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
            table = page.first.saved
            index = [item.entry_id for item in table.words.items].index(
                entry(learning, word)
            )
            pos = table.visualRect(
                table.words.index(index, table.words.columns.index(Column.WORD))
            ).center()
            QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
            settle()

        open_saved("电脑")
        card = page.first.sentences
        assert card.title is not None and card.title.text() == "Heard in: 电脑"
        assert not rows(page)
        section = card.findChild(QWidget, "words.examples")
        assert section is not None
        if examples == "complete":
            assert section.isVisible()
            labels = section.findChildren(QLabel)
            assert [each.text() for each in labels] == [
                "Examples",
                "我每天用电脑学习。",
                "Example author · Tatoeba #70 · CC BY 2.0 FR",
                "I use a computer to study every day.",
                "Example translator · Tatoeba #71 · CC0 1.0",
            ]
            assert all(each.width() > 100 and each.height() > 10 for each in labels)
            assert card.subtitle is not None and not card.subtitle.isVisible()
            assert window.grab().save(str(tmp_path / f"words-examples-{theme}.png"))
        else:
            assert not section.isVisible()
            assert not section.findChildren(QLabel)
        open_saved("足球")
        assert card.title.text() == "Heard in: 足球"
        assert not section.isVisible()
    finally:
        built.close()
        desktop.close()
        file.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
