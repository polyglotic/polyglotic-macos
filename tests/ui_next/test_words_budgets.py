"""Words at 1,000, 10,000 and 30,000 words met, held to its budgets
(polyglotic-hq 1044, 933 learning-3; M1 criterion 1.6): its first show
within `PAGE_SWITCH_COLD` (50 ms) - after the read ahead, and after a
finished caption was counted, as for a learner listening and then opening
Words; each other tab's cold open within 50 ms, every kept tab's warm open
within 16 ms; and a first search within `CLICK` (30 ms).

Each is the UI lab's `words_met` measure (`tools/words_timing.py`'s
`Learner`): the median of five fresh pages over one made-up learner is
one run (decision 0047), judged by `budget_judge.within`. Before 1044, on
gpubox at 30,000 words met: the first show 83.9 ms, a first search 60.7
(933's job 12, 2026-11-26); the UI lab previously held the first show to
its budget up to 10,000 words met only and now gates the full 30,000.

The tab timings include construction and Qt's queued layout work."""

import inspect
import statistics
import time
from collections.abc import Callable, Iterable, Iterator

import pytest
from PySide6.QtWidgets import QApplication, QWidget
from tests import budget_judge
from tests.budget_judge import Sampled, longest_allowed, median_allowed, within
from tools.pytest_budgets_not_judged import BUDGETS_NOT_JUDGED
from tools.ui_lab.pages import WORDS_MET_GATED
from tools.words_timing import FRESH, Learner

from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.perf import budgets
from tools import busy_pc

SIZES = (1_000, 10_000, 30_000)
"""Words met: 933's three sizes. 30,000 is the M1 criterion's."""
PLANTED_SECONDS = 0.06
"""Seconds: deliberately beyond a cold page or tab's 50 ms budget."""


def over_page_switch_limit() -> str:
    """The judge reports both this runner's median and invariant slot limit."""
    return (
        rf"over its {median_allowed(budgets.PAGE_SWITCH_COLD):g} ms "
        rf"\(any one run {longest_allowed(budgets.PAGE_SWITCH_COLD):g} ms\)"
    )


def test_the_ui_lab_gates_the_m1_word_count() -> None:
    assert SIZES[-1] == WORDS_MET_GATED


@pytest.fixture(scope="module", params=SIZES, ids=lambda met: f"{met}_met")
def learner(
    request: pytest.FixtureRequest,
    qapp: QApplication,
    retained_module_windows: list[Callable[[], Iterable[QWidget]]],
) -> Iterator[Learner]:
    found = Learner(request.param, qapp)
    retained_module_windows.append(
        lambda: (window for _, window in found.shown if isinstance(window, QWidget))
    )
    try:
        yield found
    finally:
        found.close()


def first_show(learner: Learner, after_a_caption: bool) -> Sampled:
    return Sampled((statistics.median(learner.first_shows(after_a_caption)),))


def first_search(learner: Learner) -> Sampled:
    """A first search on each of five fresh pages, each shown first."""
    runs = []
    for _ in range(FRESH):
        learner.timed(learner.fresh())
        runs.append(learner.search("sky"))
    return Sampled((statistics.median(runs),))


@pytest.mark.timing
def test_the_first_show_within_its_budget(learner: Learner) -> None:
    within(budgets.PAGE_SWITCH_COLD, lambda: first_show(learner, False))


@pytest.mark.timing
def test_the_first_show_after_a_caption_within_its_budget(learner: Learner) -> None:
    """The read model kept by the change itself: no rebuild before the show."""
    within(budgets.PAGE_SWITCH_COLD, lambda: first_show(learner, True))


@pytest.mark.timing
def test_a_first_search_within_the_click_budget(learner: Learner) -> None:
    """Each word's search line made with its text, read ahead: none here."""
    within(budgets.CLICK, lambda: first_search(learner))


def _calm_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a planted regression deterministic and omit it from run records."""
    monkeypatch.delenv(BUDGETS_NOT_JUDGED, raising=False)
    monkeypatch.setattr(budget_judge, "JUDGED", [])
    monkeypatch.setattr(busy_pc, "busy_share", lambda *_: 0.0)


@pytest.mark.timing
@pytest.mark.parametrize("learner", [SIZES[0]], indirect=True, ids=["1000_met"])
def test_a_planted_slow_path_fails_the_first_show(
    learner: Learner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The judge catches a slow saved-sentence read used by the first show."""
    _calm_judge(monkeypatch)
    descriptor = inspect.getattr_static(Vocabulary, "sentences")
    assert isinstance(descriptor, property)
    real = descriptor.fget
    assert real is not None

    def slow(self: Vocabulary) -> list[SavedSentence]:
        time.sleep(PLANTED_SECONDS)
        return real(self)

    monkeypatch.setattr(Vocabulary, "sentences", property(slow))

    def planted_first_show() -> Sampled:
        runs = []
        for _ in range(FRESH):
            show = learner.fresh()
            learner.tools.vocabulary.save_sentence(
                (SentencePart("A sentence heard before opening Words."),),
                "A sentence heard before opening Words.",
                "",
                "en",
            )
            runs.append(learner.timed(show))
        return Sampled((statistics.median(runs),))

    with pytest.raises(AssertionError, match=over_page_switch_limit()):
        within(budgets.PAGE_SWITCH_COLD, planted_first_show)


