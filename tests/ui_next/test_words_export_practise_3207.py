"""Horizon 1 Quick Wins on Words & Export (3207 / 3199):

1. Anki export scope & exact item counts preview before writing `.apkg` / CSV.
2. Quiet `Practise saved lines` button at the top of `Words > Sentences` reusing
   `SessionRecall` cleanly (hidden/disabled when 0 saved sentences are in scope).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu
from tests.learning.fakes import MemoryLearningStore
from tests.lexicon.sample import chinese_sample, english_sample
from tests.ui.test_pack_delivery import until
from tests.ui_next.test_words import (
    chosen_file,
    page,
    settle,
    tools,
    windows_deleted,
    written,
)

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.sentences import SentenceLink, SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.session_recall import SessionRecall
from polyglotic_desktop.ui_next.words_page import WordsPage

__all__ = ["page", "tools", "windows_deleted"]


def _save_word(tools: LearningTools, headword: str) -> EntryId:
    found = tools.lookup(headword)[0]
    tools.vocabulary.save(
        found.entry_id,
        found.headword,
        found.traditional,
        found.reading,
        found.meanings[0] if found.meanings else "",
        LookupContext(""),
    )
    return found.entry_id


def _save_linked_sentence(
    tools: LearningTools,
    original: str,
    translation: str,
    words: tuple[str, ...],
    *,
    spoken_language: str = "zh",
    session_id: str | None = None,
    line_number: int | None = None,
) -> str:
    links = tuple(
        SentenceLink((original.index(w), original.index(w) + len(w)), (0, 1), key=True)
        for w in words
    )
    saved = tools.vocabulary.save_sentence(
        (SentencePart(original, translation, links, "Video"),),
        original,
        translation,
        "en",
        session_id=session_id,
        line_number=line_number,
        spoken_language=spoken_language,
    )
    return saved.id


def _zh_en() -> tuple[LearningTools, LearningTools]:
    zh_dict = ChineseDictionary(chinese_sample())
    en_dict = EnglishDictionary(english_sample())
    zh_vocab = Vocabulary(
        MemoryLearningStore(),
        lambda eid, scheme: e.facts(scheme) if (e := zh_dict.entry(eid)) else None,
        "hsk-2025",
    )
    en_vocab = Vocabulary(
        MemoryLearningStore(),
        lambda eid, scheme: e.facts(scheme) if (e := en_dict.entry(eid)) else None,
        "en-common",
    )
    zh = LearningTools(zh_vocab, zh_dict)
    en = LearningTools(en_vocab, en_dict)
    zh.deck_writer = GenankiDeckWriter()
    en.deck_writer = GenankiDeckWriter()
    return zh, en


def _action(menu: QMenu, object_name: str):
    return next(
        (a for a in menu.actions() if a.objectName() == object_name),
        None,
    )


def test_export_menu_shows_language_scope_and_exact_item_counts_before_writing(
    tools: LearningTools,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clicking Export to Anki… previews language scope and exact word/sentence counts."""
    tools.deck_writer = GenankiDeckWriter()
    _save_word(tools, "电脑")
    _save_word(tools, "足球")
    _save_linked_sentence(tools, "我们买苹果。", "We buy apples.", ("苹果",))

    page = WordsPage(tools, None)
    page.resize(900, 700)
    page.show()
    settle()
    try:
        page.export_anki.click()
        settle()
        scope = _action(page.export_menu, "words.export_scope")
        assert scope is not None
        assert not scope.isEnabled()
        assert scope.text() == "Chinese · 2 words, 1 sentence"

        # Existing automated export actions keep their exact labels and behavior.
        deck_action = _action(page.export_menu, "words.export_deck")
        csv_action = _action(page.export_menu, "words.export_csv")
        assert deck_action is not None and deck_action.text() == "Anki deck (.apkg)"
        assert csv_action is not None and csv_action.text() == "CSV"

        # Export CSV first, then toggle "Only words not yet exported in this format".
        csv_path = tmp_path / "words.csv"
        chosen_file(monkeypatch, csv_path)
        csv_action.trigger()
        page.export_menu.close()
        written(page)

        page.export_anki.click()
        settle()
        only_new = _action(page.export_menu, "words.export_only_new")
        assert only_new is not None
        only_new.setChecked(True)
        settle()
        scope_after_toggle = _action(page.export_menu, "words.export_scope")
        assert scope_after_toggle is not None
        assert scope_after_toggle.text() == (
            "Chinese · .apkg: 2 words, 1 sentence · CSV: 0 words, 0 sentences"
        )
        page.export_menu.close()

        # Reopening with only_new active keeps showing exact pending counts, then writes .apkg.
        apkg_path = tmp_path / "words.apkg"
        chosen_file(monkeypatch, apkg_path)
        page.export_anki.click()
        settle()
        scope_reopened = _action(page.export_menu, "words.export_scope")
        assert scope_reopened is not None
        assert scope_reopened.text() == (
            "Chinese · .apkg: 2 words, 1 sentence · CSV: 0 words, 0 sentences"
        )
        deck_action = _action(page.export_menu, "words.export_deck")
        assert deck_action is not None
        deck_action.trigger()
        page.export_menu.close()
        written(page)
        assert apkg_path.is_file()

        # After both formats exported, only_new scope shows 0 words, 0 sentences.
        page.export_anki.click()
        settle()
        scope_done = _action(page.export_menu, "words.export_scope")
        assert scope_done is not None
        assert scope_done.text() == "Chinese · 0 words, 0 sentences"
        page.export_menu.close()
    finally:
        page.close()
        page.deleteLater()
        settle()


