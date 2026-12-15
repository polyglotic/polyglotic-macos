"""Romanization above Korean and Latin letters above Hindi (polyglotic-hq
511): each its own switch in Settings > Readings, drawn over what was said
and over a translation, by rule - no dictionary, so for any learner who
turns them on. Offscreen, made-up captions."""

from PySide6.QtWidgets import QApplication
from tests.ui.fakes import chinese_tools
from tests.ui_next.reading_window import readings, window
from tests.window_sweep import kept_widgets
from tools.recorded_captions import clause, finished

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import JapaneseReading, RowKind
from polyglotic_desktop.main import caption_look, look_settings
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView

KO, HI, EN = Language("ko"), Language("hi"), Language("en")
LINES = CaptionLook(reading_lines=("hi", "ko"))


def test_korean_romanized_over_what_was_said(qapp: QApplication) -> None:
    shown = window(chinese_tools(), LINES)
    for n in range(3):
        shown.view.apply(
            finished(f"k{n}", clause("한국어 국물", "Korean soup"), language=KO)
        )
    shown.apply_changed(new_caption=True)
    assert readings(shown, RowKind.ORIGINAL)[:2] == ["hangugeo", "gungmul"]


def test_hindi_over_a_translation_into_hindi(qapp: QApplication) -> None:
    shown = window(chinese_tools(), LINES, translate_into=HI)
    for n in range(3):
        shown.view.apply(
            finished(f"e{n}", clause("The room", "कमरा", into=HI), language=EN)
        )
    shown.apply_changed(new_caption=True)
    assert readings(shown, RowKind.TRANSLATION)[:1] == ["kamrā"]


def test_off_by_default_each_its_own_switch(qapp: QApplication) -> None:
    # Korean and Hindi start off; Japanese kana and romaji are independent.
    assert not CaptionLook().reading_lines
    assert CaptionLook().japanese_reading is JapaneseReading.BOTH
    view = LookView(CaptionLook())
    panel = ReadingLinesPanel(view, notes=True)
    kept_widgets.append(panel)
    panel.korean.click()
    panel.hindi.click()
    assert view.value.reading_lines == ("hi", "ko")
    stored = AppSettings.from_stored(look_settings(view.value)).to_stored()
    assert caption_look(AppSettings.from_stored(stored)).reading_lines == (
        "hi",
        "ja",
        "ko",
    )