@pytest.mark.timing
@pytest.mark.parametrize("learner", [SIZES[0]], indirect=True, ids=["1000_met"])
def test_a_planted_slow_path_fails_the_saved_tab_cold_open(
    learner: Learner, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The judge catches a slow saved-word read used by Saved words."""
    _calm_judge(monkeypatch)
    descriptor = inspect.getattr_static(Vocabulary, "saved_words")
    assert isinstance(descriptor, property)
    real = descriptor.fget
    assert real is not None

    def slow(self: Vocabulary) -> list[SavedWord]:
        time.sleep(PLANTED_SECONDS)
        return real(self)

    monkeypatch.setattr(Vocabulary, "saved_words", property(slow))
    with pytest.raises(AssertionError, match=over_page_switch_limit()):
        within(
            budgets.PAGE_SWITCH_COLD,
            lambda: Sampled((learner.tab_open(1, warm=False),)),
        )


@pytest.mark.row(38)
@pytest.mark.parametrize("tab", [1, 2], ids=["words", "progress"])
@pytest.mark.timing
def test_each_other_tab_cold_open_within_its_budget(learner: Learner, tab: int) -> None:
    within(
        budgets.PAGE_SWITCH_COLD,
        lambda: Sampled((learner.tab_open(tab, warm=False),)),
    )


@pytest.mark.row(38)
@pytest.mark.timing
@pytest.mark.parametrize("tab", range(3), ids=["sentences", "words", "progress"])
def test_each_tab_warm_open_within_its_budget(learner: Learner, tab: int) -> None:
    within(budgets.WORDS_TAB_WARM, lambda: Sampled((learner.tab_open(tab, warm=True),)))


@pytest.mark.timing
def test_two_language_30000_show_all_refresh_search_sort_within_click_budget(
    qapp: QApplication,
    retained_module_windows: list[Callable[[], Iterable[QWidget]]],
) -> None:
    """F1: 30,000 met words across two languages (15k zh + 15k en) stay within
    CLICK (30 ms) and SLOT (50 ms) for Show All, Refresh, Search, and Sort."""
    import gc

    from tools.ui_lab import heard as lab_heard

    from polyglotic_desktop.ui.learning import LearningTools
    from polyglotic_desktop.ui_next.views.words import WordShow, WordSort
    from polyglotic_desktop.ui_next.words_page import WordsPage

    n_each = 15_000
    zh_tools = lab_heard.met_learner_tools(n_each, lab_heard.met_dictionary(n_each))
    en_tools_raw = lab_heard.met_learner_tools(n_each, lab_heard.met_dictionary(n_each))

    class _SecondLanguage:
        def __init__(self, inner: LearningTools) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> object:
            return getattr(self._inner, name)

        @property
        def language(self) -> str:
            return "en"

        @property
        def is_chinese(self) -> bool:
            return False

    for t in (zh_tools, en_tools_raw):
        t.prepare()
        deadline = time.monotonic() + 60
        while not t.texts_read_ahead and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.005)
        assert t.texts_read_ahead, "the read ahead never came back"

    page = WordsPage([zh_tools, _SecondLanguage(en_tools_raw)], None)  # type: ignore[list-item]
    retained_module_windows.append(lambda: (page,))
    page.resize(960, 740)
    page.show()
    qapp.processEvents()

    def timed(do: Callable[[], object], runs: int = FRESH) -> Sampled:
        samples = []
        collecting = gc.isenabled()
        gc.disable()
        try:
            for _ in range(runs):
                start = time.perf_counter()
                do()
                qapp.processEvents()
                samples.append((time.perf_counter() - start) * 1000.0)
        finally:
            if collecting:
                gc.enable()
        return Sampled((statistics.median(samples),))

    try:
        page.select_tab(1)
        qapp.processEvents()

        # Show All + Sort Recent
        within(
            budgets.CLICK,
            lambda: timed(lambda: page.show_filter.choose(WordShow.ALL)),
        )

        # Refresh on Show All + Recent
        page.show_filter.choose(WordShow.ALL)
        page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.RECENT))
        qapp.processEvents()
        within(budgets.CLICK, lambda: timed(page._refresh_words))

        # Sort Most heard on Unknown and Refresh on All
        def unknown_most_heard() -> None:
            page.show_filter.choose(WordShow.UNKNOWN)
            page.sort_filter.setCurrentIndex(
                page.sort_filter.findData(WordSort.MOST_HEARD)
            )

        within(budgets.CLICK, lambda: timed(unknown_most_heard))

        page.show_filter.choose(WordShow.ALL)
        page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.MOST_HEARD))
        qapp.processEvents()
        within(budgets.CLICK, lambda: timed(page._refresh_words))

        # Sort A–Z on All
        def sort_az() -> None:
            page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.AZ))
            page._refresh_words()

        within(budgets.CLICK, lambda: timed(sort_az, runs=3))

        # Search ("sky") and clear ("") on All + Recent
        page.sort_filter.setCurrentIndex(page.sort_filter.findData(WordSort.RECENT))
        qapp.processEvents()

        def search_sky() -> None:
            page.search.setText("sky")
            page._searching.stop()
            page._refresh_words()

        def search_clear() -> None:
            page.search.setText("")
            page._searching.stop()
            page._refresh_words()

        within(budgets.CLICK, lambda: timed(search_sky))
        within(budgets.CLICK, lambda: timed(search_clear))
    finally:
        page.close()
        page.deleteLater()
        qapp.processEvents()
