"""What is left of the presets in the caption windows (polyglotic-hq 556,
decision 0264; the presets went in 0.2.0, DECISIONS #325): the Word links
button (731); Video's subtitles along the bottom of the screen, sized from
the screen, and back where the learner put it; the original only in every
window, each window's language kept and given back."""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QPushButton
from tests.ui_next.colour_palettes import BY_KEY
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import (
    CaptionWindows,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    STORED_KEY,
    CaptionLook,
    TextEdge,
)
from polyglotic_desktop.ui_next.views.placement import Rect

FULL_HD = Rect(0, 0, 1920, 1040)
QHD = Rect(0, 0, 2560, 1400)


class Store:
    def __init__(self, values: dict[str, object]) -> None:
        self.values = values

    def load(self) -> dict[str, object]:
        return dict(self.values)

    def save(self, values: object) -> None:
        assert isinstance(values, dict)
        self.values = dict(values)


@pytest.fixture
def store() -> Store:
    return Store({"targets": ["en"]})


@pytest.fixture
def windows(qapp: QApplication, store: Store) -> Iterator[CaptionWindows]:
    found = CaptionWindows(store, MIC, lambda: [FULL_HD])
    yield found
    found.close()


def opened(windows: CaptionWindows, qapp: QApplication) -> CaptionWindow:
    windows.set_captioned([("Video Player.exe", APP)])
    window = windows.windows["Video Player.exe"]
    window.show()
    qapp.processEvents()
    return window


