"""Words' Saved sentences (polyglotic-hq 459; the user, 2026-11-14:
"filtering for a given save word or plain text search, matching on both
original / translation texts"): the search over both sides, the
category and saved-word filters, Show more, Move to and Remove. Offscreen,
the sample dictionary, made-up sentences."""

from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pytest
from PySide6.QtCore import Qt, QTranslator
from PySide6.QtGui import QAccessible, QFont, QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QPushButton,
    QStyle,
    QStyleOptionComboBox,
    QWidget,
)
from tests.learning.fakes import Clock
from tests.local_zone import local_zone
from tests.ui_next.test_words import act, entry, page, settle, tools, windows_deleted
from tools.i18n import __main__ as i18n

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui.interface_language import ENGLISH, OFFERED
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import saved_sentence_row as saved_sentence_row_module
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.line_actions import (
    LineActionKey,
    LineSpeaker,
    actions,
    by_key,
)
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

__all__ = ["page", "tools", "windows_deleted"]  # the fixtures, shared


def save(
    tools: LearningTools,
    original: str,
    translation: str,
    category: str = "saved",
    language: str = "en",
) -> None:
    clock = tools.vocabulary._clock  # the made-up learner's: a second on each
    assert isinstance(clock, Clock)
    clock.advance(seconds=1)
    tools.vocabulary.save_sentence(
        (SentencePart(original, translation, (), "Discord"),),
        original,
        translation,
        category,
        language,
    )


def rows(page: WordsPage) -> list[SentenceRow]:
    card = page.first.sentences
    found = [card.list.itemAt(n).widget() for n in range(card.list.count())]  # type: ignore[union-attr]
    return [r for r in found if isinstance(r, SentenceRow) and not r.isHidden()]


def test_empty_saved_help_uses_the_installed_language(
    qapp: QApplication, tools: LearningTools, tmp_path: Path
) -> None:
    """Both empty Saved surfaces use every shipped interface catalog."""
    built = {
        path.stem.removeprefix("polyglotic_"): path for path in i18n.build(tmp_path)
    }
    for language in OFFERED:
        if language == ENGLISH:
            continue
        translator = QTranslator()
        assert translator.load(str(built[language]))
        assert qapp.installTranslator(translator)
        try:
            card = SavedSentences(lambda: tools.vocabulary)
            assert card.subtitle is not None
            rendered = card.subtitle.text()
            assert rendered and rendered != "Save a caption to keep it here"
            assert card.empty.text() == rendered
            card.deleteLater()
        finally:
            qapp.removeTranslator(translator)


def search(page: WordsPage, text: str) -> None:
    card = page.first.sentences
    card.search.setText(text)
    card._searching.stop()
    card.refresh()
    settle()


def test_saved_clips_still_play_while_recording_is_hidden(
    page: WordsPage,
    tools: LearningTools,
) -> None:
    from unittest.mock import Mock

    clips = Mock()
    tools.vocabulary.sentence_clips = clips
    sentence = tools.vocabulary.save_sentence(
        (SentencePart("Public words", "", (), "Public fixture"),),
        "Public words",
        "",
        "saved",
        "en",
        captions=(("app", "caption"),),
    )
    clips.save_sentence.assert_called_once_with(sentence.id, (("app", "caption"),))
    heard = []
    page.listen_wanted.connect(lambda lang, key, text: heard.append((lang, key, text)))
    page.use_clips(lambda key: key == sentence.id)
    page.first.sentences.refresh()
    row = rows(page)[0]
    row.play.click()  # the one Listen: the sentence's own clip first (1124, 1128)
    assert heard == [(page.sections[0].language, sentence.id, sentence.original)]
    row.remove.click()
    clips.mark_sentence_removed.assert_called_once_with(sentence.id)
    clips.delete_sentence.assert_not_called()  # marked & hidden while Undo can restore it (1424)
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
        "saved",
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
    page.first.sentences.refresh()
    row = rows(page)[0]
    row.play.click()
    assert (row.play.text(), row.play.accessibleName()) == ("", "Stop")
    row.play.click()
    assert row.play.accessibleName() == "Listen"
    row.play.click()
    ended[-1](True)
    assert row.play.accessibleName() == "Listen"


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
    assert (row.play.text(), row.play.accessibleName()) == ("", "Listen")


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
    assert first.play.accessibleName() == "Listen"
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
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    settle()
    speaker, reading, _ = _speech(page)
    rows(page)[0].play.click()
    act(page, "saved", Column.PLAY, computer)
    assert reading.reading is None
    assert speaker.words == [("电脑", "zh-CN")]
    model = page.first.saved.words
    index = model.index(0, model.columns.index(Column.PLAY))
    assert (model.data(index), model.tip(index)) == ("Stop", "Stop")
    act(page, "saved", Column.PLAY, computer)
    assert (model.data(index), model.tip(index)) == ("Play", "Play aloud")


