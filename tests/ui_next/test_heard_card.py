"""Progress page live checks and duration formatting."""

from collections.abc import Mapping

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from tests.learning.fakes import Clock
from tests.lexicon.sample import chinese_sample, english_sample
from tests.ui.fakes import FakeAppList, MemorySettingsStore, tools_for
from tests.ui_next.test_words_floor_rows import settled

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.shared import Level, WordStatus
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.kit.languages import duration


@pytest.fixture
def tools() -> LearningTools:
    zh = ChineseDictionary(chinese_sample())
    tools = tools_for(zh, "hsk-2025")
    tools.vocabulary.set_level(Level("hsk-2025", 6))
    return tools


def test_listening_in_hours_and_minutes() -> None:
    assert duration(0) == "0 min"
    assert duration(59) == "0 min"
    assert duration(52 * 60 + 30) == "52 min"
    assert duration(3 * 3600) == "3 h"
    assert duration(12 * 3600 + 40 * 60 + 59) == "12 h 40 min"
    assert duration(1234 * 3600) == "1,234 h"


def test_the_bands_sizes_are_read_once_per_scheme(tools: LearningTools) -> None:
    asked: list[str] = []
    dictionary = tools.dictionary
    original = dictionary.words_at_levels

    def counting(scheme_id: str) -> Mapping[int, int]:
        asked.append(scheme_id)
        return original(scheme_id)

    dictionary.words_at_levels = counting  # type: ignore[method-assign]
    tools.band_sizes()
    tools.band_sizes()
    assert asked == ["hsk-2025"]
    tools.vocabulary.set_level(Level("hsk-2021", 3))
    tools.band_sizes()
    assert asked == ["hsk-2025", "hsk-2021"]


def _visible_texts(widget: QWidget) -> list[str]:
    return [line.text() for line in widget.findChildren(QLabel) if line.isVisible()]


@pytest.mark.parametrize("captions", [1, 100])
def test_progress_shows_each_measure_once(
    qapp: QApplication, tools: LearningTools, captions: int
) -> None:
    from polyglotic_desktop import main
    from polyglotic_desktop.ui.app import DesktopApp

    english = tools_for(EnglishDictionary(english_sample()), "en-frequency")
    tools.learn_beside(english)
    english.vocabulary.caption_finished("e", english.words_in("she"), False)
    vocabulary = tools.vocabulary
    for word in ("研究", "生命"):
        vocabulary.set_status(tools.lookup(word)[0].entry_id, WordStatus.KNOWN)
    vocabulary.set_status(tools.lookup("电脑")[0].entry_id, WordStatus.NEW)
    if captions == 100:
        # Different totals make a swapped or missing period observable.
        clock = vocabulary._clock
        assert isinstance(clock, Clock)
        for minutes in (15, 60):
            clock.advance(days=8)
            vocabulary.listened("video")
            for _ in range(minutes):
                clock.advance(minutes=1)
                vocabulary.listened("video")
    for n in range(captions):
        vocabulary.caption_finished(str(n), tools.words_in("研究生命电脑"), False)

    store = MemorySettingsStore({"learning": "zh", "history_enabled": False})
    desktop = DesktopApp(store, tools, FakeAppList())
    interface = main.new_interface(desktop, store, tools, per_app=True)
    try:
        hub = interface.hub
        hub.show(picker=False)
        page = hub.progress
        assert page is not None
        left = Qt.MouseButton.LeftButton
        QTest.mouseClick(hub.window.nav_buttons["progress"], left)
        assert page.isVisible()
        assert page.level_card.isVisible() and "HSK" in page.level.text()
        assert page.exposure_body is not None and page.exposure_body.isVisible()
        for opening in ("first", "warm"):
            if opening == "warm":
                QTest.mouseClick(hub.window.nav_buttons["words"], left)
                assert "WORDS MET" not in _visible_texts(hub.window.pages["words"])
                QTest.mouseClick(hub.window.nav_buttons["progress"], left)
            assert page.exposure._unique_value.text() == "4"
            assert page.language_filter.isVisible()

        assert page.change_level.accessibleName() == "Change your level"
        QTest.mouseClick(page.change_level, left)
        settled(hub.learning.isVisible)
        assert hub.window.stack.currentWidget() is hub.learning
        card = next(c for c in hub.learning.cards if c.code == "zh")
        assert card.levels is not None
        card.levels.close()
    finally:
        interface.close()
        desktop.close()