def test_the_bar_has_the_word_links_button(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    window = opened(windows, qapp)
    window._show_band(True)
    assert window.buttons["links"].isVisible()
    for gone in ("quiet", "fill", "aligned"):
        assert gone not in window.buttons


def test_an_explicit_look_sets_both_windows_opacity(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    windows.set_captioned([("Video Player.exe", APP), ("Microphone", MIC)])
    first, second = windows.windows.values()
    windows._set_opacity(first, 0.42)
    windows._set_opacity(second, 0.79)

    windows.set_look(replace(windows.look, opacity=0.93))

    assert (first.look.opacity, second.look.opacity) == (0.93, 0.93)
    assert (first.choices.opacity, second.choices.opacity) == (0.93, 0.93)


def test_video_look_removes_both_windows_boxes(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    windows.set_captioned([("Video Player.exe", APP), ("Microphone", MIC)])
    windows.set_look(CaptionLook(opacity=0.0, edge=TextEdge.OUTLINE))

    assert all(window.look.opacity == 0.0 for window in windows.windows.values())
    assert all(window.choices.opacity == 0.0 for window in windows.windows.values())


@pytest.mark.parametrize("preset_key", ["paper", "classic"])
def test_cog_uses_full_opacity_range_and_outlines_text(
    windows: CaptionWindows, qapp: QApplication, preset_key: str
) -> None:
    window = opened(windows, qapp)
    preset = BY_KEY[preset_key]
    look = replace(
        windows.look,
        background=preset.background,
        original=preset.original,
        translation=preset.translation,
        opacity=preset.opacity,
        edge=TextEdge.NONE,
    )
    windows.set_look(look)
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    slider = popover.opacity_slider
    assert (slider.minimum(), slider.maximum()) == (0, 100)
    for percent in (0, 1, 33, 65, 100):
        slider.setValue(percent)
        assert window.choices.opacity == window.look.opacity == percent / 100
        assert f"{percent}%" in popover.opacity_label.text()
        if percent in (0, 100):
            panel = QImage(window.size(), QImage.Format.Format_ARGB32_Premultiplied)
            panel.fill(0)
            with QPainter(panel) as painter:
                window.canvas._panel(painter, 0, panel.height())
            alpha = panel.pixelColor(20, 60).alpha()
            assert alpha in (0, 1) if percent == 0 else alpha == 255
            assert window.canvas.ink.edge is (
                TextEdge.OUTLINE if percent == 0 else TextEdge.NONE
            )
            assert window.look.edge is TextEdge.NONE


def test_cog_pace_is_a_plain_switch_and_reopens_saved(
    windows: CaptionWindows, store: Store, qapp: QApplication
) -> None:
    window = opened(windows, qapp)
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    assert "show_pace" not in popover.rows
    assert not hasattr(popover, "pace_switch")
    assert popover.findChild(QPushButton, "settings_popover.pace_undo") is None
    assert not window.choices.show_pace
    assert window.findChild(QPushButton, "caption_window.pace") is None
    windows.save_now()
    restored = CaptionWindows(store, MIC, lambda: [FULL_HD])
    try:
        reopened = opened(restored, qapp)
        assert not reopened.choices.show_pace
        assert reopened.findChild(QPushButton, "caption_window.pace") is None
    finally:
        restored.close()


def test_cog_omits_caption_info_switch_preserves_raw_choice_and_action_divider(
    store: Store, qapp: QApplication
) -> None:
    from polyglotic_desktop.ui_next.settings_popover import (
        COLUMN_ROWS,
        LANGUAGE_ROWS,
        ROWS,
        WINDOW_ROWS,
        SettingsPopover,
    )

    store.values = {
        "targets": ["en"],
        STORED_KEY: {
            "windows": {
                "Video Player.exe": {"show_caption_info": False},
                "Browser.exe": {"show_caption_info": "legacy"},
                "Music.exe": {"text_size": 1.1},
            }
        },
    }
    windows = CaptionWindows(store, MIC, lambda: [FULL_HD])
    try:
        window = opened(windows, qapp)
        window._show_band(True)
        window.toggle_settings()
        popover = window.popover
        assert popover is not None
        assert "show_caption_info" not in ROWS
        assert "show_caption_info" not in COLUMN_ROWS
        assert "show_caption_info" not in popover.rows
        assert not hasattr(popover, "caption_info_switch")

        # An unrelated, supported choice takes the ordinary controller/save route.
        window.set_text_size(1.2)

        divider = popover.actions_divider
        assert divider is not None and divider.isVisible() and divider.height() == 1
        assert (
            popover.rows["opacity"].geometry().bottom()
            < divider.geometry().top()
            <= divider.geometry().bottom()
            < popover.rows["transcript"].geometry().top()
        )

        windows.save_now()
        saved = store.values[STORED_KEY]
        assert isinstance(saved, dict)
        windows_saved = saved["windows"]
        assert isinstance(windows_saved, dict)
        assert windows_saved["Video Player.exe"]["show_caption_info"] is False
        assert windows_saved["Browser.exe"]["show_caption_info"] == "legacy"
        assert "show_caption_info" not in windows_saved["Music.exe"]
        assert windows_saved["Video Player.exe"]["text_size"] == 1.2
    finally:
        windows.close()

    restored = CaptionWindows(store, MIC, lambda: [FULL_HD])
    try:
        reopened = opened(restored, qapp)
        assert not reopened.view.lines
        restored.save_now()
        saved = store.values[STORED_KEY]
        assert isinstance(saved, dict)
        windows_saved = saved["windows"]
        assert isinstance(windows_saved, dict)
        assert windows_saved["Video Player.exe"]["show_caption_info"] is False
        assert windows_saved["Browser.exe"]["show_caption_info"] == "legacy"
        assert "show_caption_info" not in windows_saved["Music.exe"]
        assert windows_saved["Video Player.exe"]["text_size"] == 1.2
    finally:
        restored.close()

    # Column and joined-window popovers still separate settings from actions;
    # the language chip popover has no action rows and therefore no divider.
    windows = CaptionWindows(store, MIC, lambda: [FULL_HD])
    try:
        window = opened(windows, qapp)
        for row_set, expects_divider in ((COLUMN_ROWS, True), (LANGUAGE_ROWS, False)):
            extra = SettingsPopover(window, rows=row_set)
            try:
                assert (extra.actions_divider is not None) is expects_divider
            finally:
                extra.close()
        windows.set_captioned([("Video Player.exe", APP), ("Microphone", MIC)])
        joined = windows.joined_window
        assert joined is not None
        joined_popover = SettingsPopover(joined, rows=WINDOW_ROWS)
        try:
            assert joined_popover.actions_divider is not None
        finally:
            joined_popover.close()
    finally:
        windows.close()


def test_original_only_keeps_each_windows_language_and_gives_it_back(
    windows: CaptionWindows, qapp: QApplication, store: Store
) -> None:
    window = opened(windows, qapp)
    window.set_language("ja")
    windows.set_original_only(True)
    assert window.choices.translate_into == ORIGINAL_ONLY
    assert windows.targets()[APP] == ()  # the server isn't asked to translate
    windows.save_now()
    saved = store.values[STORED_KEY]
    assert isinstance(saved, dict) and saved["kept_languages"] == {
        "Video Player.exe": "ja"
    }
    windows.set_original_only(False)
    assert window.choices.translate_into == "ja"


def test_a_window_original_only_by_its_own_choice_stays_so(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    window = opened(windows, qapp)
    window.set_language(ORIGINAL_ONLY)  # the learner's own, before the preset
    windows.set_original_only(True)
    windows.set_original_only(False)
    assert window.choices.translate_into == ORIGINAL_ONLY


def test_a_language_picked_while_the_original_only_shows_asks_for_translations(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    window = opened(windows, qapp)
    windows.set_original_only(True)
    asked: list[bool] = []
    windows.translations_wanted.connect(lambda: asked.append(True))
    window.set_language("fr")
    assert asked == [True]


def test_cog_omits_long_lines_and_bar_tooltips_omit_timing_and_show_keys(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    from polyglotic_desktop.ui.settings import AppSettings
    from polyglotic_desktop.ui_next.os_words import hotkeys_here
    from polyglotic_desktop.ui_next.settings_popover import COLUMN_ROWS, ROWS

    window = opened(windows, qapp)
    window._show_band(True)
    window.toggle_settings()
    popover = window.popover
    assert popover is not None
    assert "long_lines" not in ROWS
    assert "long_lines" not in COLUMN_ROWS
    assert "long_lines" not in popover.rows
    assert not hasattr(popover, "long_lines")
    # Stored rollback field remains readable on AppSettings (RULES #28).
    assert AppSettings(long_lines="display_new_lines").long_lines == "display_new_lines"

    for name, action in window.controls.items():
        assert "timing" not in action.toolTip().lower(), (name, action.toolTip())
    for name, button in window.buttons.items():
        assert "timing" not in button.toolTip().lower(), (name, button.toolTip())
    assert hotkeys_here("Ctrl+Alt+L") in window.controls["lock"].toolTip()
    window.set_unlock_keys("Ctrl+Shift+K")
    assert hotkeys_here("Ctrl+Shift+K") in window.controls["lock"].toolTip()
