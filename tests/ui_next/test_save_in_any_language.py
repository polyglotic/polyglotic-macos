"""A learner can save the first word they look up, whatever language they're
learning (polyglotic-hq 1783; 1731's critique P12 and P1). The first run
asks no language (293), so an English learner who clicks a Japanese word
gets a pack's card: Save shows on it, the first Save adds Japanese through
"Learn it too"'s path and keeps the word once Japanese's learning data is
open. Known and Add to deck wait until the language is learned.

Through the real path: a click in the caption window pins the card, a press
on its drawn button acts, production `LearningOffer` changes the settings,
and `packs_beside` and `main.pack_learner_tools` open Japanese's learning
data file in a temporary folder - a turn of the event loop later, as
`main`'s own `open_added` does. Stand-ins: the Japanese pack's entries
(made up, `FakeDictionaryFile`) and its word split. Made-up text; offscreen."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import FakeDictionaryFile, english_sample
from tests.lexicon.test_basic import FakeSplit
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui_next.made_up import at_one_moment, finished_updates
from tests.ui_next.test_lookup_card import AREA, Keys, card, click, find, mouse, window
from tools.recorded_captions import APP, MIC

from polyglotic_desktop import main
from polyglotic_desktop.core.learning.languages import packs_beside
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.captions import Clause, Language
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.main import LearningOffer
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.lookup_card import LookupCard

JAPANESE = FakeDictionaryFile(
    [
        EntryRecord("ja:benkyou", "勉強", "", "べんきょう", ("study",)),
        EntryRecord("ja:nihongo", "日本語", "", "にほんご", ("Japanese language",)),
    ],
    {"勉強": ["ja:benkyou"], "日本語": ["ja:nihongo"]},
)
"""A Japanese pack's entries, made up: the pack download's stand-in."""

LINE = "今日 勉強 日本語"
ADDED = "Japanese is on your Learning page now."


@dataclass
class English:
    """An English learner (the settings learn English only) with a Japanese
    pack here, their caption windows showing a Japanese line."""

    windows: CaptionWindows
    settings: Settings
    tools: LearningTools
    data: Path
    opened: list[main.BackgroundLearningStore]

    def japanese(self) -> LearningTools:
        """Japanese's learning tools, opened beside English's."""
        return self.tools.also["ja"]


@pytest.fixture
def english(qapp: QApplication, tmp_path: Path) -> Iterator[English]:
    tools = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    tools.basic["ja"] = BasicDictionary(JAPANESE, FakeSplit(), "ja")
    settings = Settings(MemorySettingsStore({"learning": "en"}))
    windows = CaptionWindows(None, MIC, lambda: [AREA], keys=Keys(), learner=tools)
    tools.changed.connect(windows.learning_changed)
    windows.set_captioned([("app", APP)])
    shown = windows.windows["app"]
    at_one_moment(shown)
    for update in finished_updates(6):
        windows.apply(update)
    said = replace(
        finished_updates(1, start=6)[0],
        clauses=(Clause(LINE),),
        language=Language("ja"),
    )
    windows.apply(said)
    shown.set_spoken_language(None)
    shown.setGeometry(480, 600, 960, 360)
    qapp.processEvents()
    shown.canvas.repaint()
    shared = card(windows)
    shared.model.offer = LearningOffer(settings)
    found = English(windows, settings, tools, tmp_path / "data", [])
    tried: set[str] = set()

    def open_added() -> None:
        # what `main`'s `open_added` does for a pack language, a turn later
        languages = settings.value.learning_languages
        for code in packs_beside(languages, tools.basic):
            if code not in tried:
                tried.add(code)
                other, store = main.pack_learner_tools(code, found.data, tools.basic)
                tools.learn_beside(other)
                found.opened.append(store)
                other.changed.emit("")

    settings.changed.connect(lambda: QTimer.singleShot(0, open_added))
    yield found
    windows.close()
    for store in found.opened:
        store.close()


def pin(english: English, word: str) -> LookupCard:
    shown = window(english.windows)
    _, point = find(shown, word)
    click(shown, point)
    shared = card(english.windows)
    assert shared.pinned and shared.model.word == word
    return shared


def hits(shared: LookupCard) -> list[str]:
    return [hit for _, hit in shared._hits]


def press(shared: LookupCard, hit: str) -> None:
    """A click on the card's drawn button `hit`."""
    rect = next(rect for rect, name in shared._hits if name == hit)
    mouse(shared, "press", rect.center())
    mouse(shared, "release", rect.center())


