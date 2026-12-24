"""No item on a caption window's strip covers another, nor does the notice line - the
word hint - at any width. The window can't be made narrower than its strip's items
need side by side."""

import pytest
from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication, QMenu, QToolButton, QWidget
from tests.ui_next.test_caption_window import window_of

from polyglotic_desktop.ui_next.caption.view_menu import menu_style
from polyglotic_desktop.ui_next.caption_window import (
    MIN_PANEL,
    CaptionWindow,
    least_size,
    word_hint,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import CAPTION_TASKBAR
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


def on_window(window: CaptionWindow, widget: QWidget) -> QRect:
    return QRect(widget.mapTo(window, widget.rect().topLeft()), widget.size())


def strip_items(window: CaptionWindow) -> list[QWidget]:
    items: list[QWidget] = [
        window.tag,
        window.record_button,
        window.chip,
        window.mic_button,
        window._band.overflow_button,
        window.local_view.button,
    ]
    items += list(window.buttons.values())
    return [item for item in items if not item.isHidden()]


@pytest.mark.parametrize("app_size", ["smaller", "normal", "largest"])
def test_nothing_on_the_strip_covers_anything_else(
    qapp: QApplication, app_size: str
) -> None:
    style.use_app_text_size(app_size)
    window = window_of(qapp, captions=0)
    try:
        window.set_reporting(True)
        window.set_show_mic(True)
        window.set_hint(word_hint())
        window.hovered = True
        window._show_band(True)
        least = window._minimum().width
        for width in range(least, 1301):
            window.resize(width, 300)
            assert window.notice.isVisible()
            items = strip_items(window)
            places = [on_window(window, item) for item in items]
            for i, (item, place) in enumerate(zip(items, places, strict=True)):
                assert window.band.geometry().contains(place), (width, item)
                if item is not window.tag:  # the label is what shortens
                    assert item.width() >= item.sizeHint().width(), (width, item)
                for other, there in zip(items[i + 1 :], places[i + 1 :], strict=True):
                    assert not place.intersects(there), (width, item, other)
            notice = window.notice.geometry()
            for item, place in zip(items, places, strict=True):
                assert not notice.intersects(place), (width, item)
    finally:
        window.close()
        window.deleteLater()


def test_the_language_icon_counts_in_the_minimum_at_any_label_width(
    qapp: QApplication,
) -> None:
    style.use_app_text_size("normal")
    window = window_of(qapp)
    try:
        least = least_size(MIN_PANEL).width
        assert window._minimum().width == max(least, window.strip_least())
        window.hovered = True
        window._show_band(True)
        icon_least = _icon_least(window)
        window.resize(icon_least, 300)
        assert window.chip.isVisible()
        assert not window.chip.icon().isNull()
        assert window._band.overflow_button.isHidden()
        window.resize(icon_least - 1, 300)
        assert window.chip.isHidden()
    finally:
        window.close()
        window.deleteLater()


def test_narrow_caption_window_folds_secondary_controls_into_overflow_menu(
    qapp: QApplication,
) -> None:
    """CaptionWindow shrinks to 220 px at 100% scale, folding secondary controls
    into a themed overflow menu where every folded action remains triggerable,
    and widening restores all icons."""
    style.use_text_scale(1.0)
    style.use_app_text_size("smaller")
    window = window_of(qapp, recording_available=True)
    try:
        window.set_reporting(True)
        window.set_show_mic(True)
        window.show()
        window.hovered = True
        window._show_band(True)
        overflow = window.band.findChild(QToolButton, "caption_window.band.more")
        assert overflow is not None

        # Normal width shows all controls and keeps overflow hidden.
        window.resize(900, 180)
        qapp.processEvents()
        assert overflow.isHidden()
        assert window.local_view.button.isVisible()
        assert window.mic_button.isVisible()
        assert window.record_button.isVisible()
        assert window.buttons["transcript"].isVisible()
        assert window.buttons["saved_sentences"].isVisible()
        assert window.buttons["lock"].isVisible()
        assert window.buttons["report"].isVisible()

        # Shrink all the way down to MIN_PANEL.width (220 px at 100% scale).
        assert MIN_PANEL.width == 220
        assert window._minimum().width == 220
        window.resize(MIN_PANEL.width, MIN_PANEL.height)
        qapp.processEvents()
        assert window.width() == 220
        assert window.band.minimumSizeHint().width() <= window.band.width()
        assert overflow.isVisible()
        assert window.buttons["settings"].isVisible()
        assert window.buttons["stop"].isVisible()

        # Open overflow menu and verify theme styling + every folded action.
        overflow.click()
        qapp.processEvents()
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        assert menu.styleSheet() == menu_style(window.look.background)
        by_name = {a.objectName(): a for a in menu.actions()}
        expected_folded = {
            f"caption_window.band.more.{name}" for name in window._band._folded
        }
        assert expected_folded
        assert set(by_name) == expected_folded
        if CAPTION_TASKBAR:
            assert "caption_window.band.more.minimise" in by_name

        # Trigger folded actions through the overflow menu.
        reported: list[bool] = []
        window.report_wanted.connect(lambda: reported.append(True))
        if "caption_window.band.more.report" in by_name:
            by_name["caption_window.band.more.report"].trigger()
            assert reported == [True]
        window._band.dismiss_overflow()

        if "caption_window.band.more.mic" in by_name:
            before_mic = window.choices.show_mic
            overflow.click()
            qapp.processEvents()
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            next(
                a
                for a in menu.actions()
                if a.objectName() == "caption_window.band.more.mic"
            ).trigger()
            qapp.processEvents()
            assert window.choices.show_mic is not before_mic
            window.set_show_mic(before_mic)

        if "caption_window.band.more.view" in by_name:
            overflow.click()
            qapp.processEvents()
            menu = QApplication.activePopupWidget()
            assert isinstance(menu, QMenu)
            next(
                a
                for a in menu.actions()
                if a.objectName() == "caption_window.band.more.view"
            ).trigger()
            qapp.processEvents()
            assert window.local_view.opened
            window.local_view.dismiss()

        # Widening back hides overflow and restores every secondary icon.
        window.resize(900, 180)
        qapp.processEvents()
        assert overflow.isHidden()
        assert not window._band._folded
        assert window.local_view.button.isVisible()
        assert window.mic_button.isVisible()
        assert window.record_button.isVisible()
        assert window.buttons["transcript"].isVisible()
        assert window.buttons["saved_sentences"].isVisible()
        assert window.buttons["lock"].isVisible()
        assert window.buttons["report"].isVisible()
    finally:
        window._band.dismiss_overflow()
        window.local_view.dismiss()
        window.close()
        window.deleteLater()
        style.use_app_text_size("normal")
