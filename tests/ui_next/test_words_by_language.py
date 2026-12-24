"""Words uses one list, with a language filter shared across tabs."""

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import chinese_sample, english_sample
from tests.ui.fakes import Built, MemorySettingsStore, tools_for
from tests.ui_next.test_words import open_tab

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.words_page import WordsPage


def settle() -> None:
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def chinese() -> LearningTools:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    tools.vocabulary.caption_finished("c1", tools.words_in("我的电脑"), False)
    return tools


def english() -> LearningTools:
    tools = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    tools.vocabulary.caption_finished("c1", tools.words_in("she runs"), False)
    return tools


def shown(learners: list[LearningTools]) -> WordsPage:
    page = WordsPage(learners)
    page.resize(900, 700)
    page.show()
    settle()
    page.learning_changed()
    settle()
    return page


def test_with_one_language_the_page_has_no_heading_and_is_open(
    qapp: QApplication,
) -> None:
    page = shown([chinese()])
    open_tab(page, 1)
    page.show_filter.buttons[3].click()  # All met words
    settle()
    assert not page.language_filter.isVisible()
    assert page.words.isVisible()


def test_language_filter_limits_the_unified_list(
    qapp: QApplication,
) -> None:
    """One unified list across languages with a language filter when 2+."""
    zh, en = chinese(), english()
    page = shown([zh, en])
    open_tab(page, 1)
    assert not page.language_filter.isVisible()
    assert [
        page.language_filter.itemText(i) for i in range(page.language_filter.count())
    ] == ["All languages", "Chinese", "English"]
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
    page = shown([zh, en])
    settle()
    expected = (
        sum(len(learner.vocabulary.sentences) for learner in (zh, en)),
        sum(len(learner.vocabulary.saved_words) for learner in (zh, en)),
    )
    for tab, count in enumerate(expected):
        assert page.tabs.tabText(tab).endswith(f"({count})")
    for tab in range(2):
        open_tab(page, tab)
    from polyglotic_desktop.ui_next.progress import ProgressPage

    progress = ProgressPage([zh, en])
    progress.resize(900, 700)
    progress.show()
    settle()
    try:
        assert progress.language_filter.isVisible()
        assert progress.level_card.isVisible()
        assert progress.exposure_body is not None and progress.exposure_body.isVisible()
    finally:
        progress.close()


@pytest.mark.row(39)
def test_no_words_yet_still_shows_zero_count_tabs(qapp: QApplication) -> None:
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    page = shown([tools])
    open_tab(page, 0)
    assert [page.tabs.tabText(i) for i in range(page.tabs.count())] == [
        "Sentences (0)",
        "Words (0)",
        "Transcripts (0)",
    ]
    assert page.sentences.empty.isVisible()


def test_showing_words_counts_badges_without_read_ahead(qapp: QApplication) -> None:
    """A learner without dictionary read-ahead still gets counts."""
    learner = chinese()
    page = WordsPage(learner)
    assert page.tabs.tabText(0) == "Sentences"

    page.resize(900, 700)
    page.show()
    qapp.processEvents()

    assert [page.tabs.tabText(i) for i in range(2)] == [
        "Sentences (0)",
        "Words (0)",
    ]


