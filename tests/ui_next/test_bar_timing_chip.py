"""A caption window's bar: the language chip and the source's name at every width, the
gear menu and its folded rows, and the microphone status light. The preset and timing
chips went with the presets and every timing but Instant."""

from collections.abc import Iterator

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from tests.ui_next.test_caption_window import window_of
from tools.recorded_captions import MIC

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.caption_window import CaptionWindow, StripLabels
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.settings_popover import (
    BAR_ROWS,
    COLUMN_ROWS,
    KEYBOARD_BAR_ROWS,
    ROWS,
)
from polyglotic_desktop.ui_next.views import placement


def _icon_least(window: CaptionWindow) -> int:
    insets = window._panel_insets()
    return (
        window.tag.dot_width
        + window._band.buttons_width()
        + window._icon_chip_width
        + 2 * placement.CORNER_ZONE
        + insets.left
        + insets.right
    )


@pytest.fixture
def window(qapp: QApplication) -> Iterator[CaptionWindow]:
    style.use_app_text_size("normal")
    shown = window_of(qapp, captions=0)
    shown.resize(1000, 300)
    shown.hovered = True
    shown._show_band(True)
    qapp.processEvents()
    yield shown
    shown.close()
    shown.deleteLater()


def on_window(window: CaptionWindow, widget: QWidget) -> QRect:
    return QRect(widget.mapTo(window, widget.rect().topLeft()), widget.size())


def test_window_controls_show_literal_ampersands(window: CaptionWindow) -> None:
    window.set_labels({window.source: SourceLabel("Arts & News", "#4dd0e1")}, "You")
    assert window.controls["stop"].text() == "Stop captioning Arts && News"
    assert window.controls["stop"].toolTip() == "Stop captioning Arts & News"
    window.toggle_settings()
    assert window.popover is not None
    assert "Arts && News" in window.popover.app.text()


# -- a narrow bar ------------------------------------------------------------------------


@pytest.mark.windows_only
def test_labels_shorten_at_measured_widths_and_keep_all_icons_at_the_minimum(
    qapp: QApplication, window: CaptionWindow
) -> None:
    window.set_labels(
        {window.source: SourceLabel("Polyglotic Test Player", "#4dd0e1")}, "You"
    )
    assert window.strip_labels is StripLabels.FULL
    assert window.tag.width() == window.tag.sizeHint().width()
    least = window._minimum().width
    full_least = window._band.full_strip_least()
    states: dict[StripLabels, int] = {}
    for width in range(full_least, window.width() + 1):
        window.resize(width, 300)
        assert window.chip.isVisible()
        states.setdefault(window.strip_labels, width)
    assert list(states) == [StripLabels.ICONS, StripLabels.SHORT, StripLabels.FULL]
    assert states[StripLabels.ICONS] == full_least
    window.resize(states[StripLabels.FULL], 300)
    # the chip's full words only beside the source's whole name
    assert window.tag.width() >= whole_name(window)
    assert window.chip.text() == "Detect → English  ▾"
    window.resize(states[StripLabels.SHORT], 300)
    assert window.chip.text() == "→ EN  ▾"
    window.resize(full_least, 300)
    assert window.mic_button.isVisible()
    assert window.tag.dot_only
    assert window.strip_labels is StripLabels.ICONS
    window.resize(least, 300)
    assert window.band.minimumSizeHint().width() <= window.band.width()
    assert window.buttons["settings"].isVisible()
    assert window.buttons["stop"].isVisible()
    assert window._band.overflow_button.isVisible()
    assert window.tag.dot_only
    assert window.strip_labels is StripLabels.ICONS
    assert window._minimum().width == least
    qapp.processEvents()


def whole_name(window: CaptionWindow) -> int:
    """The room the source's dot and whole name take."""
    return window.tag.dot_width + window.tag.name_width


def test_the_source_s_whole_name_shows_at_the_default_width(
    qapp: QApplication, window: CaptionWindow
) -> None:
    """At a new window's width on a 1920 px screen, "Everything the PC plays" was cut
    to "Everything the P…" while the language chip kept "Detect → English". The
    source's name says what's captioned: when room does run out, the language chip
    steps down to its code first."""
    from polyglotic_desktop.ui_next.views import placement

    window.set_labels(
        {window.source: SourceLabel("Everything the PC plays", "#4dd0e1")}, "You"
    )
    width = placement.default_size(placement.Rect(0, 0, 1920, 1040)).width
    window.resize(width, 300)
    qapp.processEvents()
    assert window.tag.width() >= whole_name(window)

    for narrower in range(width - 1, window._minimum().width - 1, -1):
        window.resize(narrower, 300)
        if window.chip.text().startswith("→ EN"):
            break
    else:
        pytest.fail("the language chip did not step down before the minimum")
    assert window.chip.text() == "→ EN  ▾"
    assert window.tag.width() >= whole_name(window)