def test_leaving_the_page_stops_its_own_play_only(
    page: WordsPage, tools: LearningTools
) -> None:
    """Review lead 2 (1043): the page going stops a saved sentence it was
    reading, but not a Say it that a caption window or transcript started
    on the same reader."""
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
    card = page.first.sentences
    assert card.isVisible() and card.empty.isVisible()
    assert not card.search.isVisible()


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
        LineActionKey.SAVE: row.remove,
        LineActionKey.COPY: row.copy,
        LineActionKey.SHOW_IN_TRANSCRIPT: row.show_in_transcript,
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
    show = by_key(declared, LineActionKey.SHOW_IN_TRANSCRIPT)
    assert not row.show_in_transcript.isEnabled()
    assert show.reason in row.show_in_transcript.toolTip()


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
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    settle()
    card = page.first.sentences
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
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    settle()

    page.first.sentences.open_word(computer)

    assert page.first.sentences.title is not None
    assert page.first.sentences.word.currentText() == "电脑"
    assert page.first.sentences.title.text() == "Heard in: 电脑"
    assert originals(page) == ["电脑游戏很好玩", "我的电脑又卡了"]


@pytest.mark.row(35)
def test_opened_word_with_no_saved_sentence_shows_empty_heard_in(
    page: WordsPage, tools: LearningTools
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    save(tools, "我们去吃饭吧", "Let's go and eat")
    settle()

    page.first.sentences.open_word(computer)

    assert originals(page) == []
    assert page.first.sentences.empty.text() == "No saved sentences with this word yet"
    assert page.first.sentences.empty.isVisibleTo(page)


@pytest.mark.row(35)
def test_heard_in_200_sentences_is_answered_within_30_ms(
    page: WordsPage, tools: LearningTools
) -> None:
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    for n in range(200):
        save(tools, f"电脑句子{n}", f"Computer sentence {n}")
    settle()

    started = perf_counter()
    found = tools.vocabulary.find_sentences(word=computer)
    elapsed_ms = (perf_counter() - started) * 1_000

    assert len(found) == 200
    assert elapsed_ms < 30, f'"Heard in" took {elapsed_ms:.1f} ms'


def test_words_save_repaints_the_open_sessions_marks(
    qapp: QApplication, tmp_path, tools: LearningTools
) -> None:
    now = datetime(2026, 11, 29, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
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
    history = HistoryPage(archive, vocabulary=tools.vocabulary)
    assert history.open_session("kept") and history.session is not None

    tools.vocabulary.save_sentence(
        (SentencePart("电脑", "computer", (), "Video"),),
        "电脑",
        "computer",
        "saved",
        "en",
        "kept",
        7,
    )

    assert history.session._marked_lines == (7,)


def test_saved_sentences_list_newest_first_and_a_search_finds_either_side(
    page: WordsPage, tools: LearningTools
) -> None:
    save(tools, "我的电脑又卡了", "My computer froze again")
    save(tools, "我们去吃饭吧", "Let's go and eat")
    save(tools, "电脑游戏很好玩", "Computer games are fun", "tricky")
    settle()
    assert originals(page) == ["电脑游戏很好玩", "我们去吃饭吧", "我的电脑又卡了"]
    card = page.first.sentences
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
    save(tools, "我们去吃饭吧", "Let's go and eat", "tricky")
    computer = entry(tools, "电脑")
    tools.vocabulary.save(
        computer, "电脑", "電腦", "diàn nǎo", "computer", "saved", LookupContext("")
    )
    settle()
    card = page.first.sentences
    card.category.setCurrentIndex(card.category.findData("tricky"))
    assert originals(page) == ["我们去吃饭吧"]
    card.category.setCurrentIndex(0)
    card.word.showPopup()
    card.word.hidePopup()
    card.word.setCurrentIndex(card.word.findData(computer))
    assert originals(page) == ["我的电脑又卡了"]


def test_the_saved_word_filter_is_built_when_opened_and_keeps_up(
    page: WordsPage, tools: LearningTools
) -> None:
    """1067: Words' first show doesn't list the saved words (about 8 ms at
    30,000 words met); the closed box still says "All saved words", and
    opening it lists them as before, sorted, including a word saved after
    it was first opened."""
    save(tools, "我的电脑又卡了", "My computer froze again")
    words = ["电脑", "游戏", "个人"]
    for word in words:
        tools.vocabulary.save(
            entry(tools, word), word, "", "", "", "saved", LookupContext("")
        )
    settle()
    card = page.first.sentences

    def choices() -> list[str]:
        return [card.word.itemText(n) for n in range(card.word.count())]

    assert card.word.isVisible()
    assert choices() == ["All saved words"]
    assert card.word.currentText() == "All saved words"
    card.word.showPopup()
    card.word.hidePopup()
    assert choices() == ["All saved words", *sorted(words)]

    later = entry(tools, "北京")
    tools.vocabulary.save(later, "北京", "", "", "", "saved", LookupContext(""))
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
    assert page.first.sentences.sort.currentData() == "newest"
    assert originals(page) == ["第二句", "第一句"]


@pytest.mark.parametrize("selected", [False, True])
def test_sentence_row_highlight_reaches_margin_without_moving_contents(
    page: WordsPage, tools: LearningTools, selected: bool
) -> None:
    """1515: row ink reaches into the card margin, while the text and the
    trailing action stay on the heading/search edges in either visual state."""
    save(tools, "第一句", "First")
    page.resize(900, 700)
    page.show()
    settle()
    card = page.first.sentences
    row = rows(page)[0]
    if selected:
        row.set_selected(True)
    settle()

    assert row.mapTo(card, row.rect().topLeft()).x() == card.search.x()
    assert (
        row.original.mapTo(card, row.original.rect().topLeft()).x() == card.search.x()
    )
    # The trailing action: Move to… since 1887 put the line actions first.
    assert (
        row.move_to.mapTo(card, row.move_to.rect().topRight()).x()
        == card.sort.geometry().right()
    )


def test_saved_selection_wash_extends_into_the_margin(
    page: WordsPage, tools: LearningTools
) -> None:
    """1515: the selected paint, not merely selected state, covers old padding."""
    save(tools, "第一句", "First")
    page.setStyleSheet(style.stylesheet(style.current()))  # the app's real paint
    page.resize(900, 700)
    page.show()
    settle()
    card = page.first.sentences
    row = rows(page)[0]

    row.set_selected(False)
    settle()
    plain = row.grab().toImage()
    row.set_selected(True)
    settle()
    selected = row.grab().toImage()

    # Four pixels in is the former horizontal padding: deliberately outside
    # the text and buttons, but inside the row's rounded selection wash.
    sample_x, sample_y = 4, row.height() // 2
    assert plain.pixelColor(sample_x, sample_y) != selected.pixelColor(
        sample_x, sample_y
    )
    assert row.mapTo(card, row.rect().topLeft()).x() == card.search.x()
    assert (
        row.original.mapTo(card, row.original.rect().topLeft()).x() == card.search.x()
    )
    # The trailing action: Move to… since 1887 put the line actions first.
    assert (
        row.move_to.mapTo(card, row.move_to.rect().topRight()).x()
        == card.sort.geometry().right()
    )


@pytest.mark.parametrize("sort", ["newest", "oldest"])
def test_open_saved_selects_and_reveals_the_most_recent_save(
    page: WordsPage, tools: LearningTools, sort: str
) -> None:
    """The shared destination used by every caption-window entry point."""
    for n in range(SHOWN + 8):
        save(tools, f"第{n}句", f"Sentence {n}")
    card = page.first.sentences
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
    assert page.first.sentences.select_newest() is None
    assert page.first.sentences.selected_sentences() == []


def test_open_saved_uses_save_order_when_times_are_equal(
    page: WordsPage, tools: LearningTools
) -> None:
    for original in ("第一句", "第二句", "第三句"):
        tools.vocabulary.save_sentence(
            (SentencePart(original, "", (), "Discord"),),
            original,
            "",
            "saved",
            "en",
        )
    newest = tools.vocabulary.sentences[0]
    page.first.sentences.select_newest()
    assert newest.original == "第三句"
    assert page.first.sentences.selected_sentences() == [newest]


def test_oldest_first_sort(page: WordsPage, tools: LearningTools) -> None:
    save(tools, "第一句", "First")
    save(tools, "第二句", "Second")
    settle()
    card = page.first.sentences
    card.sort.setCurrentIndex(card.sort.findData("oldest"))
    assert originals(page) == ["第一句", "第二句"]


def test_a_few_then_show_more(page: WordsPage, tools: LearningTools) -> None:
    for n in range(SHOWN + 5):
        save(tools, f"第{n}句", f"Sentence {n}")
    settle()
    card = page.first.sentences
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
    rows(page)[0].move_to.click()
    menu = page.first.sentences.menu
    assert menu is not None
    next(a for a in menu.actions() if a.text() == "Tricky").trigger()
    settle()
    assert tools.vocabulary.sentences[0].category_id == "tricky"
    assert "Tricky" in rows(page)[0].about.text()
    menu.close()


@pytest.mark.row(30)
def test_remove_keeps_scroll_and_moves_the_next_sentence_into_its_place(
    page: WordsPage, tools: LearningTools
) -> None:
    for n in range(80):
        save(tools, f"第{n}句", f"Sentence {n}")
    page.first.sentences.shown = 80
    page.first.sentences.refresh()
    page.resize(760, 480)
    page.show()
    settle()
    bar = page.verticalScrollBar()
    bar.setValue(bar.maximum() // 2)
    settle()
    before_scroll = bar.value()
    before = rows(page)
    under_pointer = next(
        row
        for row in before
        if 100 <= row.mapTo(page.viewport(), row.rect().topLeft()).y() < 180
    )
    at = before.index(under_pointer)
    removed_y = under_pointer.mapTo(page.viewport(), under_pointer.rect().topLeft()).y()
    next_row = before[at + 1]
    next_text = next_row.original.text()
    under_pointer.remove.click()
    assert under_pointer.isHidden()
    assert page.first.sentences.list.indexOf(next_row) == at
    settle()
    replacement = next(row for row in rows(page) if row.original.text() == next_text)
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


@pytest.mark.row(30)
def test_removing_one_of_a_thousand_sentences_is_answered_within_30_ms(
    page: WordsPage, tools: LearningTools
) -> None:
    for n in range(1_000):
        save(tools, f"第{n}句", f"Sentence {n}")
    settle()
    started = perf_counter()
    rows(page)[10].remove.click()
    elapsed_ms = (perf_counter() - started) * 1_000
    assert elapsed_ms < 30, f"removal took {elapsed_ms:.1f} ms"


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
    """Saved at 09:00 UTC (the made-up learner's clock), it says when in this
    PC's local time: 20:00 in Melbourne, 04:00 in New York. In zones the test
    sets, not the machine's: CI's Linux and GitHub's run in UTC, the train's
    Windows checks in Melbourne's (polyglotic-hq 1108)."""
    with local_zone(zone):
        save(tools, "好吃吗", "Is it good?")
        settle()
        about = rows(page)[0].about.text()
    assert about.startswith("Saved · Discord · ")
    assert about.endswith(shown)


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
        f"Saved words ({len(vocabulary.saved_words)})",
        f"Repeated ({len(vocabulary.keep_hearing(50))})",
        "Progress",
    ]
    assert page.tabs.currentIndex() == 0
    for tab, surface in enumerate(
        ("sentences", "saved_card", "hearing_card", "level_card")
    ):
        words = page.select_tab(tab)
        settle()
        shown = getattr(words, surface)
        assert shown.isVisible()


def test_tabs_build_only_when_first_opened(page: WordsPage) -> None:
    """The default surface alone pays its widget construction cost."""
    names = ("words.sentences", "words.saved", "words.keep_hearing", "words.search")
    for tab in range(len(names)):
        page.tabs.setCurrentIndex(tab)
        settle()
        widgets = [page.first.findChild(QWidget, name) for name in names]
        assert {i for i, widget in enumerate(widgets) if widget is not None} == set(
            range(tab + 1)
        )


def test_a_warm_return_to_a_kept_tab_does_not_refresh(
    page: WordsPage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switching visibility alone does not reread an already-current model."""
    page.tabs.setCurrentIndex(1)
    settle()
    page.tabs.setCurrentIndex(0)
    settle()
    refreshes = 0
    real = page.first.refresh

    def refresh() -> None:
        nonlocal refreshes
        refreshes += 1
        real()

    monkeypatch.setattr(page.first, "refresh", refresh)
    page.tabs.setCurrentIndex(1)
    settle()
    assert refreshes == 0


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
        "saved",
        LookupContext("我的电脑"),
    )
    settle()
    assert page.tabs.tabText(1) == "Saved words (1)"
    tools.vocabulary.unsave(computer.entry_id)
    settle()
    assert page.tabs.tabText(1) == "Saved words (0)"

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
    page.tabs.setCurrentIndex(2)
    page.hide()
    page.show()
    settle()
    assert page.tabs.currentIndex() == 2
    another_run = WordsPage(tools, None)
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
    assert "Saved words (0)" in names
    assert any(name.startswith("Repeated (") for name in names)
    assert "Progress" in names


def test_a_filter_box_has_room_for_its_widest_choice_as_drawn(
    page: WordsPage,
) -> None:
    """472: Qt sizes a box to its choices' ink but draws them by their
    advance - in Korean ("모든 저장한 단어", Malgun Gothic) 2 px wider, past
    the box's text room. The filters have room for what they draw."""
    card = page.first.sentences
    card.setStyleSheet(style.stylesheet(style.current()))  # the app's, as in the lab
    font = QFont(card.word.font())
    font.setFamilies(["Segoe UI", "Malgun Gothic"])
    font.setPixelSize(13)
    for box in (card.word, card.category):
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


def test_open_in_polyglotic_lands_on_the_saved_sentence_in_its_language(
    qapp: QApplication,
) -> None:
    """1744 (the founder, 2026-12-04, on 0.1.16: "the save and click doesn't
    link to the right place in sentences"): the caption window's hover Save,
    then its toast's "Open in Polyglotic", opens Words on the section of the
    language the line was spoken in - not the first - with that very
    sentence selected, wholly in view and lit as a hover lights it. Its
    language is second, and 35 older saves sorted oldest first put it at
    the bottom of its list, past the first Show more."""
    from PySide6.QtTest import QTest
    from tests.ui.fakes import Built, MemorySettingsStore
    from tests.ui.test_every_dictionary_at_once import english

    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.main import wire_caption_windows
    from polyglotic_desktop.ui.recorded_captions import EN, ZH, clause, finished
    from polyglotic_desktop.ui_next.toast import current_toast, toast_text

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
        assert [s.language for s in page.sections] == ["zh", "en"]
        wire_caption_windows(built.windows, built.desktop, lambda: None)
        built.windows.set_captioned([("Web Browser", app)])
        window = built.windows.windows["Web Browser"]
        for number in range(35):
            en.vocabulary.save_sentence(
                (SentencePart(f"Earlier line {number}", "", (), "Video Player"),),
                f"Earlier line {number}",
                f"更早 {number}",
                "saved",
                "zh",
            )
            en.vocabulary._clock.advance(seconds=1)  # type: ignore[attr-defined]
        for number in range(10):
            tools.vocabulary.save_sentence(
                (SentencePart(f"中文 {number}", "", (), "Video Player"),),
                f"中文 {number}",
                f"Chinese {number}",
                "saved",
                "en",
            )
        hub.show(picker=False)
        hub.window.resize(900, 520)
        hub.window.go_to("words")
        card = page.sections[1].words.sentences
        card.sort.setCurrentIndex(card.sort.findData("oldest"))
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
        saved = en.vocabulary.sentences[0]
        assert saved.original == "they keep running"
        assert all(s.id != saved.id for s in tools.vocabulary.sentences)
        assert toast_text() == "Saved — Open in Polyglotic"
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        QTest.qWait(1000)  # every deferred refresh and reveal has run

        assert hub.window.current == "words"
        assert page.tabs.currentIndex() == 0
        section = page.sections[1]
        assert section.heading.isChecked() and section.words.isVisible()
        assert [s.id for s in card.selected_sentences()] == [saved.id]
        row = next(r for r in card._row_list if r.sentence_id == saved.id)
        assert row is card._row_list[-1]  # oldest first: the bottom of its list
        viewport = page.viewport()
        top = row.mapTo(viewport, row.rect().topLeft()).y()
        bottom = row.mapTo(viewport, row.rect().bottomLeft()).y()
        assert top >= 0 and bottom < viewport.height()
        assert row.property("lit") is True
    finally:
        built.close()
