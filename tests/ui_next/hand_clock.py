"""A clock moved by hand and a mouse wheel turned by hand, for the caption
window's tests (moved here from the card stack's tests, which went with
Steady in 0.2.0: polyglotic-hq DECISIONS #325)."""

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QWidget


class Clock:
    """A window's `clock`: the time is `now`, moved by the test."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def wheel(window: QWidget, notches: int) -> None:
    """Turn the wheel `notches` notches over `window` (up is positive)."""
    window.wheelEvent(
        QWheelEvent(
            QPointF(100, 100),
            QPointF(100, 100),
            QPoint(),
            QPoint(0, 120 * notches),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
    )
