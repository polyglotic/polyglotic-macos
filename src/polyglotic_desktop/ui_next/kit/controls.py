"""Standard controls for the interface: cards, setting rows, switches, combos, dots.

Object names match `ui.widgets` without importing it so the window stylesheet
applies to both. Nothing sets a fixed width; switches and dots paint theme
colours at paint time.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import shiboken6
from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPalette,
    QPixmap,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStylePainter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

if TYPE_CHECKING:
    from PySide6.QtGui import QFont, QPaintEvent, QResizeEvent
    from PySide6.QtWidgets import QAbstractItemView, QLayout, QScrollArea

from polyglotic_desktop.dialog_widgets import (
    Flow,
    Segmented,
    page_button,
)
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.copying import Measured, Text

__all__ = ["Flow", "Segmented", "page_button"]


# Re-exported from the generation-neutral dialog controls.
def _layout_lines(
    text: str, font: QFont, mode: QTextOption.WrapMode, width: int
) -> list[tuple[float, str]]:
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(mode)
    layout.setTextOption(option)
    lines: list[tuple[float, str]] = []
    layout.beginLayout()
    while (line := layout.createLine()).isValid():
        line.setLineWidth(width)
        s = line.textStart()
        lines.append((line.naturalTextWidth(), text[s : s + line.textLength()]))
    layout.endLayout()
    return lines


def least_width(text: str, font: QFont) -> int:
    """Widest unbreakable piece of `text` in `font` (word, or CJK char)."""
    lines = _layout_lines(text, font, QTextOption.WrapMode.WordWrap, 0)
    return math.ceil(max((w for w, _ in lines), default=0.0))


def wrapped(text: str, font: QFont, width: int) -> str:
    """Break `text` into lines fitting `width` px in `font`."""
    lines = _layout_lines(
        text, font, QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere, max(1, width)
    )
    return "\n".join(piece.rstrip() for _, piece in lines)


class _Wraps:
    """Wrap button text onto multiple lines while keeping `text()` intact."""

    _element = QStyle.ControlElement.CE_PushButton
    _lines = 1

    def _one_line(self) -> QSize:
        raise NotImplementedError

    def _base_resize(self, event: QResizeEvent) -> None:
        raise NotImplementedError

    def _base_paint(self, event: QPaintEvent) -> None:
        raise NotImplementedError

    def _init_option(self, option: QStyleOptionButton) -> None:
        raise NotImplementedError

    def _button(self) -> QAbstractButton:
        assert isinstance(self, QAbstractButton)
        return self

    def _room(self, width: int) -> int:
        button = self._button()
        words = QFontMetrics(button.font()).horizontalAdvance(button.text())
        return max(1, width - (self._one_line().width() - words))

    def _wrapped(self, width: int) -> str:
        button = self._button()
        return wrapped(button.text(), button.font(), self._room(width))

    def _setup(self) -> None:
        button = self._button()
        policy = button.sizePolicy()
        if policy.horizontalPolicy() == QSizePolicy.Policy.Minimum:
            policy.setHorizontalPolicy(QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        button.setSizePolicy(policy)

    def sizeHint(self) -> QSize:
        one = self._one_line()
        button = self._button()
        width = button.width()
        # A child reports Qt's default 100 px width until laid out.
        if width >= one.width() or not button.isVisible():
            return one
        return QSize(one.width(), self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        button = self._button()
        one = self._one_line()
        metrics = QFontMetrics(button.font())
        padding = one.width() - metrics.horizontalAdvance(button.text())
        word = least_width(button.text(), button.font())
        return QSize(min(one.width(), word + padding), one.height())

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        one = self._one_line()
        if width >= one.width():
            return one.height()
        button = self._button()
        key = (button.text(), button.font().key(), one.toTuple(), width)
        heights: dict[object, int] = button.__dict__.setdefault("_wrap_heights", {})
        if key not in heights:
            if len(heights) > 32:
                heights.clear()
            lines = self._wrapped(width).count("\n") + 1
            spacing = QFontMetrics(button.font()).lineSpacing()
            heights[key] = one.height() + (lines - 1) * spacing
        return heights[key]

    def resizeEvent(self, event: QResizeEvent) -> None:
        button = self._button()
        self._base_resize(event)
        lines = self.heightForWidth(button.width())
        if lines != self._lines:
            self._lines = lines
            button.updateGeometry()

    def paintEvent(self, event: QPaintEvent) -> None:
        button = self._button()
        if button.width() >= self._one_line().width():
            self._base_paint(event)
            return
        option = QStyleOptionButton()
        self._init_option(option)
        option.text = self._wrapped(button.width())
        painter = QStylePainter(button)
        painter.drawControl(self._element, option)
        painter.end()


class WrapButton(_Wraps, QPushButton):
    """Push button whose text wraps when narrower than its label."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._setup()

    def _one_line(self) -> QSize:
        return QPushButton.sizeHint(self)

    def _base_resize(self, event: QResizeEvent) -> None:
        QPushButton.resizeEvent(self, event)

    def _base_paint(self, event: QPaintEvent) -> None:
        QPushButton.paintEvent(self, event)

    def _init_option(self, option: QStyleOptionButton) -> None:
        self.initStyleOption(option)