def test_export_menu_shows_scope_and_counts_per_language_in_multi_language_mode(
    qapp: QApplication,
) -> None:
    """Under All languages, top-level and per-language submenus show exact counts."""
    zh, en = _zh_en()
    _save_word(zh, "电脑")
    _save_word(zh, "足球")
    _save_linked_sentence(zh, "我们买苹果。", "We buy apples.", ("苹果",))

    _save_word(en, "run")
    _save_linked_sentence(
        en,
        "We buy fresh apples.",
        "Nous achetons des pommes.",
        (),
        spoken_language="en",
    )
    _save_linked_sentence(
        en, "They walk home fast.", "Ils rentrent vite.", (), spoken_language="en"
    )

    page = WordsPage([zh, en], None)
    page.resize(900, 700)
    page.show()
    settle()
    try:
        page.export_anki.click()
        settle()
        top_scope = _action(page.export_menu, "words.export_scope")
        assert top_scope is not None and not top_scope.isEnabled()
        assert top_scope.text() == "All languages · 3 words, 3 sentences"

        submenus: dict[str, QMenu] = {}
        for act in page.export_menu.actions():
            sub = act.menu()
            if isinstance(sub, QMenu):
                submenus[act.text()] = sub
        assert "Chinese" in submenus and "English" in submenus
        zh_scope = _action(submenus["Chinese"], "words.export_scope.zh")
        en_scope = _action(submenus["English"], "words.export_scope.en")
        assert (
            zh_scope is not None and zh_scope.text() == "Chinese · 2 words, 1 sentence"
        )
        assert (
            en_scope is not None and en_scope.text() == "English · 1 word, 2 sentences"
        )
        page.export_menu.close()

        # Filtering to English switches to single-language scope preview.
        en_index = page.language_filter.findData("en")
        assert en_index >= 0
        page.language_filter.setCurrentIndex(en_index)
        settle()
        page.export_anki.click()
        settle()
        filtered_scope = _action(page.export_menu, "words.export_scope")
        assert (
            filtered_scope is not None
            and filtered_scope.text() == "English · 1 word, 2 sentences"
        )
        page.export_menu.close()
    finally:
        page.close()
        page.deleteLater()
        settle()


