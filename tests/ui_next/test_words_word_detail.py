"""Words' word detail (2874, 1017 §3): opened from Saved words, Repeated or
Your words, with Back, and "Heard in" from saved sentences and kept
session lines. The sentences and the session are invented."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton, QWidget
from tests.ui_next.test_words import entry, page, settle, tools, windows_deleted
from tests.ui_next.test_words_sentences import originals, save

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = ["page", "tools", "windows_deleted"]  # the fixtures, shared

NOW = datetime(2026, 12, 10, 4, tzinfo=UTC)


def saved_computer(tools: LearningTools) -> EntryId:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    return computer


def kept_session(path: Path, word: str) -> SqliteHistory:
    """A kept session whose lines 3 and 5 History linked to `word` as it
    wrote them (the recorder's path: `add_lines` with its links)."""
    archive = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    header = SessionHeader(
        "kept", NOW.isoformat(), None, "video", "Video Player", "zh", "", "", True
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("kept", n, f"2026-12-10T04:00:0{n}+00:00", text, "")
            for n, text in ((3, "电脑坏了"), (4, "我们走吧"), (5, "新电脑很快"))
        ],
        [(word, 3), (word, 5)],
    )
    return archive


def test_repeated_opens_the_word_and_back_returns_to_it(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    computer = saved_computer(tools)
    settle()

    page.select_tab(1)  # Words
    page.open_word(computer)
    settle()

    assert page.word_detail.isVisibleTo(page)
    assert page.word_detail.headword.text() == "电脑"
    assert page.word_detail.back.isVisibleTo(page)

    page.word_detail.back.click()
    settle()

    assert page.tabs.currentIndex() == 1
    assert not page.word_detail.isVisibleTo(page)


def test_choosing_all_saved_words_leaves_the_word_view(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    save(tools, "我们去吃饭吧", "Let's go and eat")
    computer = saved_computer(tools)
    settle()
    card = page.sentences
    card.open_word(computer)
    assert card.title is not None and card.title.text() == "Heard in: 电脑"

    card.word.setCurrentIndex(0)  # "All saved words"
    settle()

    assert card.title.text() == "Saved sentences"
    assert not card.back.isVisibleTo(page)
    assert len(originals(page)) == 2


def test_heard_in_lists_saved_sentences_and_kept_session_lines(
    qapp: QApplication, page: WordsPage, tools: LearningTools, tmp_path: Path
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    computer = saved_computer(tools)
    archive = kept_session(tmp_path / "history.db", computer)
    opened: list[tuple[str, int]] = []
    page.use_history_lines(archive)

    def opener(session: str, line: int) -> bool:
        opened.append((session, line))
        return True

    page.use_transcript_opener(opener)
    settle()

    page.select_tab(1)  # Words
    page.open_word(computer)
    settle()

    heard = page.word_detail.heard
    assert heard.isVisibleTo(page)
    assert [h.line.original for h in heard.shown] == [
        "我的电脑又卡了",
        "新电脑很快",
        "电脑坏了",
    ]
    listen = heard.findChildren(QWidget, "words.heard_line.listen")
    arrow = heard.findChildren(QToolButton, "words.heard_line.show_in_transcript")
    sources = heard.findChildren(QWidget, "words.heard_line.source")
    assert arrow == []
    assert len(listen) == len(sources) == 3
    QTest.mouseClick(sources[1], Qt.MouseButton.LeftButton)
    assert opened == [("kept", 5)]

    page.word_detail.back.click()
    settle()
    assert not page.word_detail.isVisibleTo(page)
    archive.close()


def test_sentence_source_line_opens_transcript_without_arrow_icon(
    qapp: QApplication, page: WordsPage, tools: LearningTools, tmp_path: Path
) -> None:
    computer = saved_computer(tools)
    archive = kept_session(tmp_path / "history.db", computer)
    opened: list[tuple[str, int]] = []
    page.use_history_lines(archive)

    def opener(s: str, n: int) -> bool:
        opened.append((s, n))
        return True

    page.use_transcript_opener(opener)
    from polyglotic_desktop.core.learning.sentences import SentencePart

    tools.vocabulary.save_sentence(
        (SentencePart("电脑坏了", "The computer broke", (), "Video Player"),),
        "电脑坏了",
        "The computer broke",
        "en",
        session_id="kept",
        line_number=3,
        spoken_language="zh",
    )
    settle()
    from tests.ui_next.test_words_sentences import rows

    row = rows(page)[0]
    QTest.mouseClick(row.about, Qt.MouseButton.LeftButton)
    assert opened == [("kept", 3)]
    archive.close()


def test_one_heard_in_lists_saved_from_line_first_then_others_each_once(
    qapp: QApplication, page: WordsPage, tools: LearningTools, tmp_path: Path
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer,
        "电脑",
        "電腦",
        "diàn nǎo",
        "computer",
        LookupContext("电脑坏了", "The computer broke"),
    )
    archive = kept_session(tmp_path / "history.db", computer)
    opened: list[tuple[str, int]] = []
    page.use_history_lines(archive)

    def opener(s: str, n: int) -> bool:
        opened.append((s, n))
        return True

    page.use_transcript_opener(opener)
    settle()
    page.open_word(computer)
    settle()

    # Saved-from line ("电脑坏了", line 3) comes first even though line 5 is newer,
    # and appears once with its transcript link.
    heard = page.word_detail.heard
    assert [h.line.original for h in heard.shown] == ["电脑坏了", "新电脑很快"]
    sources = heard.findChildren(QWidget, "words.heard_line.source")
    QTest.mouseClick(sources[0], Qt.MouseButton.LeftButton)
    assert opened == [("kept", 3)]
    archive.close()


def test_back_forgets_the_tab_once_the_word_view_is_left(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    computer = saved_computer(tools)
    settle()
    card = page.sentences
    card.open_word(computer)
    settle()
    card.word.setCurrentIndex(0)  # left through the filter, not Back
    settle()

    card.open_word(computer)  # opened again from Sentences itself
    card.back.click()
    settle()

    assert page.tabs.currentIndex() == 0
    assert card.title is not None and card.title.text() == "Saved sentences"


def test_repeated_badge_count_is_exact_past_300(qapp: QApplication) -> None:
    """A4 exact keep_hearing_count + B1 Unknown sorted by Most heard."""
    from tests.learning.fakes import Clock, MemoryLearningStore
    from tests.lexicon.sample import chinese_sample

    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
    from polyglotic_desktop.core.shared import EntryFacts, WordInLine
    from polyglotic_desktop.ui.learning import LearningTools
    from polyglotic_desktop.ui_next.views.words import WordSort

    facts_by_id = {
        EntryId(f"synth:{i}"): EntryFacts(
            EntryId(f"synth:{i}"), level=6, frequency_rank=10000 + i, is_name=False
        )
        for i in range(305)
    }
    vocab = Vocabulary(
        MemoryLearningStore(),
        lambda eid, _scheme: facts_by_id.get(eid),
        "hsk-2025",
        Clock(),
    )
    words = [WordInLine(0, 1, f) for f in facts_by_id.values()]
    vocab.caption_finished("c1", words, False)
    vocab.caption_finished("c2", words, False)
    assert vocab.keep_hearing_count == 305

    tools = LearningTools(vocab, ChineseDictionary(chinese_sample()))
    words_page = WordsPage(tools, None)
    words_page.resize(900, 700)
    words_page.show()
    words_page.select_tab(1)
    words_page.show_filter.buttons[1].click()  # Unknown
    words_page.sort_filter.setCurrentIndex(
        words_page.sort_filter.findData(WordSort.MOST_HEARD)
    )
    settle()
    try:
        assert words_page.words_count_label.text() == "305 words"
    finally:
        words_page.close()
        words_page.deleteLater()
        settle()


def test_progress_change_opens_languages_level_list(
    qapp: QApplication, tmp_path: Path
) -> None:
    from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools

    from polyglotic_desktop import main
    from polyglotic_desktop.ui.app import DesktopApp

    tools = chinese_tools()
    store = MemorySettingsStore({"learning": "zh", "history_enabled": False})
    desktop = DesktopApp(store, tools, FakeAppList())
    interface = main.new_interface(desktop, store, tools, per_app=True)
    try:
        interface.hub.show_learning()
        assert interface.hub.words is not None
        interface.hub.window.go_to("words")
        interface.hub.words.select_tab(2)
        settle()
        assert interface.hub.words.first_progress.change_level.text() == "Change"
        interface.hub.words.first_progress.change_level.click()
        settle()
        assert interface.hub.window.stack.currentWidget() is interface.hub.learning
        zh_card = next(c for c in interface.hub.learning.cards if c.code == "zh")
        assert zh_card.levels is not None
        zh_card.levels.close()
    finally:
        interface.close()
        desktop.close()
