"""Ask for caption language choices inside each new window.

The settings popover applies choices immediately. Until the learner
chooses "Use as my default", each new window asks again. Saved windows
that predate this preference count as configured. The language chip can
restore the prompt.

Keep the prompt in its column when windows join or separate. When it
would cover the resize edges, show it above or below the window.

Captions continue while the prompt is open. The next caption closes it
unless the pointer is over it or a list is open. Never take focus or
treat a click or Esc in another app as an answer.
"""

from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QRect, Qt, Signal
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.settings_popover import (
    SettingsPopover,
)
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow

ROWS = ("set_up_head", "spoken", "language", "second", "set_up_mic", "set_up_foot")
"""Its rows, top to bottom: the popover's three language rows and my
speech between a heading and the foot."""
WIDTH = 440
"""At 100 % text size: wider than the popover, so a row's words and its
choice sit on one line."""
MARGIN = 12
"""Pixels between it and its window's sides, at least."""
ACCENT_TEXT = "#0b0e14"


def _tr(text: str) -> str:
    return QApplication.translate("CaptionSetUp", text)


class CaptionSetUp(SettingsPopover):
    """The first window's set-up: its language rows, Start captions."""

    done = Signal()
    """Start captions: the answers stand (or a caption came: the window
    closes it the same way)."""

    def __init__(self, window: "CaptionWindow") -> None:
        super().__init__(window, None, ROWS)
        self.setObjectName("caption_set_up")
        self.width_at_100 = WIDTH
        self.setFixedWidth(style.px(WIDTH))
        spoken = self.rows["spoken"].layout()
        assert isinstance(spoken, QVBoxLayout)
        spoken.insertWidget(
            1,
            self._note(
                _tr("Detect finds the language each time someone speaks."),
                self.rows["spoken"],
            ),
        )
        # its choice at the right of its words, as the other two rows'
        second = self.rows["second"].layout()
        assert isinstance(second, QVBoxLayout)
        second.removeWidget(self.second_title)
        second.removeItem(self.second_line)
        line = QHBoxLayout()
        line.addWidget(self.second_title, 1)
        line.addWidget(self.second)
        second.insertLayout(0, line)
        second.insertWidget(
            1,
            self._note(
                _tr("Choose a translation language, or show only the original."),
                self.rows["second"],
            ),
        )

    def _set_up_head_row(self) -> QWidget:
        heading = QLabel(_tr("Set up captions"), self)
        heading.setStyleSheet(f"font-size: {style.px(16)}px; font-weight: 600;")
        return heading

    def _set_up_mic_row(self) -> QWidget:
        """Show my speech here - on in a new learner's first window -
        and what it sends."""
        row = QWidget(self)
        column = QVBoxLayout(row)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._wide(self.owner.controls["show_mic"], switch=True))
        column.addWidget(
            self._note(
                _tr(
                    'Shown as "You". Your mic is sent for your captions only while '
                    "this is on."
                ),
                row,
            )
        )
        return row

    def _set_up_foot_row(self) -> QWidget:
        """Use as my default - off until chosen - and Start captions
        beside it, with a line saying what the choice does."""
        row = QWidget(self)
        column = QVBoxLayout(row)
        column.setContentsMargins(0, 6, 0, 0)
        column.setSpacing(0)
        line = QHBoxLayout()
        line.setSpacing(12)
        column.addLayout(line)
        self.as_default = QAction(_tr("Use as my default"), self)
        self.as_default.setObjectName("caption_set_up.as_default")
        self.as_default.setCheckable(True)
        self.as_default.setToolTip(
            _tr("Use these choices for new caption windows and skip this card")
        )
        line.addWidget(self._button(self.as_default, row, switch=True), 1)
        self.start = QPushButton(_tr("Start captions"), row)
        self.start.setObjectName("caption_set_up.start")
        self.start.setCursor(Qt.CursorShape.PointingHandCursor)
        self._style_start_button()
        self.start.clicked.connect(self.done)
        line.addWidget(self.start, 0, Qt.AlignmentFlag.AlignVCenter)
        column.addWidget(
            self._note(
                _tr(
                    "New caption windows use these choices. Use Languages on the "
                    "caption bar to change them or show this card again."
                ),
                row,
            )
        )
        return row

    def _style_start_button(self) -> None:
        palette = self._palette()
        self.start.setStyleSheet(
            f"QPushButton {{ background: {palette.accent}; color: {palette.accent_text};"
            f" border: none; border-radius: 6px; padding: 5px 14px; font-weight: 600;"
            f" text-align: center; }}"
        )

    def _apply_theme(self) -> None:
        super()._apply_theme()
        if hasattr(self, "start"):
            self._style_start_button()

    # -- where it shows -------------------------------------------------------------------

    def open_over(self) -> None:
        """Shown over its window's captions, without taking the keyboard or
        the focus - and with no watch on Esc or clicks elsewhere."""
        for opened in ("languages", "spoken_choices", "second_choices"):
            getattr(self, opened).hide()
        self._anchor = QRect()  # not beside a button
        self.refresh()
        self.show()

    def busy(self) -> bool:
        """The learner is at it: the mouse on it, or one of its lists open."""
        if any(
            getattr(self, opened).isVisible()
            for opened in ("languages", "spoken_choices", "second_choices")
        ):
            return True
        return self.isVisible() and self.frameGeometry().contains(
            self._window.pointer()
        )

    def _put(self) -> None:
        """Inside its window under the band, as wide as it fits; moved in
        to stay on the work area. In a window too short for it, above the
        window - else below it - never over its resize edges: it hung
        past a 300 px window's foot and took the presses meant for the
        bottom edge and corners."""
        owner = self._window
        if not owner.isVisible() and not self.isVisible():
            return
        top_left = owner.mapToGlobal(QPoint(0, 0))
        width = min(self.width(), max(1, owner.width() - 2 * MARGIN))
        if width != self.width():
            self.setFixedWidth(width)
            height = self.heightForWidth(width)
            self.resize(width, height if height > 0 else self.sizeHint().height())
        x = top_left.x() + (owner.width() - self.width()) // 2
        area = owner.area_at(QRect(top_left, owner.size()))
        y = beside_if_short(
            top_left.y(), owner.height(), owner.band_bottom(), self.height(), area
        )
        self.move(*placed_in(Rect(x, y, self.width(), self.height()), area))

    def follow(self) -> None:
        """Its window moved or changed size: it goes with it."""
        if self.isVisible():
            self._fit()


def beside_if_short(top: int, height: int, band: int, tall: int, area: Rect) -> int:
    """Where a set-up `tall` px high goes for a window at `top`, `height`
    high, its band `band` px: under the band if it fits there clear of the
    window's foot and its corners (`placement.CORNER_ZONE`); else just
    above the window, or below it, where the work area `area` has room;
    else under the band as before."""
    under = top + band
    if under + tall <= top + height - placement.CORNER_ZONE:
        return under
    above = top - MARGIN - tall
    if above >= area.y:
        return above
    below = top + height + MARGIN
    if below + tall <= area.bottom:
        return below
    return under


def placed_in(rect: Rect, area: Rect) -> tuple[int, int]:
    """`rect`'s top left, moved up or in as little as keeps it on `area`."""
    x = min(max(rect.x, area.x), area.x + area.width - rect.width)
    y = min(max(rect.y, area.y), area.y + area.height - rect.height)
    return max(x, area.x), max(y, area.y)
