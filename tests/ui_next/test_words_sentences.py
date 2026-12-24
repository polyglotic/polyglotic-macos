"""Words' Saved sentences: the search over both sides, the saved-word filter, Show
more and Remove. Offscreen, the sample dictionary, made-up sentences."""

import gc
import os
import sys
from dataclasses import replace
from datetime import UTC, datetime
from time import perf_counter, thread_time
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt, QTranslator
from PySide6.QtGui import QAccessible, QColor, QFont, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QPushButton,
    QStyle,
    QStyleOptionComboBox,
    QWidget,
)
from tests import budget_judge, linux_click
from tests.learning.fakes import Clock
from tests.local_zone import local_zone
from tests.ui_next.history_seed import history_archive
from tests.ui_next.test_words import (
    entry,
    page,
    settle,
    tools,
    wait_until,
)
from tools.i18n import __main__ as i18n
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.ui_lab import reference

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.perf.budgets import CLICK
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui.interface_language import ENGLISH, OFFERED
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import saved_sentence_row as saved_sentence_row_module
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.line_actions import (
    LineActionKey,
    actions,
    by_key,
    save_hint,
)
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.saved_sentences import (
    SHOWN,
    SavedSentences,
    SentenceRow,
    found_said,
)
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.word_speech import WordSpeech
from polyglotic_desktop.ui_next.word_table import Column
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = ["page", "tools"]  # the fixtures, shared


def save(
    tools: LearningTools,
    original: str,
    translation: str,
    language: str = "en",
    *,
    spoken_language: str = "",
) -> None:
    clock = tools.vocabulary._clock  # the made-up learner's: a second on each
    assert isinstance(clock, Clock)
    clock.advance(seconds=1)
    tools.vocabulary.save_sentence(
        (SentencePart(original, translation, (), "Discord"),),
        original,
        translation,
        language,
        spoken_language=spoken_language,
    )


def rows(page: WordsPage) -> list[SentenceRow]:
    card = page.sentences
    found = [card.list.itemAt(n).widget() for n in range(card.list.count())]  # type: ignore[union-attr]
    return [r for r in found if isinstance(r, SentenceRow) and not r.isHidden()]


def test_empty_saved_help_uses_the_installed_language(
    qapp: QApplication, tools: LearningTools
) -> None:
    """Both empty Saved surfaces use every shipped interface catalog."""
    i18n.ensure_built()
    english_tip = save_hint()
    for language in OFFERED:
        if language == ENGLISH:
            continue
        translator = QTranslator()
        assert translator.load(str(i18n.qm_path(language)))
        assert qapp.installTranslator(translator)
        try:
            card = SavedSentences(lambda: tools.vocabulary)
            assert card.subtitle is not None
            rendered = card.subtitle.text()
            assert rendered and rendered != "Save a caption to keep it here"
            assert card.empty.text() == rendered
            card.deleteLater()
            page = WordsPage(tools)
            page.show()
            page.select_tab(0)
            settle()
            refreshed = page.sentences
            assert refreshed.empty.isVisible() and refreshed.empty.text() == rendered
            assert refreshed.subtitle is not None and not refreshed.subtitle.isVisible()
            tip = refreshed.empty.toolTip()
            assert tip and tip == save_hint() != english_tip
            assert refreshed.empty.accessibleDescription() == tip
            page.close()
            page.deleteLater()
        finally:
            qapp.removeTranslator(translator)


def search(page: WordsPage, text: str) -> None:
    card = page.sentences
    card.search.setText(text)
    card._searching.stop()
    card.refresh()
    settle()


def test_saved_clips_still_play_while_recording_is_hidden(
    page: WordsPage,
    tools: LearningTools,
) -> None:
    from unittest.mock import ANY, Mock

    clips = Mock()
    tools.vocabulary.sentence_clips = clips
    sentence = tools.vocabulary.save_sentence(
        (SentencePart("Public words", "", (), "Public fixture"),),
        "Public words",
        "",
        "en",
        captions=(("app", "caption"),),
    )
    clips.save_sentence.assert_called_once_with(sentence.id, (("app", "caption"),))
    speaker = _Speaker()
    line_speaker = LineSpeaker(speaker, lambda _: speaker.voice)
    play_clip = Mock(return_value=True)
    line_speaker.clip_first = play_clip
    page.use_clips(lambda key: key == sentence.id, line_speaker)
    page.sentences.refresh()
    row = rows(page)[0]
    row.play.click()  # the one Listen: the sentence's own clip first
    language = page.learners[0].language
    play_clip.assert_called_once_with(sentence.id, sentence.original, language, ANY)
    assert line_speaker.playing(sentence.original, language, sentence.id)
    assert not speaker.words
    row.remove.click()
    assert not line_speaker.playing(sentence.original, language, sentence.id)
    clips.mark_sentence_removed.assert_called_once_with(sentence.id)
    clips.delete_sentence.assert_not_called()  # marked & hidden while Undo can restore it
    assert page.undo_stack.undo()
    clips.restore_sentence_clip.assert_called_once_with(sentence.id)
    assert tools.vocabulary.sentence(sentence.id) is not None
    rows(page)[0].remove.click()
    page.flush_undo()
    clips.delete_sentence.assert_called_once_with(sentence.id)


def test_saved_clip_button_stops_and_resets_when_the_clip_ends(
    page: WordsPage, tools: LearningTools
) -> None:
    sentence = tools.vocabulary.save_sentence(
        (SentencePart("Public words", "", (), "Public fixture"),),
        "Public words",
        "",
        "en",
    )
    speaker = _Speaker()
    line_speaker = LineSpeaker(speaker, lambda language: speaker.voice)
    ended = []

    def clip_first(key, text, language, callback) -> bool:
        ended.append(callback)
        return True

    line_speaker.clip_first = clip_first
    page.use_clips(lambda key: key == sentence.id, line_speaker)
    page.sentences.refresh()
    row = rows(page)[0]
    row.play.click()
    assert (row.play.text(), row.play.accessibleName()) == ("", "Stop")
    row.play.click()
    assert row.play.accessibleName() == "Play the recording"
    row.play.click()
    ended[-1](True)
    assert row.play.accessibleName() == "Play the recording"


def originals(page: WordsPage) -> list[str]:
    return [r.original.text() for r in rows(page)]


class _Speaker:
    """The shared Reader/Speaker port: remembers requests; plays no sound."""

    def __init__(self) -> None:
        self.voice = Voice("zh", "Made-up Mandarin", "zh-CN")
        self.reads: list[tuple[tuple[str, ...], str]] = []
        self.words: list[tuple[str, str]] = []
        self.ended = None
        self.stops = 0

    def voices(self) -> tuple[Voice, ...]:
        return (self.voice,)

    def read(self, chunks, voice, rate, sounding, ended, spoken) -> None:
        if self.ended is not None:
            self.ended(False)
        self.reads.append((tuple(chunks), voice.language))
        self.ended = ended

    def say(self, text, voice, rate, sounding, ended) -> None:
        if self.ended is not None:
            self.ended(False)
        self.words.append((text, voice.language))
        self.ended = ended

    def stop(self) -> None:
        self.stops += 1
        self.ended = None


def _speech(page: WordsPage) -> tuple[_Speaker, SelectionReading, WordSpeech]:
    speaker = _Speaker()
    reading = SelectionReading(speaker)
    words = WordSpeech(speaker)
    page.use_say_it(reading)
    page.use_speech(words)
    return speaker, reading, words


def test_play_uses_say_its_spoken_form_section_language_and_state(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "嗯，1767年。", "Um, 1767.", language="zh")
    settle()
    speaker, reading, _ = _speech(page)
    row = rows(page)[0]
    row.play.click()
    assert speaker.reads == [(("一七六七年。",), "zh-CN")]
    assert reading.reads(row, row.side)
    assert (row.play.text(), row.play.accessibleName()) == ("", "Stop")
    row.play.click()
    assert reading.reading is None and speaker.stops == 1
    assert (row.play.text(), row.play.accessibleName()) == ("", "Read aloud")


def test_sentence_play_is_exclusive_and_escape_anywhere_stops(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    settle()
    speaker, reading, _ = _speech(page)
    second, first = rows(page)
    first.play.click()
    second.play.click()
    assert reading.reads(second, second.side)
    assert first.play.accessibleName() == "Read aloud"
    page.tabs.setFocus()
    page.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier
        )
    )
    assert reading.reading is None and speaker.stops >= 1


