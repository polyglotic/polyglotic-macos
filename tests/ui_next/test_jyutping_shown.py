"""Jyutping above Cantonese (polyglotic-hq 450, decision 0160; the user,
2026-11-17: "a script assistance similar level to english phonology / zhu
yin / pinyin"): its own switch in Settings > Look's Readings, drawn over
what was said in Cantonese and over a translation into Cantonese, from the
Cantonese pack once it's here, learned or not (1010) - with pinyin's size, words and
colour. Offscreen, made-up captions and a made-up pack."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.test_cantonese_cards import tools_with
from tests.ui_next.made_up import EN
from tests.ui_next.reading_window import readings, window
from tests.window_sweep import kept_widgets
from tools.recorded_captions import clause, finished

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    ReadingSystem,
    RowKind,
)
from polyglotic_desktop.main import caption_look, look_settings
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next import reading_lines
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView

YUE = Language("yue")
JYUTPING = CaptionLook(reading_lines=("yue",))


@pytest.fixture
def learner(qapp: QApplication, tmp_path: Path) -> Iterator[LearningTools]:
    """English main; Chinese and Cantonese learned, Cantonese's pack here."""
    yield from tools_with(tmp_path, ("zh", "yue"))


@pytest.fixture
def looker(qapp: QApplication, tmp_path: Path) -> Iterator[LearningTools]:
    """Cantonese's pack here, but only Chinese learned."""
    yield from tools_with(tmp_path, ("zh",))


def said_in_cantonese(shown: CaptionWindow) -> None:
    for n in range(3):
        shown.view.apply(
            finished(f"y{n}", clause("佢哋而家係", "They are now"), language=YUE)
        )
    shown.apply_changed(new_caption=True)


def test_jyutping_over_what_was_said_in_cantonese(learner: LearningTools) -> None:
    shown = window(learner, JYUTPING)
    said_in_cantonese(shown)
    found = readings(shown, RowKind.ORIGINAL)
    # a syllable a character, by the pack's words, tones raised
    assert found[:5] == ["keoi⁵", "dei⁶", "ji⁴", "gaa¹", "hai⁶"], found


def test_zhuyin_is_chinese_only(learner: LearningTools) -> None:
    """Zhuyin is how Chinese is read in Taiwan: Cantonese stays Jyutping."""
    shown = window(learner, replace(JYUTPING, reading_system=ReadingSystem.ZHUYIN))
    said_in_cantonese(shown)
    assert readings(shown, RowKind.ORIGINAL)[:2] == ["keoi⁵", "dei⁶"]


def test_jyutping_over_a_translation_into_cantonese(learner: LearningTools) -> None:
    shown = window(learner, JYUTPING, translate_into=YUE)
    for n in range(3):
        shown.view.apply(
            finished(f"e{n}", clause("They are", "佢哋係", into=YUE), language=EN)
        )
    shown.apply_changed(new_caption=True)
    assert readings(shown, RowKind.TRANSLATION)[:3] == ["keoi⁵", "dei⁶", "hai⁶"]


def test_the_pack_alone_reads_cantonese_not_learned(looker: LearningTools) -> None:
    """Cantonese not learned, its pack here (a lookup only): its line
    still has its Jyutping (polyglotic-hq 1010: a line detected as
    Cantonese mid-stream showed none). Until then the pack alone read
    nothing."""
    assert reading_lines.reader(looker, "yue") is not None
    shown = window(looker, JYUTPING)
    said_in_cantonese(shown)
    assert readings(shown, RowKind.ORIGINAL)[:2] == ["keoi⁵", "dei⁶"]


def test_each_language_has_its_own_switch_and_the_rest_are_shared(
    qapp: QApplication,
) -> None:
    view = LookView(CaptionLook())
    panel = ReadingLinesPanel(view, notes=True)
    kept_widgets.append(panel)
    # Japanese is on by default (Both, polyglotic-hq 1010); the shared size,
    # place and colour are fixed since their rows went (decision 0306)
    assert panel.japanese.value() is JapaneseReading.BOTH
    panel.cantonese.click()
    assert view.value.reading_lines == ("yue",)
    # pinyin's or zhuyin isn't its
    assert not panel.reading_system.isEnabled()
    panel.chinese.click()
    assert view.value.reading_lines == ("yue", "zh")
    assert panel.reading_system.isEnabled()
    panel.japanese.choose(JapaneseReading.OFF)
    assert view.value.reading_lines == ("yue", "zh")


def test_the_switch_is_saved() -> None:
    stored = AppSettings.from_stored(look_settings(JYUTPING)).to_stored()
    assert caption_look(AppSettings.from_stored(stored)).reading_lines == ("ja", "yue")
