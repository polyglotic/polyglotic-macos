"""Words by language (polyglotic-hq 250, the user's F23): a section per
language learned. With one, simply open - the page as it was; with several,
each opens and closes under a heading with its count, and stays as the
learner left it, between runs. Made-up learning, kept in memory; offscreen."""

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample, english_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui_next.test_words import open_tab

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.views.words import LanguageGroup, language_groups
from polyglotic_desktop.ui_next.words_page import (
    OPEN_KEY,
    OpenLanguages,
    WordsPage,
    heading,
)


@pytest.fixture(autouse=True)
def windows_deleted(qapp: QApplication) -> Iterator[None]:
    before = set(QApplication.topLevelWidgets())
    yield
    for widget in QApplication.topLevelWidgets():
        if widget not in before:
            widget.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def settle() -> None:
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


# -- the sections, as plain Python ------------------------------------------------------


def test_one_language_is_simply_open() -> None:
    assert language_groups(["zh"], {"zh": False}) == [LanguageGroup("zh", True, False)]


def test_several_open_and_close_the_first_open_to_start_with() -> None:
    assert language_groups(["zh", "en"], {}) == [
        LanguageGroup("zh", True, True),
        LanguageGroup("en", False, True),
    ]


def test_several_stay_as_the_learner_left_them() -> None:
    assert language_groups(["zh", "en"], {"zh": False, "en": True}) == [
        LanguageGroup("zh", False, True),
        LanguageGroup("en", True, True),
    ]


# -- the page --------------------------------------------------------------------------


def chinese() -> LearningTools:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.caption_finished("c1", tools.words_in("我的电脑"), False)
    return tools


def english() -> LearningTools:
    tools = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    tools.vocabulary.caption_finished("c1", tools.words_in("she runs"), False)
    return tools


def shown(learners: list[LearningTools], opened: OpenLanguages) -> WordsPage:
    page = WordsPage(learners, None, opened=opened)
    page.resize(900, 700)
    page.show()
    settle()
    page.learning_changed()
    settle()
    return page


def test_with_one_language_the_page_has_no_heading_and_is_open(
    qapp: QApplication,
) -> None:
    page = shown([chinese()], OpenLanguages())
    open_tab(page, 1)
    page.show_filter.buttons[3].click()  # All met words
    settle()
    assert not page.language_filter.isVisible()
    assert page.words.isVisible()


def test_each_language_has_a_heading_with_its_count_and_opens_and_closes(
    qapp: QApplication,
) -> None:
    """2909: one unified list across languages with a language filter when 2+."""
    zh, en = chinese(), english()
    page = shown([zh, en], OpenLanguages())
    assert page.language_filter.isVisible()
    assert [
        page.language_filter.itemText(i) for i in range(page.language_filter.count())
    ] == ["All languages", "Chinese", "English"]
    assert heading("zh", 1) == "Chinese · 1 word met"
    assert heading("en", 2) == "English · 2 words met"
    open_tab(page, 1)
    page.show_filter.buttons[3].click()  # All words
    settle()
    all_langs = {item.language for item in page.words.words.items}
    assert all_langs == {"zh", "en"}
    # Filter to English only
    page.language_filter.setCurrentIndex(page.language_filter.findData("en"))
    settle()
    assert {item.language for item in page.words.words.items} == {"en"}
    # Filter back to All languages
    page.language_filter.setCurrentIndex(0)
    settle()
    assert {item.language for item in page.words.words.items} == {"zh", "en"}


@pytest.mark.row(29)
def test_two_languages_contribute_to_each_tab_and_to_the_counts(
    qapp: QApplication,
) -> None:
    zh, en = chinese(), english()
    page = shown([zh, en], OpenLanguages())
    settle()
    expected = (
        sum(len(learner.vocabulary.sentences) for learner in (zh, en)),
        sum(len(learner.vocabulary.saved_words) for learner in (zh, en)),
    )
    for tab, count in enumerate(expected):
        assert page.tabs.tabText(tab).endswith(f"({count})")
    assert page.tabs.tabText(2) == "Progress"
    for tab in range(3):
        open_tab(page, tab)
    assert len(page._progress_sections) == 2
    assert all(section.level_card.isVisible() for section in page._progress_sections)


@pytest.mark.row(39)
def test_no_words_yet_still_shows_zero_count_tabs(qapp: QApplication) -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    page = shown([tools], OpenLanguages())
    assert [page.tabs.tabText(i) for i in range(page.tabs.count())] == [
        "Sentences (0)",
        "Words (0)",
        "Progress",
    ]
    assert page.sentences.empty.isVisible()


def test_showing_words_counts_badges_without_read_ahead(qapp: QApplication) -> None:
    """1271: a learner without dictionary read-ahead still gets counts."""
    learner = chinese()
    page = WordsPage(learner, None)
    assert page.tabs.tabText(0) == "Sentences"

    page.resize(900, 700)
    page.show()
    qapp.processEvents()

    assert [page.tabs.tabText(i) for i in range(3)] == [
        "Sentences (0)",
        "Words (0)",
        "Progress",
    ]