def test_a_saved_word_stops_the_sentence_and_tracks_play_state(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑", "My computer")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    settle()
    speaker, reading, speech = _speech(page)
    rows(page)[0].play.click()
    page.select_tab(1)
    page.open_word(computer)
    settle()
    page.word_detail.listen_button.click()
    assert reading.reading is None
    assert speaker.words == [("电脑", "zh-CN")]
    page.word_detail.listen_button.click()
    assert speech.speaking is None


def test_leaving_the_page_stops_its_own_play_only(
    page: WordsPage, tools: LearningTools
) -> None:
    """The page going stops a saved sentence it was reading, but not a Say it that a
    caption window or transcript started on the same reader."""
    save(tools, "第一句", "First")
    settle()
    _, reading, _ = _speech(page)
    row = rows(page)[0]
    elsewhere = object()  # a caption window's selection, say
    reading.toggle(elsewhere, row.side)
    page.hide()
    assert reading.reads(elsewhere, row.side)
    reading.stop()
    page.show()
    settle()
    row = rows(page)[0]
    row.play.click()
    page.hide()
    assert reading.reading is None


@pytest.mark.row(39)
def test_none_yet_says_how_to_save_one(page: WordsPage) -> None:
    card = page.sentences
    assert card.isVisible() and card.empty.isVisible()
    assert not card.search.isVisible()


def test_one_save_cue_gives_way_to_real_sentences(qapp: QApplication) -> None:
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QToolTip
    from tests.ui.fakes import Built, MemorySettingsStore
    from tools.recorded_captions import clause, finished

    from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
    from polyglotic_desktop.main import wire_caption_windows

    cue = "Save a caption to keep it here"
    help_text = "Hover a caption and click the bookmark to save it"
    left = Qt.MouseButton.LeftButton
    built = Built(
        MemorySettingsStore({"apps": ["Web Browser"], "learning": "zh"}),
        tools=True,
        caption_learning=True,
    )
    try:
        hub = built.hub
        wire_caption_windows(built.windows, built.desktop, lambda: None)
        app = SourceId("app-1")
        built.windows.set_labels({app: SourceLabel("Web Browser", "#4dd0e1")}, "You")
        built.windows.set_captioned([("Web Browser", app)])
        window = built.windows.windows["Web Browser"]
        hub.show(picker=False)
        QTest.mouseClick(hub.window.nav_buttons["words"], left)
        settle()
        page = hub.words
        assert page is not None
        page.select_tab(0)
        settle()
        assert page.tabs.isVisible()
        for index in (1, 0):
            QTest.mouseClick(page.tabs, left, pos=page.tabs.tabRect(index).center())
            settle()
        assert page.tabs.tabText(0) == "Sentences (0)"
        card = page.sentences

        def cues() -> list[str]:
            return [
                label.text()
                for label in card.findChildren(QLabel)
                if label.isVisible() and label.text() in (cue, help_text)
            ]

        assert cues() == [cue]
        empty = card.empty
        assert empty.isVisible() and empty.text() == cue
        assert not card.search.isVisible()
        point = empty.rect().center()
        QTest.mouseMove(empty, point)
        assert not empty.focusPolicy() & Qt.FocusPolicy.TabFocus
        qapp.sendEvent(
            empty, QHelpEvent(QEvent.Type.ToolTip, point, empty.mapToGlobal(point))
        )
        assert QToolTip.isVisible() and QToolTip.text() == help_text
        assert empty.accessibleDescription() == help_text
        QToolTip.hideText()

        QTest.mouseClick(hub.window.nav_buttons["home"], left)
        built.desktop.feed.apply(
            finished("boat", clause("纸船靠岸了", "The paper boat landed"), source=app)
        )
        window.show()
        window.canvas.repaint()
        settle()
        QTest.mouseMove(window.canvas, window.canvas.placed[-1][2].center().toPoint())
        settle()
        assert window.line_save_button.isVisible()
        QTest.mouseClick(window.line_save_button, left)
        settle()
        assert window.save_strip is not None and window.save_strip.isVisible()
        QTest.mouseClick(window.save_strip.save_button, left)
        settle()
        hub.window.activateWindow()
        QTest.mouseClick(hub.window.nav_buttons["words"], left)
        page.select_tab(0)
        settle()
        assert not cues() and not empty.isVisible()
        assert page.tabs.tabText(0) == "Sentences (1)"
        assert card.said.text() == "1 saved sentence"
        assert card.search.isVisible() and not card.search.text()
        assert originals(page) == ["纸船靠岸了"]
        (row,) = rows(page)
        source = row.about.text()
        assert source.startswith("Web Browser · ")
        for action in (row.play, row.edit, row.remove, row.more):
            assert action.isVisible() and action.isEnabled()
            assert action.focusPolicy() & Qt.FocusPolicy.TabFocus

        QTest.mouseClick(card.search, left)
        QTest.keyClicks(card.search, "missing")
        assert wait_until(lambda: not card._searching.isActive())
        settle()
        assert card.search.text() == "missing" and not rows(page)
        assert card.said.isVisible() and card.said.text() == "0 of 1 saved sentence"
        assert not cues() and not empty.isVisible()
        QTest.keyClick(card.search, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QTest.keyClick(card.search, Qt.Key.Key_Backspace)
        assert wait_until(lambda: not card._searching.isActive())
        settle()
        QTest.mouseClick(rows(page)[0].remove, left)
        settle()
        (tile,) = card.undo_tiles
        assert tile.isVisible() and not cues() and not empty.isVisible()
        QTest.mouseClick(tile.undo_button, left)
        settle()
        assert not card.undo_tiles and not cues()
        assert originals(page) == ["纸船靠岸了"]
        assert rows(page)[0].about.text() == source
        assert card.said.text() == "1 saved sentence" and not card.search.text()
    finally:
        built.close()


@pytest.mark.row(31)
def test_sentence_row_actions_use_the_shared_declaration(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "纸船停在蓝色码头。", "The paper boat stops at the blue pier.")
    settle()
    row = rows(page)[0]
    declared = actions(saved=True, has_line=False, from_current_session=False)
    controls = {
        LineActionKey.LISTEN: row.play,
        LineActionKey.EDIT: row.edit,
    }
    for key, control in controls.items():
        action = by_key(declared, key)
        label = (
            control.text()
            if isinstance(control, QPushButton)
            else control.accessibleName()
        )
        assert label == action.name
        assert control.toolTip() == action.tooltip
        assert control.isEnabled() is action.enabled
    assert row.remove.accessibleName() == "Delete"
    assert row.remove.toolTip() == "Delete"
    assert row.remove.isEnabled()
    show = by_key(declared, LineActionKey.SHOW_IN_TRANSCRIPT)
    assert not row.show_in_transcript.isEnabled()
    assert row.more.isVisible()
    assert show.reason in row.show_in_transcript.text()
    row.more.click()
    assert row.menu.isVisible()
    assert row.show_in_transcript in row.menu.actions()
    row.menu.close()


def test_saved_sentence_action_icons_follow_the_words_theme(
    page: WordsPage, tools: LearningTools
) -> None:
    previous = style.current()
    dark = style.Theme()
    light = style.Theme(
        tokens={"TEXT_DIM": "#3d4961", "SURFACE_2": "#f1f3f8"},
        dark=False,
    )
    try:
        style.use(dark)
        page.use_sheet(style.stylesheet(dark))
        save(tools, "The paper boat", "Le bateau en papier")
        settle()
        row = rows(page)[0]
        for theme in (dark, light):
            style.use(theme)
            page.use_sheet(style.stylesheet(theme))
            settle()
            for button in (row.play, row.more, row.remove, row.edit):
                image = button.grab().toImage()
                ink = QColor(theme["TEXT_DIM"])
                assert any(
                    image.pixelColor(x, y) == ink
                    for y in range(image.height())
                    for x in range(image.width())
                ), button.accessibleName()
    finally:
        style.use(previous)


def test_a_sentence_from_a_session_that_was_not_kept_says_why() -> None:
    show = by_key(
        actions(saved=True, has_line=False, session_was_kept=False),
        LineActionKey.SHOW_IN_TRANSCRIPT,
    )

    assert not show.enabled
    assert show.reason == "This session wasn't kept"
    assert show.reason in show.tooltip


def test_edit_and_edited_mark_use_the_shared_declaration(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    declared = actions(saved=True, has_line=False)
    shared_edit = "Shared edit sentinel"
    monkeypatch.setattr(
        saved_sentence_row_module,
        "declared_line_actions",
        lambda **_state: tuple(
            replace(action, name=shared_edit)
            if action.key is LineActionKey.EDIT
            else action
            for action in declared
        ),
    )
    shared_mark = "Shared edited sentinel"
    monkeypatch.setattr(saved_sentence_row_module, "edited_mark", lambda: shared_mark)
    save(tools, "原来的一句", "The original sentence")
    kept = tools.vocabulary.sentences[0]
    tools.vocabulary.edit_sentence(kept.id, "改好的一句", "The corrected sentence")
    settle()
    row = rows(page)[0]
    assert row.edit.accessibleName() == shared_edit
    assert row.edited.text() == shared_mark
    assert row.edited.isVisible()


def test_a_saved_word_lists_its_edited_sentence_and_listen_uses_its_language(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "旧句没有目标词", "The old line", language="zh")
    kept = tools.vocabulary.sentences[0]
    tools.vocabulary.edit_sentence(kept.id, "电脑在新句里", "The computer is here")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    settle()
    card = page.sentences
    card.word.setCurrentIndex(card.word.findData(computer))
    assert originals(page) == ["电脑在新句里"]
    speaker, _, _ = _speech(page)
    rows(page)[0].play.click()
    assert speaker.reads == [(("电脑在新句里",), "zh-CN")]


@pytest.mark.row(35)
def test_opened_word_shows_heard_in_newest_first(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    save(tools, "电脑游戏很好玩", "Computer games are fun")
    save(tools, "我们去吃饭吧", "Let's go and eat")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    settle()

    page.sentences.open_word(computer)

    assert page.sentences.title is not None
    assert page.sentences.word.currentText() == "电脑"
    assert page.sentences.title.text() == "Heard in: 电脑"
    assert originals(page) == ["电脑游戏很好玩", "我的电脑又卡了"]


@pytest.mark.row(35)
def test_opened_word_with_no_saved_sentence_shows_empty_heard_in(
    page: WordsPage, tools: LearningTools
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    save(tools, "我们去吃饭吧", "Let's go and eat")
    settle()

    page.sentences.open_word(computer)

    assert originals(page) == []
    assert page.sentences.empty.text() == "No saved sentences with this word yet"
    assert page.sentences.empty.isVisibleTo(page)
    assert not page.sentences.empty.toolTip()
    assert not page.sentences.empty.accessibleDescription()


@pytest.mark.timing
@pytest.mark.row(35)
def test_heard_in_200_sentences_is_answered_within_30_ms(
    page: WordsPage, tools: LearningTools
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    for n in range(200):
        save(tools, f"电脑句子{n}", f"Computer sentence {n}")
    settle()

    started = perf_counter()
    found = tools.vocabulary.find_sentences(word=computer)
    elapsed_ms = (perf_counter() - started) * 1_000

    assert len(found) == 200
    if not budgets_not_judged():
        assert elapsed_ms < 30, f'"Heard in" took {elapsed_ms:.1f} ms'


def test_words_save_repaints_the_open_sessions_marks(
    qapp: QApplication, tools: LearningTools
) -> None:
    now = datetime(2026, 11, 29, tzinfo=UTC)
    archive = history_archive()
    header = SessionHeader(
        "kept",
        now.isoformat(),
        now.isoformat(),
        "video",
        "Video Player",
        "zh",
        "Lesson",
        "",
        True,
        "",
    )
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("kept", 7, now.isoformat(), "电脑", "computer")]
    )
    history = HistoryPage(archive, learner=tools)
    assert history.open_session("kept") and history.session is not None

    tools.vocabulary.save_sentence(
        (SentencePart("电脑", "computer", (), "Video"),),
        "电脑",
        "computer",
        "en",
        "kept",
        7,
    )

    assert history.session._nav.marked_lines == (7,)
    history.close()
    archive.close()


def test_saved_sentences_list_newest_first_and_a_search_finds_either_side(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    save(tools, "我们去吃饭吧", "Let's go and eat")
    save(tools, "电脑游戏很好玩", "Computer games are fun")
    settle()
    assert originals(page) == ["电脑游戏很好玩", "我们去吃饭吧", "我的电脑又卡了"]
    card = page.sentences
    assert card.said.text() == "3 saved sentences"
    search(page, "电脑")  # what was said, character by character
    assert originals(page) == ["电脑游戏很好玩", "我的电脑又卡了"]
    assert card.said.text() == "2 of 3 saved sentences"
    search(page, "eat")  # the translation
    assert originals(page) == ["我们去吃饭吧"]
    search(page, "computer froze")  # most of the words
    assert originals(page)[0] == "我的电脑又卡了"


def test_a_category_and_a_saved_word_filter_it(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    save(tools, "我们去吃饭吧", "Let's go and eat")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    settle()
    card = page.sentences

    assert originals(page) == ["我们去吃饭吧", "我的电脑又卡了"]

    card.word.showPopup()
    card.word.hidePopup()
    card.word.setCurrentIndex(card.word.findData(computer))
    assert originals(page) == ["我的电脑又卡了"]


def test_the_saved_word_filter_is_built_when_opened_and_keeps_up(
    page: WordsPage, tools: LearningTools
) -> None:
    """Words' first show doesn't list the saved words; the closed box still says "All
    saved words", and opening it lists them as before, sorted, including a word saved
    after it was first opened."""
    save(tools, "我的电脑又卡了", "My computer froze again")
    words = ["电脑", "游戏", "个人"]
    for word in words:
        tools.vocabulary.save(entry(tools, word), word, "", "", "", LookupContext(""))
    settle()
    card = page.sentences

    def choices() -> list[str]:
        return [card.word.itemText(n) for n in range(card.word.count())]

    assert card.word.isVisible()
    assert choices() == ["All saved words"]
    assert card.word.currentText() == "All saved words"
    card.word.showPopup()
    card.word.hidePopup()
    assert choices() == ["All saved words", *sorted(words)]

    later = entry(tools, "北京")
    tools.vocabulary.save(later, "北京", "", "", "", LookupContext(""))
    settle()
    card.word.showPopup()
    card.word.hidePopup()
    assert choices() == ["All saved words", *sorted([*words, "北京"])]

    card.word.setCurrentIndex(card.word.findData(later))
    tools.vocabulary.unsave(later)
    settle()
    assert card.word.currentText() == "All saved words"


@pytest.mark.row(30)
def test_newest_first_is_the_default(page: WordsPage, tools: LearningTools) -> None:
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    settle()
    assert page.sentences.sort.currentData() == "newest"
    assert originals(page) == ["第二句", "第一句"]


@pytest.mark.parametrize("selected", [False, True])
def test_sentence_row_highlight_reaches_margin_without_moving_contents(
    page: WordsPage, tools: LearningTools, selected: bool
) -> None:
    """Row ink reaches into the card margin, while the text and the trailing action
    stay on the heading/search edges in either visual state."""
    save(tools, "第一句", "First")
    page.resize(900, 700)
    page.show()
    settle()
    card = page.sentences
    row = rows(page)[0]
    if selected:
        row.set_selected(True)
    settle()

    assert row.mapTo(card, row.rect().topLeft()).x() == card.search.x()
    assert (
        row.original.mapTo(card, row.original.rect().topLeft()).x() == card.search.x()
    )
    assert (
        row.remove.mapTo(card, row.remove.rect().topLeft()).x()
        > row.original.mapTo(card, row.original.rect().topLeft()).x()
    )
    # The trailing actions menu should stay in place when the row is selected.
    assert (
        row.more.mapTo(card, row.more.rect().topRight()).x()
        == card.links_button.geometry().right()
    )


def test_saved_selection_wash_extends_into_the_margin(
    page: WordsPage, tools: LearningTools
) -> None:
    """The selected paint, not merely selected state, covers old padding."""
    save(tools, "第一句", "First")
    page.setStyleSheet(style.stylesheet(style.current()))  # the app's real paint
    page.resize(900, 700)
    page.show()
    settle()
    card = page.sentences
    row = rows(page)[0]

    row.set_selected(False)
    settle()
    plain = row.grab().toImage()
    row.set_selected(True)
    settle()
    selected = row.grab().toImage()

    # Four pixels in is the former horizontal padding: deliberately outside
    # the text and buttons, but inside the row's rounded selection wash.
    sample_x, sample_y = 4, row.height() - 4
    assert plain.pixelColor(sample_x, sample_y) != selected.pixelColor(
        sample_x, sample_y
    )
    assert row.mapTo(card, row.rect().topLeft()).x() == card.search.x()
    assert (
        row.original.mapTo(card, row.original.rect().topLeft()).x() == card.search.x()
    )
    assert (
        row.remove.mapTo(card, row.remove.rect().topLeft()).x()
        > row.original.mapTo(card, row.original.rect().topLeft()).x()
    )
    # The trailing actions menu should stay in place when the row is selected.
    assert (
        row.more.mapTo(card, row.more.rect().topRight()).x()
        == card.links_button.geometry().right()
    )


@pytest.mark.parametrize("sort", ["newest", "oldest"])
def test_open_saved_selects_and_reveals_the_most_recent_save(
    page: WordsPage, tools: LearningTools, sort: str
) -> None:
    """The shared destination used by every caption-window entry point."""
    for n in range(SHOWN + 8):
        save(tools, f"第{n}句", f"Sentence {n}")
    card = page.sentences
    card.sort.setCurrentIndex(card.sort.findData(sort))
    card.search.setText("not present")  # an old filter must not hide the save
    page.resize(760, 480)
    page.show()
    settle()

    newest = tools.vocabulary.sentences[0]
    row = card.select_newest()
    assert row is not None
    settle()
    page.ensureWidgetVisible(row)
    settle()

    assert [sentence.id for sentence in card.selected_sentences()] == [newest.id]
    top = row.mapTo(page.viewport(), row.rect().topLeft()).y()
    assert top < page.viewport().height()
    assert top + row.height() > 0


def test_open_saved_with_no_sentences_has_no_selection(
    page: WordsPage,
) -> None:
    assert page.sentences.select_newest() is None
    assert page.sentences.selected_sentences() == []


def test_open_saved_uses_save_order_when_times_are_equal(
    page: WordsPage, tools: LearningTools
) -> None:
    for original in ("第一句", "第二句", "第三句"):
        tools.vocabulary.save_sentence(
            (SentencePart(original, "", (), "Discord"),),
            original,
            "",
            "en",
        )
    newest = tools.vocabulary.sentences[0]
    page.sentences.select_newest()
    assert newest.original == "第三句"
    assert page.sentences.selected_sentences() == [newest]


def test_oldest_first_sort(page: WordsPage, tools: LearningTools) -> None:
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    settle()
    card = page.sentences
    card.sort.setCurrentIndex(card.sort.findData("oldest"))
    assert originals(page) == ["第一句", "第二句"]


def test_a_few_then_show_more(page: WordsPage, tools: LearningTools) -> None:
    for n in range(SHOWN + 5):
        save(tools, f"第{n}句", f"Sentence {n}")
    settle()
    card = page.sentences
    assert len(rows(page)) == SHOWN and card.more.isVisible()
    card.more.click()
    settle()
    assert len(rows(page)) == SHOWN + 5 and not card.more.isVisible()


def test_remove_and_move_to(page: WordsPage, tools: LearningTools) -> None:
    save(tools, "我们去吃饭吧", "Let's go and eat")
    save(tools, "我的电脑又卡了", "My computer froze again")
    settle()
    first = rows(page)[0]
    first.remove.click()
    settle()
    assert originals(page) == ["我们去吃饭吧"]
    assert len(tools.vocabulary.sentences) == 1
    row = rows(page)[0]
    row.more.click()
    assert row.menu.isVisible()
    assert [action.text() for action in row.menu.actions()] == [
        "Copy",
        "Show in transcript — No saved transcript for this sentence",
    ]
    assert row.copy.isEnabled() and not row.show_in_transcript.isEnabled()
    row.menu.close()


@pytest.mark.row(30)
def test_remove_keeps_scroll_and_moves_the_next_sentence_into_its_place(
    page: WordsPage, tools: LearningTools
) -> None:
    for n in range(80):
        save(tools, f"第{n}句", f"Sentence {n}")
    page.sentences.shown = 80
    page.sentences.refresh()
    page.resize(760, 480)
    page.show()
    settle()
    bar = page.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    settle()
    before_scroll = bar.value()
    before = rows(page)
    viewport_height = page.viewport().height()
    under_pointer = next(
        row
        for row in before
        if viewport_height // 4
        <= row.mapTo(page.viewport(), row.rect().topLeft()).y()
        < viewport_height * 3 // 4
    )
    at = before.index(under_pointer)
    removed_y = under_pointer.mapTo(page.viewport(), under_pointer.rect().topLeft()).y()
    removed_h = under_pointer.height()
    next_row = before[at + 1]
    next_y_before = next_row.mapTo(page.viewport(), next_row.rect().topLeft()).y()
    next_text = next_row.original.text()
    under_pointer.remove.click()
    assert under_pointer.isHidden()
    assert len(page.sentences.undo_tiles) == 1
    tile = page.sentences.undo_tiles[0]
    assert page.sentences.list.indexOf(tile) == at
    assert tile.height() == removed_h
    settle()
    assert bar.value() == before_scroll
    assert tile.mapTo(page.viewport(), tile.rect().topLeft()).y() == removed_y
    assert (
        next_row.mapTo(page.viewport(), next_row.rect().topLeft()).y() == next_y_before
    )
    # Once the undo tile clears, the next sentence moves into its place without jumping scroll.
    page.sentences.dismiss_undo_tiles()
    replacement = next(row for row in rows(page) if row.original.text() == next_text)
    # Refresh updates the list synchronously, but Qt can lay it out later.
    assert wait_until(
        lambda: (
            not page.sentences.undo_tiles
            and replacement.mapTo(page.viewport(), replacement.rect().topLeft()).y()
            == removed_y
        )
    )
    QApplication.processEvents()
    replacement_y = replacement.mapTo(page.viewport(), replacement.rect().topLeft()).y()
    assert bar.value() == before_scroll
    assert replacement_y == removed_y


def test_removing_the_last_sentence_after_its_list_closes_does_not_restore_scroll(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "最后一句", "Last sentence")
    settle()
    row = rows(page)[0]
    row.remove.click()
    page.deleteLater()
    settle()  # the deferred scroll restore runs after its bar has gone
    assert tools.vocabulary.sentences == []


@pytest.mark.timing
@pytest.mark.row(30)
def test_removing_one_of_a_thousand_sentences_is_answered_within_30_ms(
    page: WordsPage, tools: LearningTools, qapp: QApplication
) -> None:
    runner = os.environ.get("RUNNER_NAME", "")
    samples: list[float] = []

    def step() -> float:
        samples.append(reference.time_step(qapp))
        return samples[-1]

    factor = linux_click.click_factor(sys.platform, runner, step)
    for n in range(1_000):
        save(tools, f"第{n}句", f"Sentence {n}")
    settle()
    # As in budget_judge.sampled, keep cyclic collection of earlier Qt
    # fixtures out of this single click. Removing a row has no warm-up.
    collecting = gc.isenabled()
    gc.disable()
    try:
        cpu_start = thread_time()
        started = perf_counter()
        rows(page)[10].remove.click()
        elapsed_ms = (perf_counter() - started) * 1_000
        cpu_ms = (thread_time() - cpu_start) * 1_000
    finally:
        if collecting:
            gc.enable()
    assert tools.vocabulary.saved_sentence_count == 999
    assert len(page.sentences.undo_tiles) == 1
    if samples:
        budget_judge.NOTES.append(
            f"{datetime.now(UTC).date()} UTC {runner} removal {elapsed_ms:.2f} ms "
            f"(UI CPU {cpu_ms:.2f} ms), steps {[round(ms, 3) for ms in samples]} ms "
            f"vs GPUbox {linux_click.REFERENCE_MS} ms, {factor:.4f}x, "
            f"limit {CLICK.ms * factor:.2f} ms"
        )
    if not budgets_not_judged():
        assert elapsed_ms < CLICK.ms * factor, (
            f"removal took {elapsed_ms:.1f} ms ({cpu_ms:.1f} ms on the UI thread)"
        )


def test_what_the_count_says(qapp: QApplication) -> None:
    assert found_said(0, 1, False) == "1 saved sentence"
    assert found_said(1, 12, True) == "1 of 12 saved sentences"


@pytest.mark.parametrize(
    ("zone", "shown"),
    [("UTC0", "2026-11-04 09:00"), ("AET-11", "2026-11-04 20:00"), ("EST+5", "2026-11-04 04:00")],
    ids=["utc", "ahead", "behind"],
)  # fmt: skip
@pytest.mark.row(31)
def test_a_sentence_shows_its_category_speaker_and_local_time(
    page: WordsPage, tools: LearningTools, zone: str, shown: str
) -> None:
    """Saved at 09:00 UTC (the made-up learner's clock), it says when in this PC's
    local time: 20:00 in Melbourne, 04:00 in New York. In zones the test sets
    explicitly because Linux CI uses UTC and GPUbox uses Melbourne time."""
    with local_zone(zone):
        save(tools, "好吃吗", "Is it good?")
        settle()
        about = rows(page)[0].about.text()
    assert about == f"Discord · {shown}"


@pytest.mark.row(29)
def test_tabs_show_counts_and_switch_surfaces(
    page: WordsPage, tools: LearningTools
) -> None:
    """The four surfaces replace the long page; Progress has no count."""
    save(tools, "一句", "A sentence")
    settle()
    vocabulary = tools.vocabulary
    assert [page.tabs.tabText(i) for i in range(page.tabs.count())] == [
        f"Sentences ({len(vocabulary.sentences)})",
        f"Words ({len(vocabulary.saved_words)})",
        "Transcripts (0)",
    ]
    assert page.tabs.currentIndex() == 0
    for tab in range(2):
        page.select_tab(tab)
        settle()
        if tab == 0:
            assert page.sentences.isVisible()
        else:
            assert page.words_card.isVisible()


def test_tabs_build_only_when_first_opened(page: WordsPage) -> None:
    """The default surface alone pays its widget construction cost."""
    names = ("words.sentences", "words.search")
    for tab in range(len(names)):
        page.tabs.setCurrentIndex(tab)
        settle()
        widgets = [page.findChild(QWidget, name) for name in names]
        assert {i for i, widget in enumerate(widgets) if widget is not None} == set(
            range(tab + 1)
        )


def test_a_warm_return_to_a_kept_tab_does_not_refresh(
    page: WordsPage, tools: LearningTools, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switching visibility alone does not reread an already-current model."""
    page.tabs.setCurrentIndex(1)
    settle()
    page.tabs.setCurrentIndex(0)
    settle()
    refreshes = 0
    real = page._lifecycle.run_refresh

    def refresh() -> None:
        nonlocal refreshes
        refreshes += 1
        real()

    monkeypatch.setattr(page._lifecycle, "run_refresh", refresh)
    page.tabs.setCurrentIndex(1)
    settle()
    assert refreshes == 0

    from polyglotic_desktop.ui_next.progress import ProgressPage

    progress_page = ProgressPage(tools)
    tools.changed.connect(progress_page.learning_changed)
    progress_page.resize(900, 700)
    progress_page.show()
    settle()
    progress_page.hide()
    settle()
    computer = tools.lookup("电脑")[0]
    with patch(
        "polyglotic_desktop.ui_next.progress.page.build_learner_exposure_view",
        wraps=__import__(
            "polyglotic_desktop.ui_next.exposure.source",
            fromlist=["build_learner_exposure_view"],
        ).build_learner_exposure_view,
    ) as progress:
        tools.vocabulary.save(
            computer.entry_id,
            computer.headword,
            computer.traditional,
            computer.reading,
            "computer",
            LookupContext("我的电脑"),
        )
        settle()
        assert page.tabs.tabText(1) == "Words (1)"
        progress.assert_not_called()

        page.tabs.setCurrentIndex(1)
        settle()
        assert page.words.item(computer.entry_id) is not None
        progress.assert_not_called()

        progress_page.show()
        settle()
        progress.assert_called_once()
        progress_page.hide()
        settle()
        progress_page.show()
        settle()
        progress.assert_called_once()
    progress_page.close()


@pytest.mark.row(29)
def test_tab_counts_follow_saved_words_and_sentences(
    page: WordsPage, tools: LearningTools
) -> None:
    """The tab labels follow the read model's change signals in place."""
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        computer.entry_id,
        computer.headword,
        computer.traditional,
        computer.reading,
        "computer",
        LookupContext("我的电脑"),
    )
    settle()
    assert page.tabs.tabText(1) == "Words (1)"
    tools.vocabulary.unsave(computer.entry_id)
    settle()
    assert page.tabs.tabText(1) == "Words (0)"

    save(tools, "一句", "A sentence")
    settle()
    assert page.tabs.tabText(0) == "Sentences (1)"
    tools.vocabulary.unsave_sentence(tools.vocabulary.sentences[0].id)
    settle()
    assert page.tabs.tabText(0) == "Sentences (0)"


def test_ctrl_tab_steps_both_ways(page: WordsPage) -> None:
    page.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_Tab,
            Qt.KeyboardModifier.ControlModifier,
        )
    )
    assert page.tabs.currentIndex() == 1
    page.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_Tab,
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
        )
    )
    assert page.tabs.currentIndex() == 0


def test_chosen_tab_stays_while_the_page_is_reopened_but_not_in_a_new_run(
    page: WordsPage, tools: LearningTools
) -> None:
    page.tabs.setCurrentIndex(1)
    page.hide()
    page.show()
    settle()
    assert page.tabs.currentIndex() == 1
    another_run = WordsPage(tools)
    assert another_run.tabs.currentIndex() == 0
    another_run.close()


@pytest.mark.row(29)
def test_each_accessible_tab_name_carries_its_count(page: WordsPage) -> None:
    interface = QAccessible.queryAccessibleInterface(page.tabs)
    assert interface is not None
    names = [
        interface.child(i).text(QAccessible.Text.Name)
        for i in range(interface.childCount())
    ]
    assert "Sentences (0)" in names
    assert "Words (0)" in names
    assert "Progress" not in names


def test_a_filter_box_has_room_for_its_widest_choice_as_drawn(
    page: WordsPage,
) -> None:
    """Qt sizes a box to its choices' ink but draws them by their advance - in Korean
    ("모든 저장한 단어", Malgun Gothic) 2 px wider, past the box's text room. The filters
    have room for what they draw."""
    card = page.sentences
    card.setStyleSheet(style.stylesheet(style.current()))  # the app's, as in the lab
    font = QFont(card.word.font())
    font.setFamilies(["Segoe UI", "Malgun Gothic"])
    font.setPixelSize(13)
    for box in (card.word,):
        box.setFont(font)
        box.addItem("모든 저장한 단어")
        box.resize(box.sizeHint())
        option = QStyleOptionComboBox()
        box.initStyleOption(option)
        room = box.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            box,
        )
        widest = max(
            box.fontMetrics().horizontalAdvance(box.itemText(i))
            for i in range(box.count())
        )
        assert room.width() >= widest, box.objectName()


@pytest.mark.row(34)
def test_open_in_polyglotic_lands_on_the_saved_sentence_in_its_language(
    qapp: QApplication,
) -> None:
    """The caption window's hover Save, then its toast's "Open in Polyglotic", opens
    Words on the section of the language the line was spoken in - not the first - with
    that very sentence selected, wholly in view and lit as a hover lights it. Its
    language is second, and 35 older saves sorted oldest first put it at the bottom of
    its list, past the first Show more."""
    from PySide6.QtTest import QTest
    from tests.ui.fakes import Built, MemorySettingsStore
    from tests.ui.test_every_dictionary_at_once import english
    from tools.recorded_captions import EN, ZH, clause, finished

    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.main import wire_caption_windows
    from polyglotic_desktop.ui_next.kit.toast import current_toast, toast_text

    app = SourceId("app-1")
    built = Built(
        MemorySettingsStore(
            {"apps": ["Web Browser"], "learning": "zh", "also_learning": ["en"]}
        ),
        tools=True,
        caption_learning=True,
    )
    try:
        hub, tools = built.hub, built.desktop.tools
        page = hub.words
        assert tools is not None and page is not None
        en = english()
        tools.learn_beside(en)
        hub.language_opened(en)
        assert [l.language for l in page.learners] == ["zh", "en"]
        wire_caption_windows(built.windows, built.desktop, lambda: None)
        built.windows.set_captioned([("Web Browser", app)])
        window = built.windows.windows["Web Browser"]
        for number in range(35):
            en.vocabulary.save_sentence(
                (SentencePart(f"Earlier line {number}", "", (), "Video Player"),),
                f"Earlier line {number}",
                f"更早 {number}",
                "zh",
            )
            en.vocabulary._clock.advance(seconds=1)  # type: ignore[attr-defined]
        for number in range(10):
            tools.vocabulary.save_sentence(
                (SentencePart(f"中文 {number}", "", (), "Video Player"),),
                f"中文 {number}",
                f"Chinese {number}",
                "en",
            )
        hub.show(picker=False)
        hub.window.resize(900, 520)
        hub.window.go_to("words")
        card = page.sentences
        card.sort.setCurrentIndex(card.sort.findData("oldest"))
        run = en.lookup("run")[0].entry_id
        en.vocabulary.save(run, "run", "", "", "to run", LookupContext(""))
        page.select_tab(1)
        qapp.processEvents()
        table = page.words
        at = next(i for i, item in enumerate(table.words.items) if item.entry_id == run)
        cell = table.words.index(at, table.words.columns.index(Column.WORD))
        page.ensureWidgetVisible(table)
        qapp.processEvents()
        point = table.visualRect(cell).center()
        assert table.isVisible() and table.indexAt(point) == cell
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=point)
        qapp.processEvents()
        assert page.word_detail.isVisible()
        assert page.word_detail.headword.text() == "run"
        hub.window.go_to("settings")
        qapp.processEvents()

        built.desktop.feed.apply(
            finished(
                "app-1-en", clause("they keep running", "他们一直在跑", into=ZH),
                source=app, language=EN,
            )
        )  # fmt: skip
        window.show()
        window.canvas.repaint()
        qapp.processEvents()
        _, _, rect = window.canvas.placed[-1]
        QTest.mouseMove(window.canvas, rect.center().toPoint())
        qapp.processEvents()
        assert window.line_save_button.isVisible()
        QTest.mouseClick(window.line_save_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert window.save_strip is not None and window.save_strip.isVisible()
        QTest.mouseClick(window.save_strip.save_button, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        saved = en.vocabulary.sentences[0]
        assert saved.original == "they keep running"
        assert not built.desktop.settings.value.history_enabled
        assert (saved.session_id, saved.line_number) == (None, None)
        assert all(s.id != saved.id for s in tools.vocabulary.sentences)
        assert toast_text() == "Saved — Open in Polyglotic"
        toast = current_toast()
        assert toast is not None
        with patch.object(
            en.vocabulary, "find_sentences", wraps=en.vocabulary.find_sentences
        ) as searches:
            QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
            QTest.qWait(1000)  # every deferred refresh and reveal has run

        assert all(
            any(args) or any(kwargs.values())
            for args, kwargs in searches.call_args_list
        )
        assert hub.window.current == "words"
        assert page.tabs.currentIndex() == 0
        assert not page.word_detail.isVisible()
        assert card.title is not None and card.title.text() == "Saved sentences"
        assert card.word.currentData() is None
        assert [s.id for s in card.selected_sentences()] == [saved.id]
        row = next(r for r in card._row_list if r.sentence_id == saved.id)
        assert row is card._row_list[-1]  # oldest first: the bottom of its list
        viewport = page.viewport()
        top = row.mapTo(viewport, row.rect().topLeft()).y()
        bottom = row.mapTo(viewport, row.rect().bottomLeft()).y()
        assert top >= 0 and bottom < viewport.height()
        assert row.property("lit") is True
        assert row.more.isVisible()
        assert not row.show_in_transcript.isEnabled()
        assert row.play.isVisible() and row.play.isEnabled()
        assert saved.spoken_language == "en"
        pill = row.findChild(QLabel, "words.sentence_language")
        assert pill is not None and pill.text() == "English"
        row.more.click()
        assert row.menu.isVisible()
        assert not row.show_in_transcript.isEnabled()
        assert row.show_in_transcript.text() == (
            "Show in transcript — No saved transcript for this sentence"
        )
        row.menu.close()
    finally:
        built.close()


def test_sentence_unsave_offers_6s_undo_restoring_category_edit_and_spoken_language(
    page: WordsPage, tools: LearningTools
) -> None:
    """Deleting replaces the row with an in-place Undo tile that stays open for
    UNDO_TILE_SEC (8 s) and restores edits and spoken language."""
    from PySide6.QtTest import QTest

    saved = tools.vocabulary.save_sentence(
        (SentencePart("元の文", "Original", (), "Video"),),
        "元の文",
        "Original",
        "en",
        spoken_language="ja",
    )
    tools.vocabulary.edit_sentence(saved.id, "直した文", "Fixed")
    settle()

    rows(page)[0].remove.click()
    settle()
    assert tools.vocabulary.sentence(saved.id) is None
    tiles = page.sentences.undo_tiles
    assert len(tiles) == 1
    tile = tiles[0]
    assert tile.message.text() == "Sentence deleted"
    assert tile.undo_button.text() == "Undo"
    QTest.qWait(5200)
    assert tile.isVisible()
    QTest.mouseClick(tile.undo_button, Qt.MouseButton.LeftButton)
    settle()

    restored = tools.vocabulary.sentence(saved.id)
    assert restored is not None
    assert not page.sentences.undo_tiles

    assert (restored.original, restored.translation) == ("直した文", "Fixed")
    assert restored.spoken_language == "ja"
    pill = rows(page)[0].findChild(QLabel, "words.sentence_language")
    assert pill is not None and pill.text() == "Japanese"


def test_delete_then_undo_restores_sentence_in_place_without_jumping(
    page: WordsPage, tools: LearningTools
) -> None:
    """Deleting a middle row replaces it in place with a same-height Undo tile;
    neighbors do not jump or re-sort, and Undo restores the exact sentence there."""
    from PySide6.QtTest import QTest

    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    save(tools, "第三句", "Third")
    page.resize(820, 600)
    page.show()
    settle()
    before_rows = rows(page)
    assert [r.sentence.original for r in before_rows] == ["第三句", "第二句", "第一句"]
    middle = before_rows[1]
    middle_id = middle.sentence_id
    middle_height = middle.height()
    third_y = before_rows[2].mapTo(page.sentences, before_rows[2].rect().topLeft()).y()

    QTest.mouseClick(middle.remove, Qt.MouseButton.LeftButton)
    settle()

    tiles = page.sentences.undo_tiles
    assert len(tiles) == 1
    tile = tiles[0]
    assert tile.isVisible()
    assert tile.height() == middle_height
    assert tile.message.text() == "Sentence deleted"
    assert tile.undo_button.text() == "Undo"
    assert page.sentences.list.indexOf(tile) == 1
    # Row below stays put (no vertical jump).
    after_rows = rows(page)
    assert [r.sentence.original for r in after_rows] == ["第三句", "第一句"]
    assert (
        after_rows[1].mapTo(page.sentences, after_rows[1].rect().topLeft()).y()
        == third_y
    )

    QTest.mouseClick(tile.undo_button, Qt.MouseButton.LeftButton)
    settle()
    assert not page.sentences.undo_tiles
    restored_rows = rows(page)
    assert [r.sentence.original for r in restored_rows] == [
        "第三句",
        "第二句",
        "第一句",
    ]
    assert restored_rows[1].sentence_id == middle_id


def test_undo_tile_times_out_and_clears_when_leaving_page(
    page: WordsPage, tools: LearningTools
) -> None:
    """The undo tile disappears and finalizes clip deletion after UNDO_TILE_SEC or
    when the learner leaves the page."""
    from unittest.mock import Mock

    from polyglotic_desktop.ui_next.saved_sentences import UNDO_TILE_SEC

    clips = Mock()
    tools.vocabulary.sentence_clips = clips
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    page.resize(820, 600)
    page.show()
    settle()
    second_id, first_id = [s.id for s in tools.vocabulary.sentences]

    # Timeout path: use the pending timer with a short interval to test real expiry.
    rows(page)[0].remove.click()
    settle()
    assert len(page.sentences.undo_tiles) == 1
    pending = page.sentences._undo_entries[-1]
    assert pending.timer.interval() == round(UNDO_TILE_SEC.value * 1000)
    pending.timer.start(40)
    wait_until(lambda: not page.sentences.undo_tiles)
    settle()
    assert not page.sentences.undo_tiles
    clips.delete_sentence.assert_called_once_with(second_id)

    # Leaving the page (hiding WordsPage) dismisses the tile and finalizes the clip.
    rows(page)[0].remove.click()
    settle()
    assert len(page.sentences.undo_tiles) == 1
    page.hide()
    settle()
    assert not page.sentences.undo_tiles
    clips.delete_sentence.assert_any_call(first_id)
    assert tools.vocabulary.sentences == []


@pytest.mark.row(36)
def test_row36_opened_word_hides_empty_copy_when_history_matches_exist(
    page: WordsPage, tools: LearningTools
) -> None:
    now = datetime(2026, 12, 10, 4, tzinfo=UTC)
    computer = entry(tools, "电脑")
    football = entry(tools, "足球")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )
    tools.vocabulary.save(
        football, "足球", "足球", "zú qiú", "football", LookupContext("")
    )
    archive = history_archive()
    header = SessionHeader(
        "kept", now.isoformat(), None, "video", "Video Player", "zh", "", "", True
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [SessionLine("kept", 1, now.isoformat(), "我的电脑坏了", "My computer broke")],
        [(computer, 1)],
    )
    try:
        page.use_history_lines(archive)
        settle()

        page.sentences.open_word(computer)
        settle()
        assert page.sentences.heard.isVisibleTo(page)
        assert [h.line.original for h in page.sentences.heard.shown] == ["我的电脑坏了"]
        assert not page.sentences.empty.isVisibleTo(page)
        assert not page.sentences.empty.toolTip()
        assert not page.sentences.empty.accessibleDescription()

        page.sentences.open_word(football)
        settle()
        assert not page.sentences.heard.isVisibleTo(page)
        assert page.sentences.empty.isVisibleTo(page)
        assert page.sentences.empty.text() == "No saved sentences with this word yet"
        page.sentences.back.click()
        settle()
        assert page.sentences.empty.isVisibleTo(page)
        assert page.sentences.empty.text() == "Save a caption to keep it here"
        assert page.sentences.subtitle is not None
        assert not page.sentences.subtitle.isVisibleTo(page)
        assert page.sentences.empty.toolTip() == save_hint()
    finally:
        archive.close()


def test_saved_sentences_speed_combo_forwards_rate_and_scales_karaoke(
    page: WordsPage, tools: LearningTools
) -> None:
    """Saved Sentences offers 0.5x..2x speed, persists across refreshes,
    forwards rate to LineSpeaker / SelectionReading, and scales karaoke."""
    from types import SimpleNamespace

    from polyglotic_desktop.app.transcript_player import (
        PLAYBACK_SPEEDS,
        TimedLine,
        WordSpan,
    )
    from polyglotic_desktop.ports.speaker import Quality, Voice
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker

    save(tools, "你好世界", "Hello world")
    settle()
    speed = page.sentences.speed
    assert tuple(speed.itemData(i) for i in range(speed.count())) == PLAYBACK_SPEEDS
    assert page.sentences.playback_rate == 1.0

    # Selected speed persists across card refreshes.
    speed.setCurrentIndex(speed.findData(0.5))
    page.sentences.refresh()
    settle()
    assert page.sentences.playback_rate == 0.5

    # Forwarded to LineSpeaker.listen_target / speaker.say.
    said: list[float] = []
    voice = Voice("v1", "Test", "zh-CN", Quality.GOOD)

    class _FakeSpeaker:
        def voices(self) -> tuple[Voice, ...]:
            return (voice,)

        def say(self, _text, _voice, rate, _sounding, _ended) -> None:
            said.append(rate)

        def stop(self) -> None:
            pass

    line_speaker = LineSpeaker(
        _FakeSpeaker(), lambda _lang: voice, pc_voice_noticed=True
    )
    page.sentences.use_clips(lambda _sid: False, line_speaker)
    row = rows(page)[0]
    row.play.click()
    settle()
    assert said == [0.5]
    assert line_speaker.active_rate == 0.5

    # Forwarded to SelectionReading.toggle when no LineSpeaker is attached.
    toggled_rates: list[float] = []
    page.sentences.clip_speaker = None
    page.sentences.reading = SimpleNamespace(  # type: ignore[assignment]
        reads=lambda _o, _s: False,
        stop=lambda: None,
        stop_for=lambda _o: None,
        toggle=lambda _o, _s, *, rate=1.0: toggled_rates.append(rate),
    )
    speed.setCurrentIndex(speed.findData(1.5))
    row.play.click()
    assert toggled_rates == [1.5]

    # Karaoke playhead advances proportionally to playback speed.
    now = [0.0]
    page.sentences._clock = lambda: now[0]
    timed = TimedLine(
        (0, 4), 0, 2000, (WordSpan((0, 2), 0, 1000), WordSpan((2, 4), 1000, 2000))
    )
    page.sentences._clip_karaoke = (row, timed, 0.0, 0.5)
    now[0] = 0.8  # 800 ms wall time at 0.5x = 400 ms media time -> first word
    page.sentences._advance_clip_playhead()
    assert row.original.spoken_span == (0, 2)
    now[0] = 2.4  # 2400 ms wall time at 0.5x = 1200 ms media time -> second word
    page.sentences._advance_clip_playhead()
    assert row.original.spoken_span == (2, 4)

    page.sentences._clip_karaoke = (row, timed, 0.0, 2.0)
    now[0] = 0.6  # 600 ms wall time at 2.0x = 1200 ms media time -> second word
    page.sentences._advance_clip_playhead()
    assert row.original.spoken_span == (2, 4)
    page.sentences._clear_clip_karaoke()


def test_saved_sentence_translation_is_drag_selectable_and_copyable(
    qapp: QApplication, page: WordsPage, tools: LearningTools
) -> None:
    """Translation labels on Saved Sentences cards support mouse selection and copy."""
    save(tools, "你好", "Hello there")
    settle()
    row = rows(page)[0]
    assert row.translation is not None
    assert not row.is_editing
    assert (
        row.translation.textInteractionFlags()
        & Qt.TextInteractionFlag.TextSelectableByMouse
    )
    row.translation.setSelection(0, 5)
    assert row.translation.selectedText() == "Hello"
    qapp.clipboard().clear()
    QApplication.sendEvent(
        row.translation,
        QKeyEvent(
            QKeyEvent.Type.KeyPress,
            Qt.Key.Key_C,
            Qt.KeyboardModifier.ControlModifier,
        ),
    )
    assert qapp.clipboard().text() == "Hello"
    assert not row.is_editing


def test_copy_and_save_audio_clip_actions_follow_recording_and_export_wav(
    qapp: QApplication,
    page: WordsPage,
    tools: LearningTools,
    tmp_path: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Copy audio clip puts a playable .wav file URL on clipboard; Save writes to disk."""
    import io
    import wave
    from pathlib import Path
    from types import SimpleNamespace

    from PySide6.QtWidgets import QFileDialog

    from polyglotic_desktop.ui_next.kit.toast import current_toast
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker

    assert isinstance(tmp_path, Path)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x01\x02" * 160)
    wav_data = buf.getvalue()

    save(tools, "唔該借借", "Excuse me")
    settle()
    row = rows(page)[0]
    assert not row.has_clip
    assert not row.copy_audio.isVisible() and not row.copy_audio.isEnabled()
    assert not row.save_audio.isVisible() and not row.save_audio.isEnabled()

    row.copy.trigger()
    assert "唔該借借" in qapp.clipboard().text()

    speaker = LineSpeaker(SimpleNamespace(stop=lambda: None), lambda _lang: None)
    speaker.clip_bytes = lambda _target: (wav_data, "wav")
    page.sentences.use_clips(lambda _sid: True, speaker)
    settle()
    assert row.has_clip
    assert row.copy_audio.isVisible() and row.copy_audio.isEnabled()
    assert row.save_audio.isVisible() and row.save_audio.isEnabled()

    row.copy_audio.trigger()
    urls = qapp.clipboard().mimeData().urls()
    assert len(urls) == 1
    copied_path = Path(urls[0].toLocalFile())
    try:
        assert copied_path.suffix == ".wav" and copied_path.exists()
        assert copied_path.read_bytes() == wav_data
        with wave.open(str(copied_path), "rb") as wf:
            assert wf.getnframes() == 160 and wf.getframerate() == 16000
        toast = current_toast()
        assert toast is not None and toast.text() == "Audio clip copied"

        out_path = tmp_path / "exported.wav"
        monkeypatch.setattr(
            QFileDialog, "getSaveFileName", lambda *_a, **_k: (str(out_path), "WAV")
        )
        row.save_audio.trigger()
        assert out_path.read_bytes() == wav_data

        cancelled = tmp_path / "cancelled.wav"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a, **_k: ("", ""))
        row.save_audio.trigger()
        assert not cancelled.exists()

        speaker.clip_bytes = lambda _target: None
        row.copy_audio.trigger()
        assert Path(qapp.clipboard().mimeData().urls()[0].toLocalFile()) == copied_path
        toast = current_toast()
        assert toast is not None and toast.text() == "Could not save audio clip"
    finally:
        from polyglotic_desktop.ui_next.saved_parts import sentence_actions

        sentence_actions._cleanup_clipboard_and_temp()


def test_wire_sentence_playback_exports_wav_bytes_for_standalone_clip() -> None:
    """wire_sentence_playback wires LineSpeaker.clip_bytes defaulting to MP3 with WAV option."""
    import io
    import wave
    from types import SimpleNamespace
    from typing import cast

    import soundfile as sf

    from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
    from polyglotic_desktop.ui_next.line_karaoke import ClipBytesFn, LineSpeaker
    from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget

    pcm = b"\x00\x01" * 320
    speaker = LineSpeaker(SimpleNamespace(stop=lambda: None), lambda _lang: None)
    clips = SimpleNamespace(
        has=lambda key: key == "s1",
        playback=lambda key: iter([(pcm, 16000)]) if key == "s1" else iter(()),
        held_clip=lambda _s, _c: None,
    )
    wire_sentence_playback(
        line_speaker=speaker,
        local_speaker=SimpleNamespace(play_clip=lambda *_a: None),
        word_speech=SimpleNamespace(voice=lambda *_a: None),  # type: ignore[arg-type]
        hush=lambda *_a: None,
        clips=clips,  # type: ignore[arg-type]
        session_audio=None,
        archive=None,
        every_learner=lambda: (),
    )
    assert speaker.clip_bytes is not None
    clip_bytes = cast("ClipBytesFn", speaker.clip_bytes)
    default = clip_bytes(PlaybackTarget("hi", "en", sentence_id="s1"))
    assert default is not None
    default_data, default_ext = default
    if "MP3" in sf.available_formats():
        assert default_ext == "mp3"
        decoded, rate = sf.read(io.BytesIO(default_data))
        assert rate == 16000 and len(decoded) > 0
    else:
        assert default_ext == "wav"

    result = clip_bytes(PlaybackTarget("hi", "en", sentence_id="s1"), fmt="wav")
    assert result is not None
    data, ext = result
    assert ext == "wav"
    with wave.open(io.BytesIO(data), "rb") as wf:
        assert (wf.getnchannels(), wf.getsampwidth(), wf.getframerate()) == (
            1,
            2,
            16000,
        )
        assert wf.readframes(320) == pcm
    assert speaker.clip_bytes(PlaybackTarget("hi", "en", sentence_id="missing")) is None


def test_resolve_clip_bytes_returns_none_on_decode_and_io_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Corrupt audio, invalid rates, and IO/runtime/wave errors return None without leaking text."""
    import wave
    from collections.abc import Callable
    from types import SimpleNamespace
    from unittest.mock import patch

    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
    from polyglotic_desktop.ui_next.views.sentence_playback import (
        PlaybackTarget,
    )

    def make_clip_bytes(
        clips: object,
    ) -> Callable[[PlaybackTarget], tuple[bytes, str] | None]:
        speaker = LineSpeaker(SimpleNamespace(stop=lambda: None), lambda _lang: None)
        wire_sentence_playback(
            line_speaker=speaker,
            local_speaker=SimpleNamespace(play_clip=lambda *_a: None),
            word_speech=SimpleNamespace(voice=lambda *_a: None),  # type: ignore[arg-type]
            hush=lambda *_a: None,
            clips=clips,  # type: ignore[arg-type]
            session_audio=None,
            archive=None,
            every_learner=lambda: (),
        )
        assert speaker.clip_bytes is not None
        return speaker.clip_bytes

    target = PlaybackTarget("secret-caption", "en", sentence_id="s1")

    corrupt_clips = SimpleNamespace(
        has=lambda _k: False,
        playback=lambda _k: iter(()),
        held_clip=lambda _s, _c: lambda: b"not-a-wav",
    )
    with caplog.at_level("WARNING"):
        assert (
            make_clip_bytes(corrupt_clips)(
                PlaybackTarget(
                    "secret-caption", "en", source_id="src1", caption_id=CaptionId("c1")
                )
            )
            is None
        )
    assert "secret-caption" not in caplog.text

    for exc in (OSError("disk error"), RuntimeError("boom")):

        def fail(_k: str, _exc: Exception = exc) -> object:
            raise _exc

        bad_clips = SimpleNamespace(
            has=lambda key: key == "s1", playback=fail, held_clip=lambda _s, _c: None
        )
        assert make_clip_bytes(bad_clips)(target) is None

    zero_rate = SimpleNamespace(
        has=lambda key: key == "s1",
        playback=lambda _k: iter([(b"\x00\x01" * 16, 0)]),
        held_clip=lambda _s, _c: None,
    )
    assert make_clip_bytes(zero_rate)(target) is None

    ok_clips = SimpleNamespace(
        has=lambda key: key == "s1",
        playback=lambda _k: iter([(b"\x00\x01" * 16, 16000)]),
        held_clip=lambda _s, _c: None,
    )
    with patch.object(wave, "open", side_effect=wave.Error("bad header")):
        assert make_clip_bytes(ok_clips)(target, fmt="wav") is None  # type: ignore[call-arg]


def test_clip_temp_dir_and_cleanup_guards(
    qapp: QApplication,
    page: WordsPage,
    tools: LearningTools,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clips live in a private temp dir cleaned up after clearing only our clipboard."""
    import os
    import stat
    from types import SimpleNamespace

    from polyglotic_desktop.ui_next.kit.toast import current_toast
    from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
    from polyglotic_desktop.ui_next.saved_parts import sentence_actions

    save(tools, "你好", "Hello")
    settle()
    row = rows(page)[0]
    speaker = LineSpeaker(SimpleNamespace(stop=lambda: None), lambda _lang: None)
    speaker.clip_bytes = lambda _target: (b"RIFFdata", "wav")
    page.sentences.use_clips(lambda _sid: True, speaker)
    settle()

    sentence_actions._cleanup_clipboard_and_temp()
    copied = sentence_actions.copy_audio_clip(page.sentences, row)
    assert copied is not None
    temp_dir = copied.parent
    assert temp_dir.name.startswith("polyglotic-clips-")
    assert temp_dir.exists()
    if os.name != "nt":
        assert stat.S_IMODE(temp_dir.stat().st_mode) == 0o700
    assert sentence_actions._LAST_MIME is not None

    # Hooking twice on the same QApplication attaches aboutToQuit once.
    hooked = sentence_actions._HOOKED_APP
    assert hooked is not None and hooked() is qapp
    sentence_actions._ensure_cleanup_hook()
    assert sentence_actions._HOOKED_APP is hooked

    # Foreign clipboard content must survive cleanup while temp dir is still removed.
    qapp.clipboard().setText("keep-me")
    sentence_actions._cleanup_clipboard_and_temp()
    assert sentence_actions._LAST_MIME is None
    assert sentence_actions._CLIP_TEMP_DIR is None
    assert not temp_dir.exists()
    assert qapp.clipboard().text() == "keep-me"

    # Our own clipboard payload is cleared and temp dir is removed.
    copied2 = sentence_actions.copy_audio_clip(page.sentences, row)
    assert copied2 is not None and copied2.parent.exists()
    temp_dir2 = copied2.parent
    sentence_actions._cleanup_clipboard_and_temp()
    assert not temp_dir2.exists()
    mime_after = qapp.clipboard().mimeData()
    assert mime_after is None or not mime_after.hasUrls()

    # None clipboard fails gracefully with toast and no temp dir created.
    monkeypatch.setattr(QApplication, "clipboard", staticmethod(lambda: None))
    assert sentence_actions.copy_audio_clip(page.sentences, row) is None
    assert sentence_actions._CLIP_TEMP_DIR is None
    toast = current_toast()
    assert toast is not None and toast.text() == "Could not save audio clip"