class WrapCheckBox(_Wraps, QCheckBox):
    """Check box whose text wraps when narrower than its label."""

    _element = QStyle.ControlElement.CE_CheckBox

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._setup()

    def _one_line(self) -> QSize:
        return QCheckBox.sizeHint(self)

    def _base_resize(self, event: QResizeEvent) -> None:
        QCheckBox.resizeEvent(self, event)

    def _base_paint(self, event: QPaintEvent) -> None:
        QCheckBox.paintEvent(self, event)

    def _init_option(self, option: QStyleOptionButton) -> None:
        self.initStyleOption(option)


def right_row(*buttons: QWidget) -> Flow:
    """`buttons` at a row's right - and onto more lines, still at the
    right, where the room runs out."""
    row = Flow(right=True)
    for button in buttons:
        row.addWidget(button)
    return row


def label(
    text: str = "", role: str | None = None, wrap: bool = False, copyable: bool = True
) -> Measured:
    """Create a label with optional stylesheet `role` and `role` property."""
    found = Text(text) if copyable else Measured(text)
    if isinstance(found, Text):
        found.ink_links()
    if role:
        found.setObjectName(role)
        found.setProperty("role", role)
    found.setWordWrap(wrap)
    return found


@contextmanager
def focus_kept(within: QWidget) -> Iterator[None]:
    """Preserve focus across a row rebuild, matched by unique object name."""
    focused = within.window().focusWidget()
    place = _place(focused, within) if focused is not None else None
    if focused is None or place is None:
        yield
        return
    name, part = place
    focused.clearFocus()
    yield
    again = _named(within, name)
    if len(again) != 1:
        return
    found: QWidget | None = again[0]
    if part >= 0:
        parts = again[0].findChildren(QWidget)
        found = parts[part] if part < len(parts) else None
    if found is not None and type(found) is type(focused):
        found.setFocus(Qt.FocusReason.OtherFocusReason)


def _place(focused: QWidget, within: QWidget) -> tuple[str, int] | None:
    """Nearest unique object name above `focused` within `within` and child index."""
    if not within.isAncestorOf(focused):
        return None
    named = focused
    while not named.objectName():
        parent = named.parentWidget()
        if parent is None or parent is within:
            return None
        named = parent
    same = _named(within, named.objectName())
    if len(same) != 1 or same[0] is not named:
        return None
    part = -1 if named is focused else named.findChildren(QWidget).index(focused)
    return named.objectName(), part


def _named(within: QWidget, name: str) -> list[QWidget]:
    """Widgets named `name` inside `within` not explicitly hidden."""
    found = []
    for each in within.findChildren(QWidget, name):
        widget: QWidget | None = each
        while widget is not None and widget is not within:
            if widget.isHidden() and widget.testAttribute(
                Qt.WidgetAttribute.WA_WState_ExplicitShowHide
            ):
                break
            widget = widget.parentWidget()
        else:
            found.append(each)
    return found