def test_start_waits_for_read_ahead_before_counting_vocabulary(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither paint nor the gap before prepare reads badge data."""
    from polyglotic_desktop.ui_next.words_parts.table_ops import WordsTableController

    refreshes = 0
    real = WordsTableController.refresh_tabs

    def refresh(ctrl: WordsTableController) -> None:
        nonlocal refreshes
        refreshes += 1
        real(ctrl)

    monkeypatch.setattr(WordsTableController, "refresh_tabs", refresh)
    learner = chinese()
    page = WordsPage(learner)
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
    assert refreshes == during_construction
    assert page.tabs.tabText(0) == "Sentences"

    learner.reading_ahead = False
    page.learning_changed()  # as read_ahead_done is wired in main
    qapp.processEvents()
    assert refreshes > during_construction
    assert page.tabs.tabText(1).startswith("Words (")


def test_old_fold_state_is_ignored_but_preserved_for_rollback(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore(
        {"learning": "zh", "words_open": {"zh": False, "en": True}}
    )
    built = Built(store, tools=True)
    try:
        page = built.hub.words
        assert page is not None
        page.add_learner(english())
        assert page.language_filter.currentData() is None
        page.language_filter.setCurrentIndex(page.language_filter.findData("en"))
        assert page.language_filter.currentData() == "en"
        built.desktop.settings.update(window_theme="dark")
    finally:
        built.close()
    assert store.values["words_open"] == {"zh": False, "en": True}
    assert store.values["learning"] == "zh"


def test_a_filtered_language_refreshes_when_shown_again(qapp: QApplication) -> None:
    """Words heard in a filtered-out language appear when selected again."""
    from polyglotic_desktop.ui_next.progress import ProgressPage

    zh, en = chinese(), english()
    page = ProgressPage([zh, en])
    en.changed.connect(page.learning_changed)
    page.resize(900, 700)
    page.show()
    settle()
    try:
        page.language_filter.setCurrentIndex(page.language_filter.findData("en"))
        settle()
        before = int(page.exposure._unique_value.text().replace(",", ""))
        page.language_filter.setCurrentIndex(page.language_filter.findData("zh"))
        settle()
        en.vocabulary.caption_finished("c2", en.words_in("they keep running"), False)
        settle()
        page.language_filter.setCurrentIndex(page.language_filter.findData("en"))
        settle()
        after = int(page.exposure._unique_value.text().replace(",", ""))
        assert after == len(en.vocabulary.met_words()) > before
    finally:
        page.close()


def test_a_word_in_the_english_section_is_looked_up_in_english(
    qapp: QApplication,
) -> None:
    """With both open, opening an English word opens its English detail."""
    zh, en = chinese(), english()
    zh.learn_beside(en)
    page = WordsPage(list(zh.every))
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
    """Both open: nothing to say. English made main this run before it opened: the
    page says these are the Chinese words until the next start."""
    page = shown([chinese()])
    page.show_in_use(("zh", "en"), "zh")
    assert page.in_use.isHidden()
    page.show_in_use(("zh", "en"), "en")
    assert page.in_use.isHidden()
    page.show_in_use(("zh",), "en")
    assert not page.in_use.isHidden()
    assert page.in_use.text().startswith("These are your Chinese words.")


def test_progress_shows_the_word_count_for_each_language(qapp: QApplication) -> None:
    """Progress waits for read-ahead, then shows the active language's counts."""
    from polyglotic_desktop.ui_next.progress import ProgressPage

    zh, en = chinese(), english()
    en.reading_ahead = True
    page = ProgressPage([zh, en])
    page.resize(900, 700)
    page.show()
    settle()
    try:
        page.language_filter.setCurrentIndex(page.language_filter.findData("en"))
        settle()
        assert page.reading.isVisible()
        en.reading_ahead = False
        page.learning_changed()
        settle()
        met = len(en.vocabulary.met_words())
        assert not page.reading.isVisible()
        assert met > 0
        assert int(page.exposure._unique_value.text().replace(",", "")) == met
        en.changed.connect(page.learning_changed)
        en.vocabulary.set_status(en.lookup("keep")[0].entry_id, WordStatus.KNOWN)
        en.vocabulary.caption_finished("c2", en.words_in("they keep running"), False)
        page.learning_changed("statuses")
        settle()
        assert int(page.exposure._unique_value.text().replace(",", "")) == len(
            en.vocabulary.met_words()
        )
    finally:
        page.close()


def test_both_section_counts_wait_for_read_ahead(qapp: QApplication) -> None:
    """Startup waits for read-ahead across open languages."""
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
    page = shown([zh, en])
    assert reads == [0, 0]
    assert page.tabs.tabText(0) == "Sentences"

    zh.reading_ahead = en.reading_ahead = False
    page.learning_changed()
    settle()

    assert page.tabs.tabText(0) == "Sentences (0)"
    assert page.tabs.tabText(1) == "Words (0)"
