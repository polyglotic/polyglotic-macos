"""New captions repaint only their own row."""

from unittest.mock import patch

from PySide6.QtCore import QRect
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_caption_window import window_of
from tools.scene_replay.rulebook import breaks, pins

from polyglotic_desktop.ui_next.caption_window import CaptionWindow


def _newness_window(qapp: QApplication) -> tuple[CaptionWindow, QRect]:
    window = window_of(qapp, captions=2)
    key = window.view.lines[-1].key
    area = QRect(4, 5, 60, 20)
    window.frames._arrived = {key: 0.0}
    window.frames._newness_drawn = ()
    return window, area


@pins("pacing.newness-repaints-only-its-row")
def test_newness_repaints_only_the_changed_row(qapp: QApplication) -> None:
    window, area = _newness_window(qapp)
    try:
        with (
            patch.object(window.canvas._layout, "line_area", return_value=area),
            patch.object(window.canvas, "update") as update,
        ):
            window.frames._newness(1.0)
            update.assert_called_once_with(area)
    finally:
        window.close()


@breaks("pacing.newness-repaints-only-its-row")
def test_a_whole_canvas_newness_repaint_is_seen(qapp: QApplication) -> None:
    window, _area = _newness_window(qapp)
    try:
        with (
            patch.object(window.canvas._layout, "line_area", return_value=None),
            patch.object(window.canvas, "update") as update,
        ):
            window.frames._newness(1.0)
            update.assert_called_once_with()
    finally:
        window.close()