def settle(qapp: QApplication) -> None:
    """The event loop's turns: the settings' change, then the opening."""
    for _ in range(5):
        qapp.processEvents()


def texts(shared: LookupCard) -> list[str]:
    return [block.layout.text() for block in shared._painted.blocks]


def kept(english: English, entry_id: str) -> bool:
    """Whether the Japanese learning store keeps this word after reopening."""
    for store in english.opened:
        store.close()
    english.opened.clear()
    tools, store = main.pack_learner_tools("ja", english.data, english.tools.basic)
    english.opened.append(store)
    saved = tools.vocabulary.saved_word(EntryId(entry_id))
    return saved is not None


def test_the_first_word_a_japanese_learner_pins_can_be_saved(
    english: English,
) -> None:
    shared = pin(english, "勉強")
    assert "save" in hits(shared)
    assert "deck" not in hits(shared) and "known" not in hits(shared)
    # a lookup alone keeps nothing (DECISIONS #65)
    assert english.settings.value.learning_languages.all == ("en",)


def test_the_first_save_adds_the_language_once_and_keeps_the_word(
    english: English, qapp: QApplication
) -> None:
    shared = pin(english, "勉強")
    press(shared, "save")
    settle(qapp)
    assert english.settings.value.learning_languages.all.count("ja") == 1
    assert texts(shared).count(ADDED) == 1
    assert "ja" in english.tools.also  # its learning data opened
    # a second Japanese word, Japanese learned now: Save is still one action
    shared = pin(english, "日本語")
    assert "known" in hits(shared)  # every action, once learned
    press(shared, "save")
    settle(qapp)
    assert english.settings.value.learning_languages.all.count("ja") == 1
    assert ADDED not in texts(shared)
    assert kept(english, "ja:benkyou")
    assert kept(english, "ja:nihongo")


def test_save_still_works_after_not_now(english: English, qapp: QApplication) -> None:
    shared = pin(english, "勉強")
    press(shared, "not_now")
    assert "learn_too" not in hits(shared)  # Not now stops the question...
    press(shared, "save")  # ...never the Save
    settle(qapp)
    assert "ja" in english.settings.value.learning_languages.all
    assert kept(english, "ja:benkyou")


class CountedOffer(LearningOffer):
    """Production `LearningOffer`, counting its "learn it too" calls."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.learned_too: list[str] = []

    def learn_too(self, code: str) -> None:
        self.learned_too.append(code)
        super().learn_too(code)


def test_a_save_survives_closing_the_card_before_the_language_opens(
    english: English, qapp: QApplication
) -> None:
    shared = pin(english, "勉強")
    press(shared, "save")
    press(shared, "close")  # before the event loop turns: Japanese isn't open
    assert not shared.model.showing and "ja" not in english.tools.also
    settle(qapp)
    assert "ja" in english.tools.also  # its learning data opened, card closed
    assert kept(english, "ja:benkyou")


def test_learn_it_too_then_save_adds_the_language_once(
    english: English, qapp: QApplication
) -> None:
    shared = pin(english, "勉強")
    offer = CountedOffer(english.settings)
    shared.model.offer = offer
    press(shared, "learn_too")
    assert "save" in hits(shared)  # Japanese not open yet: the pack's Save
    press(shared, "save")
    settle(qapp)
    assert offer.learned_too == ["ja"]
    assert english.settings.value.learning_languages.all.count("ja") == 1
    assert kept(english, "ja:benkyou")


def test_the_question_no_longer_says_too(english: English) -> None:
    shared = pin(english, "勉強")
    assert "Learning Japanese?" in texts(shared)
    assert "Learning Japanese too?" not in texts(shared)