def test_start_waits_for_read_ahead_before_counting_vocabulary(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1271: neither paint nor the gap before prepare reads badge data."""
    refreshes = 0
    real = WordsPage._refresh_tabs

    def refresh(page: WordsPage) -> None:
        nonlocal refreshes
        refreshes += 1
        real(page)

    monkeypatch.setattr(WordsPage, "_refresh_tabs", refresh)
    learner = chinese()
    page = WordsPage(learner, None)
    during_construction = refreshes

    qapp.processEvents()  # main's window-to-first-paint event turn
    assert refreshes == during_construction
    # There must be no hook for main to synchronously count in the gap after
    # paint and before prepare; read_ahead_done is the startup trigger.
    assert not hasattr(page, "after_first_paint")
    learner.reading_ahead = True
    page.resize(900, 700)
    page.show()
    page.learning_changed()
    qapp.processEvents()
    # showEvent offers a refresh, but its read-ahead guard must leave the
    # uncounted labels untouched (and read no vocabulary).
    assert refreshes == during_construction + 1
    assert page.tabs.tabText(0) == "Sentences"

    learner.reading_ahead = False
    page.learning_changed()  # as read_ahead_done is wired in main
    qapp.processEvents()
    assert refreshes > during_construction
    assert page.tabs.tabText(1).startswith("Words (")


def test_the_open_state_is_kept_for_next_time(qapp: QApplication) -> None:
    store = MemorySettingsStore({"learning": "zh"})
    opened = OpenLanguages(store)
    opened.set("zh", False)
    opened.set("en", True)
    assert store.values[OPEN_KEY] == {"zh": False, "en": True}
    assert store.values["learning"] == "zh"  # the other settings kept
    again = OpenLanguages(store)
    assert again.opened == {"zh": False, "en": True}


def test_a_closed_language_refreshes_when_opened(qapp: QApplication) -> None:
    """2909: words heard in a filtered-out language appear when selected again."""
    zh, en = chinese(), english()
    page = shown([zh, en], OpenLanguages())
    en.changed.connect(page.learning_changed)
    open_tab(page, 2)
    for sec in page._progress_sections:
        sec.reveal_detail()
    english_sec = next(s for s in page._progress_sections if s.language == "en")
    before = english_sec.heard.words_met
    page.language_filter.setCurrentIndex(page.language_filter.findData("zh"))
    settle()
    en.vocabulary.caption_finished("c2", en.words_in("they keep running"), False)
    settle()
    assert english_sec.heard.words_met == before  # hidden while filtered to zh
    page.language_filter.setCurrentIndex(0)  # All languages
    settle()
    assert english_sec.heard.words_met == len(en.vocabulary.met_words()) > before


def test_a_word_in_the_english_section_is_looked_up_in_english(
    qapp: QApplication,
) -> None:
    """306 / 2909: with both open, opening an English word opens its English detail."""
    zh, en = chinese(), english()
    zh.learn_beside(en)
    page = WordsPage(list(zh.every), None)
    page.resize(900, 700)
    page.show()
    run = en.lookup("run")[0].entry_id
    page.open_word(run, "en")
    settle()
    assert page.word_detail.isVisible()
    assert page.word_detail.headword.text() == "run"
    assert page.word_detail._language_tag is not None
    page.close()


def test_the_in_use_line_shows_only_for_a_main_language_not_open(
    qapp: QApplication,
) -> None:
    """Both open: nothing to say. English made main this run before it
    opened: the page says these are the Chinese words until the next
    start (299's line)."""
    page = shown([chinese()], OpenLanguages())
    page.show_in_use(("zh", "en"), "zh")
    assert page.in_use.isHidden()
    page.show_in_use(("zh", "en"), "en")
    assert page.in_use.isHidden()
    page.show_in_use(("zh",), "en")
    assert not page.in_use.isHidden()
    assert page.in_use.text().startswith("These are your Chinese words.")


def test_a_closed_section_says_how_many_words_it_holds(qapp: QApplication) -> None:
    """2909: Progress waits for read-ahead, then shows both languages' counts."""
    zh, en = chinese(), english()
    en.reading_ahead = True
    page = shown([zh, en], OpenLanguages())
    open_tab(page, 2)
    english_sec = next(s for s in page._progress_sections if s.language == "en")
    assert english_sec.reading.isVisible()
    en.reading_ahead = False
    page.learning_changed()
    english_sec.reveal_detail()
    settle()
    met = len(en.vocabulary.met_words())
    assert met > 0 and english_sec.heard.words_met == met
    en.changed.connect(page.learning_changed)
    en.vocabulary.set_status(en.lookup("keep")[0].entry_id, WordStatus.KNOWN)
    en.vocabulary.caption_finished("c2", en.words_in("they keep running"), False)
    page.learning_changed("statuses")
    settle()
    assert english_sec.heard.words_met == len(en.vocabulary.met_words())
    assert heading("en", None) == "English"


def test_both_section_counts_wait_for_read_ahead(qapp: QApplication) -> None:
    """1272 / 2909: startup waits for read-ahead across open languages."""
    zh, en = chinese(), english()
    zh.reading_ahead = en.reading_ahead = True
    reads = [0, 0]
    originals = [zh.vocabulary.met_words, en.vocabulary.met_words]

    def counted(at: int):
        def read():
            reads[at] += 1
            return originals[at]()

        return read

    zh.vocabulary.met_words = counted(0)  # type: ignore[method-assign]
    en.vocabulary.met_words = counted(1)  # type: ignore[method-assign]
    page = shown([zh, en], OpenLanguages())
    assert reads == [0, 0]
    assert page.tabs.tabText(0) == "Sentences"

    zh.reading_ahead = en.reading_ahead = False
    page.learning_changed()
    settle()

    assert page.tabs.tabText(0) == "Sentences (0)"
    assert page.tabs.tabText(1) == "Words (0)"