class Card(QFrame):
    """A titled card: a column of rows."""

    def __init__(
        self, title: str = "", subtitle: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(14, 14, 14, 14)
        self.column.setSpacing(10)
        self.title = label(title, "CardTitle") if title else None
        if self.title is not None:
            self.column.addWidget(self.title)
        self.subtitle = label(subtitle, "Dim", wrap=True) if subtitle else None
        if self.subtitle is not None:
            self.column.addWidget(self.subtitle)

    def add(self, item: QWidget | QLayout) -> None:
        if isinstance(item, QWidget):
            self.column.addWidget(item)
        else:
            self.column.addLayout(item)


class Row(QWidget):
    """A setting row: title, optional detail, and control (under or beside)."""

    def __init__(
        self,
        title: str,
        detail: str,
        control: QWidget,
        beside: bool = False,
        tip: str = "",
    ) -> None:
        super().__init__()
        self.control = control
        if tip:
            explain_on_hover(self, control, tip, shown=detail)
        words = QVBoxLayout()
        words.setContentsMargins(1, 0, 0, 0)  # with the control's border: INSET
        words.setSpacing(2)
        self.title = label(title, "RowTitle", wrap=True)
        words.addWidget(self.title)
        self.detail = label(detail, "Faint", wrap=True)
        if not detail:  # hidden, never shown: shown before it has a parent, a
            self.detail.hide()  # label is a window of its own for a moment
        words.addWidget(self.detail)
        if beside:
            line = QHBoxLayout(self)
            line.setContentsMargins(INSET - 1, 0, 0, 0)
            line.setSpacing(12)
            line.addLayout(words, 1)
            line.addWidget(control, 0, Qt.AlignmentFlag.AlignTop)
        else:
            column = QVBoxLayout(self)
            column.setContentsMargins(INSET - 1, 0, 0, 0)
            column.setSpacing(6)
            column.addLayout(words)
            column.addWidget(control)


# Re-exported from the generation-neutral dialog controls.
INSET = 9
"""Horizontal inset aligning row text, buttons, and ticked choices."""
TICK = 16
"""Column width for a ticked choice's check mark (scaled via `style.px`)."""
SWITCH = (28, 16)
"""Size of the on/off switch track."""
DROP = "▾"
"""Dropdown indicator shared by chips and `Combo`."""
DROP_ROOM = 22
"""Right-hand width reserved for `DROP` (scaled via `style.px`)."""
DROP_INSET = 10
"""Inset from the right edge to `DROP`."""


def _ink(given: tuple[str, ...] | None, tokens: tuple[str, ...]) -> list[QColor]:
    """The colours given, or the theme's now."""
    if given is not None:
        return [QColor(c) for c in given]
    theme = style.current()
    return [QColor(theme[t]) for t in tokens]


class TickButton(QPushButton):
    """A row button: a checked, checkable one with the property `tick` has
    a tick in the column before its words (`TICK`), so ticked and unticked
    rows line up. `ink`: (accent, dim) - the theme's if not given."""

    def __init__(
        self, parent: QWidget | None = None, ink: tuple[str, str] | None = None
    ) -> None:
        super().__init__(parent)
        self.ink = ink

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not (self.property("tick") and self.isCheckable() and self.isChecked()):
            return
        accent, dim = _ink(self.ink, ("ACCENT", "TEXT_DIM"))
        painter = QPainter(self)
        painter.setPen(accent if self.isEnabled() else dim)
        painter.drawText(
            QRectF(INSET, 0, style.px(TICK), self.height()),
            Qt.AlignmentFlag.AlignVCenter,
            "✓",
        )
        painter.end()


def enable_dropdown_hover(view: QAbstractItemView) -> None:
    """Enable mouse hover tracking on popup/list views across Linux and Windows."""
    view.setMouseTracking(True)
    view.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
    if (viewport := view.viewport()) is not None:
        viewport.setMouseTracking(True)
        viewport.setAttribute(Qt.WidgetAttribute.WA_Hover, True)


class Combo(QComboBox):
    """Combo box that paints `DROP` at its right and elides wide labels."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("drop", "own")

    def setView(self, itemView: QAbstractItemView) -> None:
        super().setView(itemView)
        enable_dropdown_hover(itemView)

    def showPopup(self) -> None:
        if (view := self.view()) is not None:
            enable_dropdown_hover(view)
        super().showPopup()

    def drop_rect(self) -> QRectF:
        """Where the mark is drawn: the arrow's room, its right edge the
        field's padding in from the box's."""
        room = style.px(DROP_ROOM)
        return QRectF(self.width() - room, 0, room - DROP_INSET, self.height())

    def _text_room(self, option: QStyleOptionComboBox) -> float:
        """Available width in px for the selected label inside the edit field."""
        edit = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            self,
        )
        # QCommonStyle draws CE_ComboBoxLabel in editRect.adjusted(1, 0, -1, 0)
        # and shifts past the icon when one is present.
        room = min(edit.width(), int(self.drop_rect().left()) - edit.left()) - 2
        if not option.currentIcon.isNull():
            room -= option.iconSize.width() + 4
        return float(max(0, room))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QStylePainter(self)
        group = (
            QPalette.ColorGroup.Normal
            if self.isEnabled()
            else QPalette.ColorGroup.Disabled
        )
        text_color = self.palette().color(group, QPalette.ColorRole.Text)
        painter.setPen(text_color)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        painter.drawComplexControl(QStyle.ComplexControl.CC_ComboBox, option)
        if self.currentIndex() < 0 and self.placeholderText():
            option.palette.setBrush(
                QPalette.ColorRole.ButtonText,
                option.palette.placeholderText(),
            )
            option.currentText = self.placeholderText()
        if option.currentText and not self.isEditable():
            metrics = QFontMetricsF(painter.font())
            room = self._text_room(option)
            if metrics.horizontalAdvance(option.currentText) > room:
                option.currentText = metrics.elidedText(
                    option.currentText,
                    Qt.TextElideMode.ElideRight,
                    max(0.0, room - 1.0),
                )
        painter.save()
        painter.drawControl(QStyle.ControlElement.CE_ComboBoxLabel, option)
        painter.restore()
        painter.setPen(text_color)
        painter.drawText(
            self.drop_rect(),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
            DROP,
        )
        painter.end()


class GlyphButton(QToolButton):
    """Small icon button painted via `glyphs` in current theme colours."""

    GLYPH = 14
    TARGET = 24

    def __init__(
        self,
        glyph: glyphs.Glyph,
        parent: QWidget | None = None,
        ink: tuple[str, str, str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.glyph, self.ink = glyph, ink
        self.setProperty("kind", "icon")

    def sizeHint(self) -> QSize:
        side = style.px(self.GLYPH)
        height = max(max(self.fontMetrics().height(), side) + 2 * 3 + 2, self.TARGET)
        return QSize(glyphs.text_width(side) + 2 * 6 + 2, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)  # the frame; there is no text
        dim, accent, faint = _ink(self.ink, ("TEXT_DIM", "ACCENT", "TEXT_FAINT"))
        color = faint if not self.isEnabled() else accent if self.isChecked() else dim
        side = style.px(self.GLYPH)
        box = QRectF(0, 0, side, side)
        box.moveCenter(QRectF(self.rect()).center())
        painter = QPainter(self)
        glyphs.paint(painter, self.glyph, box, color)
        painter.end()


class SwitchButton(WrapButton):
    """Row-wide wrapping button with an on/off switch painted at the right."""

    def __init__(
        self, parent: QWidget | None = None, ink: tuple[str, str, str] | None = None
    ) -> None:
        super().__init__("", parent)
        self.ink = ink
        self.setCheckable(True)
        self.setProperty("switch", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_quietly(self, on: bool) -> None:
        """Shows `on` without saying it changed (it was changed elsewhere)."""
        blocked = self.blockSignals(True)
        self.setChecked(on)
        self.blockSignals(blocked)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        accent, dim, knob_on = _ink(self.ink, ("ACCENT", "TEXT_DIM", "SURFACE"))
        if not self.isEnabled():
            accent.setAlphaF(0.4)
        width, height = SWITCH
        track = QRectF(
            self.width() - width - INSET, (self.height() - height) / 2, width, height
        )
        on = self.isChecked()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(accent if on else dim)
        painter.setBrush(accent if on else QColor(0, 0, 0, 0))
        painter.drawRoundedRect(track.adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        knob = height - 6
        x = track.right() - 3 - knob if on else track.left() + 3
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(knob_on if on else dim)
        painter.drawEllipse(QRectF(x, track.top() + 3, knob, knob))
        painter.end()


def _focus_takers(control: QWidget) -> list[QWidget]:
    """`control` and any Tab-focusable descendants."""
    return [
        control,
        *(
            w
            for w in control.findChildren(QWidget)
            if w.focusPolicy() & Qt.FocusPolicy.TabFocus
        ),
    ]


def tipped(row: QWidget, control: QWidget, tip: str) -> None:
    """`tip` on `row` and its control (`_focus_takers`): on hover, and to a
    screen reader."""
    row.setToolTip(tip)
    for each in _focus_takers(control):
        if not each.toolTip():
            each.setToolTip(tip)
    described(control, tip)


def explain_on_hover(row: QWidget, control: QWidget, tip: str, shown: str) -> None:
    """`tip` on hover (`tipped`) unless it's `shown`, the line already under
    the row's name: then to a screen reader only (`described`)."""
    if tip == shown:
        described(control, tip)
    else:
        tipped(row, control, tip)


def described(control: QWidget, text: str) -> None:
    """`text` read by a screen reader on `control` (`_focus_takers`), not
    shown on hover: for a line already on the screen under its name."""
    for each in _focus_takers(control):
        if not each.accessibleDescription():
            each.setAccessibleDescription(text)


class SwitchRow(QWidget):
    """Boolean setting row: wrapping `SwitchButton` plus optional detail line."""

    def __init__(self, title: str, detail: str, name: str, tip: str = "") -> None:
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(1)
        self.switch = SwitchButton(self)
        self.switch.setObjectName(name)
        self.switch.setText(title)
        if tip:
            explain_on_hover(self, self.switch, tip, shown=detail)
        column.addWidget(self.switch)
        self._has_detail = bool(detail)
        self._detail_bottom = -1
        self.detail = label(detail, "Faint", wrap=True)
        self.detail.setContentsMargins(INSET, 0, SWITCH[0] + INSET, 0)
        if detail:
            # Top-align wrapped detail copy and reserve scaled bottom clearance
            # inside contentsRect() (via set_bottom_room) rather than
            # contentsMargins so CJK line-spacing differences across Windows
            # versions never overflow the label's contents rect.
            self.detail.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
            )
            self._sync_detail_margins()
        else:  # hidden, never shown: shown before it has a parent, a
            self.detail.hide()  # label is a window of its own for a moment
        column.addWidget(self.detail)

    def _sync_detail_margins(self) -> None:
        if not self._has_detail:
            return
        bottom = style.px(4)
        if bottom != self._detail_bottom:
            self._detail_bottom = bottom
            self.detail.set_bottom_room(bottom)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._sync_detail_margins()


