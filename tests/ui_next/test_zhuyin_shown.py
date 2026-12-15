"""Zhuyin as a reading choice (polyglotic-hq 395): "Readings above Chinese:
Pinyin / Zhuyin" in Settings > Look's Pinyin group, saved; drawn over what
was said in Chinese and over translations into Chinese, like pinyin.
Offscreen, made-up captions and the sample CC-CEDICT."""

from dataclasses import replace

from PySide6.QtWidgets import QApplication
from tests.ui.fakes import chinese_tools
from tests.ui_next.made_up import EN, ZH, finished_updates
from tests.ui_next.reading_window import readings, window
from tests.window_sweep import kept_widgets
from tools.recorded_captions import clause, finished

from polyglotic_desktop.core.listening.display import ReadingSystem, RowKind
from polyglotic_desktop.main import caption_look, look_settings
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView

ZHUYIN = CaptionLook(reading_lines=("zh",), reading_system=ReadingSystem.ZHUYIN)
BOPOMOFO = range(0x3105, 0x3130)


def zhuyin_only(texts: list[str]) -> bool:
    return bool(texts) and all(
        any(ord(c) in BOPOMOFO for c in text) and text.isascii() is False
        for text in texts
    )


def test_zhuyin_over_what_was_said(qapp: QApplication) -> None:
    shown = window(chinese_tools(), ZHUYIN)
    for update in finished_updates(6):
        shown.view.apply(update)
    shown.apply_changed(new_caption=True)
    found = readings(shown, RowKind.ORIGINAL)
    assert zhuyin_only(found), found
    assert "ㄧㄡˊ" in found  # 游 of 游戏


def test_zhuyin_over_a_translation_into_chinese(qapp: QApplication) -> None:
    shown = window(chinese_tools(), ZHUYIN, translate_into=ZH)
    for n in range(3):
        shown.view.apply(
            finished(f"e{n}", clause("I play games", "我打游戏", into=ZH), language=EN)
        )
    shown.apply_changed(new_caption=True)
    found = readings(shown, RowKind.TRANSLATION)
    assert zhuyin_only(found), found


def test_back_to_pinyin(qapp: QApplication) -> None:
    shown = window(chinese_tools(), ZHUYIN)
    for update in finished_updates(4):
        shown.view.apply(update)
    shown.apply_changed(new_caption=True)
    assert zhuyin_only(readings(shown, RowKind.ORIGINAL))
    shown.set_look(replace(ZHUYIN, reading_system=ReadingSystem.PINYIN))
    found = readings(shown, RowKind.ORIGINAL)
    assert found and not any(ord(c) in BOPOMOFO for t in found for c in t)


def test_the_choice_is_saved_and_pinyin_until_chosen() -> None:
    assert caption_look(AppSettings()).reading_system is ReadingSystem.PINYIN
    stored = AppSettings.from_stored(look_settings(ZHUYIN)).to_stored()
    assert caption_look(AppSettings.from_stored(stored)).reading_system is (
        ReadingSystem.ZHUYIN
    )
    wrong = AppSettings.from_stored({"reading_system": "cangjie"})
    assert wrong.reading_system == "pinyin"


def test_the_pinyin_group_offers_zhuyin(qapp: QApplication) -> None:
    view = LookView(CaptionLook(reading_lines=("zh",)))
    panel = ReadingLinesPanel(view, notes=True)
    kept_widgets.append(panel)
    panel.reading_system.changed.emit(ReadingSystem.ZHUYIN.value)
    assert view.value.reading_system is ReadingSystem.ZHUYIN
    view.set_reading_line("zh", False)
    assert not panel.reading_system.isEnabled()