def test_the_source_s_name_gives_way_last(
    qapp: QApplication, window: CaptionWindow
) -> None:
    """Narrowing the window: the language chip steps down to its code while
    the source keeps its whole name; only then is the name cut, and then
    comes the icon."""
    window.set_labels(
        {window.source: SourceLabel("Polyglotic Test Player", "#4dd0e1")}, "You"
    )
    whole = whole_name(window)
    steps: list[tuple[str, bool]] = []
    for width in range(1400, window._minimum().width - 1, -1):
        window.resize(width, 300)
        language = "code" if window.chip.text().startswith("→ EN") else "words"
        if window.strip_labels is StripLabels.ICONS:
            language = "icon"
        step = (language, window.tag.width() >= whole)
        if not steps or steps[-1] != step:
            steps.append(step)
    assert steps[:3] == [("words", True), ("code", True), ("code", False)]
    assert steps[3:] and all(language == "icon" for language, _ in steps[3:])


def test_below_icon_minimum_the_gear_opens_the_folded_language_dropdown(
    qapp: QApplication, window: CaptionWindow
) -> None:
    least = _icon_least(window)
    window.resize(least, 300)
    assert window.chip.isVisible()
    window.resize(least - 1, 300)
    assert window.chip.isHidden()
    window.buttons["settings"].click()
    qapp.processEvents()
    gear = window.popover
    assert gear is not None
    assert [n for n in BAR_ROWS if gear.rows[n].isVisible()] == list(BAR_ROWS)
    row = gear.rows["bar_languages"]
    assert isinstance(row, QPushButton)
    assert row.text() == window.chip.accessibleName()
    row.click()
    opened = window.languages
    assert opened is not None
    assert opened.isVisible() and not gear.isVisible()
    assert opened._anchor == on_window(window, window.buttons["settings"]).translated(
        window.pos()
    )
    window.close_settings()


def focus(qapp: QApplication) -> QWidget:
    qapp.processEvents()
    focused = qapp.focusWidget()
    assert focused is not None
    return focused


@pytest.mark.parametrize("tier", ["full", "short", "icons", "overflow"])
def test_keyboard_reaches_and_changes_the_language_chip(
    qapp: QApplication, window: CaptionWindow, tier: str
) -> None:
    if tier == "overflow":
        window.resize(_icon_least(window) - 1, 300)
        assert window.chip.isHidden()
    else:
        for width in range(window.width(), window._minimum().width - 1, -1):
            window.resize(width, 300)
            if window.strip_labels == tier:
                break
        assert window.strip_labels == tier
    name = "Languages: Detect → English"
    assert window.chip.toolTip() == name
    assert window.chip.accessibleName() == name

    window.open_bar_controls()
    chooser = window.bar_controls
    assert chooser is not None
    assert focus(qapp) is chooser.rows[BAR_ROWS[0]]
    QTest.keyClick(focus(qapp), Qt.Key.Key_Return)
    qapp.processEvents()
    language_menu = window.languages
    assert language_menu is not None and language_menu.isActiveWindow()
    QTest.keyClick(focus(qapp), Qt.Key.Key_Tab)
    assert focus(qapp) is language_menu.language
    QTest.keyClick(focus(qapp), Qt.Key.Key_Return)
    QTest.keyClick(focus(qapp), Qt.Key.Key_Tab)
    assert focus(qapp) is language_menu.languages
    QTest.keyClick(focus(qapp), Qt.Key.Key_Home)
    QTest.keyClick(focus(qapp), Qt.Key.Key_Return)
    assert window.choices.target is None
    QTest.keyClick(focus(qapp), Qt.Key.Key_Escape)
    assert not window.keyboard_bar_open


# -- the gear menu -----------------------------------------------------------------------