def swatch(colour: str, size: int = 16) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(128, 128, 128, 160))
    painter.setBrush(QColor(colour))
    painter.drawEllipse(1, 1, size - 2, size - 2)
    painter.end()
    return QIcon(pixmap)


PULSE_SEC = 1.2
"""One breath of a pulsing dot: from full to faint and back."""
PULSE_MS = 50
"""How often a pulsing dot repaints (20 a second: a 14 px dot, cheap)."""


def pulse_opacity(seconds: float) -> float:
    """A pulsing dot's opacity `seconds` into its pulse: 1.0 down to 0.35
    and back, smoothly, once every PULSE_SEC."""
    return 0.675 + 0.325 * math.cos(2 * math.pi * seconds / PULSE_SEC)


class StatusDot(QWidget):
    """A small dot in one of the theme's colours (`SUCCESS`, `WARNING`, ...)
    - or a colour of its own. Pulsing (`set_pulsing`), it breathes: the
    app is doing something (connecting)."""

    def __init__(self, token: str = "TEXT_FAINT", size: int = 10) -> None:
        super().__init__()
        self.token = token
        self.setFixedSize(size, size)
        self.opacity = 1.0
        self._pulse_started = 0.0
        self._pulse = QTimer(self, interval=PULSE_MS)
        self._pulse.timeout.connect(self._breathe)

    def set_pulsing(self, on: bool) -> None:
        if on == self._pulse.isActive():
            return
        if on:
            self._pulse_started = time.monotonic()
            self._pulse.start()
        else:
            self._pulse.stop()
            self.opacity = 1.0
            self.update()

    @property
    def pulsing(self) -> bool:
        return self._pulse.isActive()

    def _breathe(self) -> None:
        self.opacity = pulse_opacity(time.monotonic() - self._pulse_started)
        self.update()

    def set_token(self, token: str) -> None:
        if token != self.token:
            self.token = token
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        token = self.token
        colour = token if token.startswith("#") else style.current()[token]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(colour))
        painter.setOpacity(self.opacity)  # alpha only: nothing moves
        painter.drawEllipse(self.rect())
        painter.end()


