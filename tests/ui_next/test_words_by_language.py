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
    open_tab(page, 3)
    (section,) = page.sections
    assert not section.heading.isVisible()
    assert section.words.isVisible() and page.first.words.isVisible()


def test_each_language_has_a_heading_with_its_count_and_opens_and_closes(
    qapp: QApplication,
) -> None:
    zh, en = chinese(), english()
    page = shown([zh, en], OpenLanguages())
    open_tab(page, 2)
    first, second = page.sections
    assert first.heading.isVisible() and second.heading.isVisible()
    assert first.words.isVisible() and not second.words.isVisible()
    open_tab(page, 3)
    met = page.first.heard.words_met
    assert met > 0 and first.heading.text() == f"▾  {heading('zh', met)}"
    assert heading("zh", 1) == "Chinese · 1 word met"
    assert heading("en", 2) == "English · 2 words met"
    second.heading.click()  # opened: its words show, counted
    settle()
    assert second.words.isVisible()
    assert second.heading.text().startswith("▾  English · ")
    open_tab(page, 2)
    assert (
        page.languages[1].hearing.isVisible()
        or page.languages[1].hearing_empty.isVisible()
    )
    first.heading.click()  # closed
    settle()
    assert not first.words.isVisible() and first.heading.text().startswith("▸  ")


@pytest.mark.row(29)
def test_two_languages_contribute_to_each_tab_and_to_the_counts(
    qapp: QApplication,
) -> None:
    zh, en = chinese(), english()
    page = shown([zh, en], OpenLanguages())
    page.sections[1].heading.click()
    settle()
    expected = (
        sum(len(learner.vocabulary.sentences) for learner in (zh, en)),
        sum(len(learner.vocabulary.saved_words) for learner in (zh, en)),
        sum(len(learner.vocabulary.keep_hearing(50)) for learner in (zh, en)),
    )
    for tab, count in enumerate(expected):
        assert page.tabs.tabText(tab).endswith(f"({count})")
    surfaces = (
        "sentences",
        "saved_card",
        "hearing_card",
        "level_card",
    )
    for tab, surface in enumerate(surfaces):
        open_tab(page, tab)
        assert all(getattr(words, surface).isVisible() for words in page.languages)


@pytest.mark.row(39)
def test_no_words_yet_still_shows_zero_count_tabs(qapp: QApplication) -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    page = shown([tools], OpenLanguages())
    assert [page.tabs.tabText(i) for i in range(page.tabs.count())] == [
        "Sentences (0)",
        "Saved words (0)",
        "Repeated (0)",
        "Progress",
    ]
    assert page.first.sentences.empty.isVisible()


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
        "Saved words (0)",
        "Repeated (0)",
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
    assert page.tabs.tabText(2).startswith("Repeated (")


def test_the_open_state_is_kept_for_next_time(qapp: QApplication) -> None:
    store = MemorySettingsStore({"learning": "zh"})
    page = shown([chinese(), english()], OpenLanguages(store))
    page.sections[0].heading.click()  # Chinese closed
    page.sections[1].heading.click()  # English opened
    assert store.values[OPEN_KEY] == {"zh": False, "en": True}
    assert store.values["learning"] == "zh"  # the other settings kept
    page.close()
    again = shown([chinese(), english()], OpenLanguages(store))
    assert not again.sections[0].words.isVisible()
    assert again.sections[1].words.isVisible()


def test_a_closed_language_refreshes_when_opened(qapp: QApplication) -> None:
    """Words heard while it's closed show when it's opened (it isn't
    refreshed while hidden)."""
    zh, en = chinese(), english()
    page = shown([zh, en], OpenLanguages())
    english_words = page.languages[1]
    en.changed.connect(english_words.learning_changed)
    page.sections[1].heading.click()  # opened: counted
    settle()
    open_tab(page, 3)
    before = english_words.heard.words_met
    page.sections[1].heading.click()  # closed again
    settle()
    en.vocabulary.caption_finished("c2", en.words_in("they keep running"), False)
    settle()
    assert english_words.heard.words_met == before  # not while it's closed
    page.sections[1].heading.click()
    settle()
    assert english_words.heard.words_met == len(en.vocabulary.met_words()) > before
    assert (
        page.sections[1]
        .heading.text()
        .endswith(f"{english_words.heard.words_met} words met")
    )


def test_a_word_in_the_english_section_is_looked_up_in_english(
    qapp: QApplication,
) -> None:
    """306: with both open (English beside Chinese, Chinese main), a word in
    English's section pins the shared card in ECDICT - not in CC-CEDICT's
    "Chinese for it" - and the card shows English's own learning data."""
    from PySide6.QtCore import QRect

    from polyglotic_desktop.ui_next.lookup_card import LookupCard
    from polyglotic_desktop.ui_next.views.lookup import Shows

    zh, en = chinese(), english()
    zh.learn_beside(en)
    card = LookupCard(zh)
    page = WordsPage(list(zh.every), card)
    run = en.lookup("run")[0].entry_id
    page.languages[1].look_up(run, QRect(10, 10, 80, 20))
    shown = card.model.card()
    assert card.pinned and card.model.word == "run"
    assert shown.shows is Shows.ENTRY and shown.categories == tuple(
        en.vocabulary.categories
    )
    assert not card.model.is_chinese
    card.close_card()
    card.close()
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
    """306: English beside Chinese, folded away, said "English · 0 words
    met" until opened - closed sections aren't refreshed (250). Its heading
    is counted when the page shows, and again on a Learning change while it
    shows; before it's counted it names the language alone."""
    zh, en = chinese(), english()
    en.reading_ahead = True  # its words still being read, as at the start
    page = shown([zh, en], OpenLanguages())
    english_section = page.sections[1]
    assert english_section.heading.text() == "▸  English"  # not "0 words met"
    en.reading_ahead = False
    page.hide()
    page.show()  # shown again: counted
    settle()
    met = len(en.vocabulary.met_words())
    assert met > 0
    assert english_section.heading.text() == f"▸  {heading('en', met)}"
    en.changed.connect(page.learning_changed)
    en.vocabulary.set_status(en.lookup("keep")[0].entry_id, WordStatus.KNOWN)
    en.vocabulary.caption_finished("c2", en.words_in("they keep running"), False)
    page.learning_changed("statuses")
    settle()
    assert english_section.heading.text() == (
        f"▸  {heading('en', len(en.vocabulary.met_words()))}"
    )
    assert heading("en", None) == "English"


def test_both_section_counts_wait_for_read_ahead(qapp: QApplication) -> None:
    """1272: neither open nor closed heading reads vocabulary at startup;
    both acquire their count when read-ahead announces that it is done."""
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
    assert [section.heading.text() for section in page.sections] == [
        "▾  Chinese",
        "▸  English",
    ]

    zh.reading_ahead = en.reading_ahead = False
    page.learning_changed()
    settle()

    assert reads == [1, 1]
    assert page.sections[0].heading.text().startswith("▾  Chinese · ")
    assert page.sections[1].heading.text().startswith("▸  English · ")