def test_the_gear_menu_rows(qapp: QApplication, window: CaptionWindow) -> None:
    assert (
        "app",
        *BAR_ROWS,
        "text_size",
        "translation_size",
        "panel",
        "opacity",
        "on_top",
        "transcript",
        "join",
        "stop",
        "all_settings",
    ) == ROWS
    assert (
        "app",
        *BAR_ROWS,
        "text_size",
        "translation_size",
        "panel",
        "opacity",
        "transcript",
        "stop",
    ) == COLUMN_ROWS
    window.windows = 2  # Join windows shows with two or more
    window.buttons["settings"].click()
    qapp.processEvents()
    popover = window.popover
    assert popover is not None
    shown = [name for name in ROWS if popover.rows[name].isVisible()]
    # Captioning shows only for a window with apps to pick from; bar chips
    # (including bar_languages) show only when folded away at narrow widths.
    assert shown == [
        name for name in ROWS if name not in {"app", *BAR_ROWS}
    ] or shown == [name for name in ROWS if name not in {*BAR_ROWS}]
    assert "respeak" not in popover.rows
    assert "languages" not in popover.rows
    assert not popover.rows["bar_languages"].isVisible()
    for gone in (
        "long_lines",
        "show_mic",
        "timing",
        "said_colours",
        "translation_colours",
        "quiet_words",
        "copy_all",
    ):
        assert gone not in popover.rows
    popover.close()


def test_the_menus_languages_row_shows_only_when_bar_chip_is_folded(
    qapp: QApplication, window: CaptionWindow
) -> None:
    """Show the language row in the gear menu only when the band lacks space."""
    assert window.chip.isVisible()
    window.buttons["settings"].click()
    qapp.processEvents()
    popover = window.popover
    assert popover is not None
    assert "languages" not in popover.rows
    assert not popover.rows["bar_languages"].isVisible()
    popover.close()

    # Narrow until the language chip folds away
    window.resize(_icon_least(window) - 1, 300)
    qapp.processEvents()
    assert window.chip.isHidden()
    window.buttons["settings"].click()
    qapp.processEvents()
    popover = window.popover
    assert popover is not None
    assert popover.rows["bar_languages"].isVisible()
    bar_languages = popover.rows["bar_languages"]
    assert isinstance(bar_languages, QPushButton)
    bar_languages.click()
    qapp.processEvents()
    assert window.languages is not None and window.languages.isVisible()
    assert window.languages.rows["spoken"].isVisible()
    assert window.languages.rows["language"].isVisible()
    window.close_settings()


# -- bar own-speech switch ---------------------------------------------------------------


def test_bar_mic_toggles_own_speech_without_taking_focus(
    qapp: QApplication, window: CaptionWindow
) -> None:
    from PySide6.QtGui import QAccessible

    mic = window.mic_button
    assert mic.isVisible() and mic.isCheckable() and not mic.isChecked()
    assert mic.focusPolicy() == Qt.FocusPolicy.NoFocus
    assert window.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert mic.toolTip() == "Show my speech here: off"
    assert mic.accessibleName() == "Show my speech here"
    iface = QAccessible.queryAccessibleInterface(mic)
    assert iface.text(QAccessible.Text.Name) == "Show my speech here"
    assert iface.state().checkable and not iface.state().checked

    changed: list[bool] = []
    window.mic_changed.connect(lambda: changed.append(window.choices.show_mic))

    # Clicking turns own speech on and accepts live mic levels
    mic.click()
    assert window.choices.show_mic and mic.isChecked()
    assert changed == [True]
    assert mic.toolTip() == "Show my speech here: on"
    assert iface.state().checked
    window._popovers.set_mic_level(0.6)
    assert mic.level == 0.6
    mic.repaint()

    # Clicking again turns it off and clears the meter
    mic.click()
    assert not window.choices.show_mic and not mic.isChecked()
    assert changed == [True, False]
    assert mic.level is None
    assert mic.toolTip() == "Show my speech here: off"
    assert not iface.state().checked


def test_bar_mic_is_keyboard_accessible_through_bar_controls(
    qapp: QApplication, window: CaptionWindow
) -> None:
    window.open_bar_controls()
    chooser = window.bar_controls
    assert chooser is not None and "bar_mic" in chooser.rows
    for _ in range(KEYBOARD_BAR_ROWS.index("bar_mic")):
        QTest.keyClick(focus(qapp), Qt.Key.Key_Tab)
    row = chooser.rows["bar_mic"]
    assert focus(qapp) is row
    assert row.accessibleName() == "Show my speech here"
    QTest.keyClick(focus(qapp), Qt.Key.Key_Space)
    qapp.processEvents()
    assert window.choices.show_mic and window.mic_button.isChecked()
    QTest.keyClick(focus(qapp), Qt.Key.Key_Space)
    qapp.processEvents()
    assert not window.choices.show_mic and not window.mic_button.isChecked()
    window.close_settings()


def test_a_window_of_the_mic_has_no_bar_mic_switch(qapp: QApplication) -> None:
    mine = window_of(qapp)
    try:
        mine.source = MIC  # it captions the mic itself: own-speech switch hidden
        mine._fit_band()
        qapp.processEvents()
        assert not mine.mic_offered() and mine.mic_button.isHidden()
    finally:
        mine.close()