def test_practise_saved_lines_hidden_when_empty_and_opens_session_recall(
    page: WordsPage, tools: LearningTools
) -> None:
    """Practise saved lines stays hidden/disabled at 0 sentences and opens SessionRecall."""
    recall = page.sentence_recall
    assert isinstance(recall, SessionRecall)
    assert recall.toggle.objectName() == "words.practise_saved_lines"
    assert recall.toggle.text() == "Practise saved lines"
    assert recall.toggle.property("kind") == "quiet"

    # Empty state: hidden and disabled cleanly.
    assert not recall.isVisible()
    assert not recall.toggle.isEnabled()
    assert not recall.body.isVisible()

    # Save three sentences with four distinct linked words so recall builds 3 questions.
    opened_sources: list[tuple[str, int]] = []

    def _record_open(sid: str, line: int) -> bool:
        opened_sources.append((sid, line))
        return True

    page.use_transcript_opener(_record_open)
    id1 = _save_linked_sentence(
        tools,
        "我们买苹果。",
        "We buy apples.",
        ("苹果",),
        session_id="sess-1",
        line_number=1,
    )
    id2 = _save_linked_sentence(
        tools,
        "我吃香蕉。",
        "I eat bananas.",
        ("香蕉",),
        session_id="sess-1",
        line_number=2,
    )
    id3 = _save_linked_sentence(
        tools,
        "她买草莓和葡萄。",
        "She buys strawberries and grapes.",
        ("草莓", "葡萄"),
        session_id="sess-1",
        line_number=3,
    )
    settle()

    # Visible and enabled at the top of Words > Sentences.
    assert recall.isVisible()
    assert recall.toggle.isVisible()
    assert recall.toggle.isEnabled()
    assert not recall.body.isVisible()
    assert (
        recall.mapTo(page.viewport(), recall.rect().topLeft()).y()
        <= page.sentences.mapTo(page.viewport(), page.sentences.rect().topLeft()).y()
    )

    # Clicking opens SessionRecall and renders real recall questions from saved sentences.
    QTest.mouseClick(recall.toggle, Qt.MouseButton.LeftButton)
    until(lambda: recall.cue.isVisible(), seconds=3)
    assert recall.body.isVisible()
    assert recall.progress.text() == "Question 1 of 3"
    assert "____" in recall.cue.text()
    assert recall.translation.text()
    assert {button.text() for button in recall.answers} == {
        "苹果",
        "香蕉",
        "草莓",
        "葡萄",
    }

    # Answering reveals result and Show in transcript jumps to the sentence's transcript line.
    QTest.mouseClick(recall.answers[0], Qt.MouseButton.LeftButton)
    assert recall.result.isVisible() and recall.result.text()
    assert recall.source.isVisible()
    QTest.mouseClick(recall.source, Qt.MouseButton.LeftButton)
    assert len(opened_sources) == 1 and opened_sources[0][0] == "sess-1"

    # Advancing moves to question 2.
    QTest.mouseClick(recall.advance, Qt.MouseButton.LeftButton)
    assert recall.progress.text() == "Question 2 of 3"

    # Deleting all saved sentences collapses, hides and disables Practise saved lines.
    for sid in (id1, id2, id3):
        tools.vocabulary.unsave_sentence(sid)
    settle()
    assert not recall.isVisible()
    assert not recall.toggle.isEnabled()
    assert not recall.toggle.isChecked()
    assert not recall.body.isVisible()


def test_practise_saved_lines_respects_language_scope_and_handles_sparse_sentences(
    qapp: QApplication,
) -> None:
    """Language filter scopes Practise saved lines; sparse sentences degrade gracefully."""
    zh, en = _zh_en()
    _save_linked_sentence(
        en,
        "We buy fresh apples at the market.",
        "Nous achetons des pommes.",
        (),
        spoken_language="en",
    )
    _save_linked_sentence(
        en,
        "They cook warm soup every evening.",
        "Ils préparent de la soupe.",
        (),
        spoken_language="en",
    )

    page = WordsPage([zh, en], None)
    zh.changed.connect(page.learning_changed)
    en.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    settle()
    try:
        recall = page.sentence_recall
        assert recall.isVisible() and recall.toggle.isEnabled()

        # Clicking works on spaced-script saved sentences even without explicit links.
        QTest.mouseClick(recall.toggle, Qt.MouseButton.LeftButton)
        until(lambda: recall.cue.isVisible(), seconds=3)
        assert recall.progress.text() == "Question 1 of 2"
        assert "____" in recall.cue.text()
        # No transcript line reference -> Show in transcript stays hidden after answering.
        QTest.mouseClick(recall.answers[0], Qt.MouseButton.LeftButton)
        assert not recall.source.isVisible()

        # Switching to Chinese (0 saved sentences) hides, disables, and collapses recall.
        zh_index = page.language_filter.findData("zh")
        assert zh_index >= 0
        page.language_filter.setCurrentIndex(zh_index)
        settle()
        assert not recall.isVisible()
        assert not recall.toggle.isEnabled()
        assert not recall.body.isVisible()

        # Adding 1 tiny sentence with too few words shows the button and a friendly note.
        _save_linked_sentence(zh, "你好", "Hello", (), spoken_language="zh")
        settle()
        assert recall.isVisible() and recall.toggle.isEnabled()
        QTest.mouseClick(recall.toggle, Qt.MouseButton.LeftButton)
        until(
            lambda: (
                recall.body.isVisible()
                and recall.progress.text()
                == "Save a few more lines with words to practise here."
            ),
            seconds=3,
        )
        assert not recall.cue.isVisible()
    finally:
        page.close()
        page.deleteLater()
        settle()
