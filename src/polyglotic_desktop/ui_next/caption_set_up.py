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

from polyglotic_desktop.ui_next.kit import form, style
from polyglotic_desktop.ui_next.settings_popover import SettingsPopover
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow

ROWS = ("set_up_head", "spoken", "language", "second", "set_up_mic", "set_up_foot")
"""Rows top to bottom: language rows and mic between heading and foot."""
WIDTH = 440
"""At 100 % text size: wide enough for words and choice on one line."""
MARGIN = 12
"""Minimum gap in px between the prompt and its window's sides."""
ACCENT_TEXT = "#0b0e14"
_LISTS = ("languages", "spoken_choices", "second_choices")


def _tr(text: str) -> str:
    return QApplication.translate("CaptionSetUp", text)


class CaptionSetUp(SettingsPopover):
    """The first window's set-up: its language rows, Start captions."""

    done = Signal()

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
        row = QWidget(self)
        form.fill(
            form.column(row, spacing=0),
            self._wide(self.owner.controls["show_mic"], switch=True),
            self._note(
                _tr(
                    'Shown as "You". Your mic is sent for your captions only while '
                    "this is on."
                ),
                row,
            ),
        )
        return row

    def _set_up_foot_row(self) -> QWidget:
        row = QWidget(self)
        self.as_default = QAction(_tr("Use as my default"), self)
        self.as_default.setObjectName("caption_set_up.as_default")
        self.as_default.setCheckable(True)
        self.as_default.setToolTip(
            _tr("Use these choices for new caption windows and skip this card")
        )
        self.start = form.named(
            QPushButton(_tr("Start captions"), row), "caption_set_up.start"
        )
        self.start.setCursor(Qt.CursorShape.PointingHandCursor)
        self._style_start_button()
        self.start.clicked.connect(self.done)
        line = QHBoxLayout()
        line.setSpacing(12)
        line.addWidget(self._button(self.as_default, row, switch=True), 1)
        line.addWidget(self.start, 0, Qt.AlignmentFlag.AlignVCenter)
        form.fill(
            form.column(row, margins=(0, 6, 0, 0), spacing=0),
            line,
            self._note(
                _tr(
                    "New caption windows use these choices. Use Languages on the "
                    "caption bar to change them or show this card again."
                ),
                row,
            ),
        )
        return row

    def _style_start_button(self) -> None:
        p = self._palette()
        self.start.setStyleSheet(
            f"QPushButton {{ background: {p.accent}; color: {p.accent_text};"
            " border: none; border-radius: 6px; padding: 5px 14px; font-weight: 600;"
            " text-align: center; }"
        )

    def _apply_theme(self) -> None:
        super()._apply_theme()
        if hasattr(self, "start"):
            self._style_start_button()

    def open_over(self) -> None:
        """Show over captions without taking focus or watching Esc/outside clicks."""
        for opened in _LISTS:
            getattr(self, opened).hide()
        self._anchor = QRect()
        self.refresh()
        self.show()

    def busy(self) -> bool:
        """True while the pointer is over the card or one of its lists is open."""
        if any(getattr(self, opened).isVisible() for opened in _LISTS):
            return True
        return self.isVisible() and self.frameGeometry().contains(
            self._window.pointer()
        )

    def _put(self) -> None:
        """Place under the band, or above/below when the window is too short."""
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
        if self.isVisible():
            self._fit()


def beside_if_short(top: int, height: int, band: int, tall: int, area: Rect) -> int:
    """Place under `band` if clear of the corner zone, else above or below."""
    under = top + band
    if under + tall <= top + height - placement.CORNER_ZONE:
        return under
    if (above := top - MARGIN - tall) >= area.y:
        return above
    if (below := top + height + MARGIN) + tall <= area.bottom:
        return below
    return under


def placed_in(rect: Rect, area: Rect) -> tuple[int, int]:
    """Clamp `rect`'s top-left corner inside `area`."""
    x = min(max(rect.x, area.x), area.x + area.width - rect.width)
    y = min(max(rect.y, area.y), area.y + area.height - rect.height)
    return max(x, area.x), max(y, area.y)