class ScrollAnchor:
    """Keep a collapsing section's footer button at the same viewport y across
    asynchronous Qt layout passes and page switches, without wall-clock races."""

    def __init__(self) -> None:
        self._pending: tuple[QAbstractButton, int, int] | None = None

    def clear(self) -> None:
        self._pending = None

    def capture(
        self, page: QScrollArea | None, button: QAbstractButton
    ) -> tuple[int, int, int]:
        self._pending = None
        if page is None or (inner := page.widget()) is None:
            return 0, 0, 0
        return (
            page.verticalScrollBar().value(),
            button.mapTo(page.viewport(), QPoint()).y(),
            inner.height(),
        )

    def arm(self, button: QAbstractButton, before_y: int, before_height: int) -> None:
        self._pending = (button, before_y, before_height)

    def apply(self, page: QScrollArea | None, *, finish: bool = False) -> bool:
        pending = self._pending
        if pending is None:
            return False
        button, before_y, before_height = pending
        if (
            not shiboken6.isValid(button) or button.isChecked()
            or page is None or not shiboken6.isValid(page)
            or (inner := page.widget()) is None
        ):  # fmt: skip
            self._pending = None
            return False
        if not page.isVisible() or not button.isVisibleTo(inner) or inner.height() == before_height:  # fmt: skip
            return False
        page.verticalScrollBar().setValue(
            max(0, button.mapTo(inner, QPoint()).y() - before_y)
        )
        if finish:
            self._pending = None
        return True
