"""The new interface's small standard controls: a card, a setting's row, a
row of choices, a switch, a status dot and a button that
opens one of our web pages in the browser.

Like today's `ui.widgets` (which this package can't import - decision
0031), with the same object names, so a window's stylesheet
(`style.stylesheet`) dresses them; nothing has a fixed width, so a card
fits a 320 px popover and a 720 px column alike (109's 10.5). The switch
and the dot paint themselves in the theme's colours at paint time.
"""

import math
import time
from collections.abc import Iterator
from contextlib import contextmanager

import shiboken6
from PySide6.QtCore import (
    QPoint,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPaintEvent,
    QPalette,
    QPixmap,
    QResizeEvent,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLayout,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QStylePainter,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.dialog_widgets import (
    Flow,
    Segmented,
    page_button,
)
from polyglotic_desktop.ui_next import glyphs, style
from polyglotic_desktop.ui_next.copying import Measured, Text

__all__ = ["Flow", "Segmented", "page_button"]


# Re-exported from the generation-neutral dialog controls.
def least_width(text: str, font: QFont) -> int:
    """The widest piece of `text` a line can't break inside, in `font`: a
    word - or, in Chinese or Japanese, a character (Unicode's line breaking,
    as Qt does it)."""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WordWrap)
    layout.setTextOption(option)
    widest = 0.0
    layout.beginLayout()
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(0)  # one piece a line
        widest = max(widest, line.naturalTextWidth())
    layout.endLayout()
    return math.ceil(widest)


def wrapped(text: str, font: QFont, width: int) -> str:
    """`text` broken into lines `width` px wide in `font`: at spaces, and
    inside a word only when it's wider than a line (Chinese and Japanese
    break between any characters)."""
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    lines = []
    layout.beginLayout()
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(max(1, width))
        lines.append(text[line.textStart() : line.textStart() + line.textLength()])
    layout.endLayout()
    return "\n".join(each.rstrip() for each in lines)


class _Wraps:
    """Wrap a button's words onto more lines when the button narrows.
    The least width is the longest word's. `text()` stays the words as given
    (a screen reader, the tests); only the painting breaks them. Its height
    follows its lines (`sizeHint` at its width now), so a layout gives it
    the lines' height and no more."""

    _element = QStyle.ControlElement.CE_PushButton
    _lines = 1

    def _one_line(self) -> QSize:
        raise NotImplementedError

    def _button(self) -> QAbstractButton:
        assert isinstance(self, QAbstractButton)
        return self

    def _room(self, width: int) -> int:
        """The words' width in a button `width` px wide: less its padding
        (and a check box's box), as its one-line size has them."""
        button = self._button()
        words = QFontMetrics(button.font()).horizontalAdvance(button.text())
        return max(1, width - (self._one_line().width() - words))

    def _wrapped(self, width: int) -> str:
        button = self._button()
        return wrapped(button.text(), button.font(), self._room(width))

    def _setup(self) -> None:
        button = self._button()
        policy = button.sizePolicy()
        if policy.horizontalPolicy() == QSizePolicy.Policy.Minimum:  # Qt's own
            policy.setHorizontalPolicy(QSizePolicy.Policy.Preferred)  # may narrow
        policy.setHeightForWidth(True)
        button.setSizePolicy(policy)

    def sizeHint(self) -> QSize:
        one = self._one_line()
        button = self._button()
        width = button.width()
        # laid out yet? A child's width is Qt's 100 px until it is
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
        if key not in heights:  # a restyle asks thousands of times
            if len(heights) > 32:
                heights.clear()
            lines = self._wrapped(width).count("\n") + 1
            spacing = QFontMetrics(button.font()).lineSpacing()
            heights[key] = one.height() + (lines - 1) * spacing
        return heights[key]

    def resizeEvent(self, event: QResizeEvent) -> None:
        button = self._button()
        super().resizeEvent(event)  # type: ignore[misc]  # the Qt class's
        lines = self.heightForWidth(button.width())
        if lines != self._lines:  # taller or shorter: the layout asks again
            self._lines = lines
            button.updateGeometry()

    def paintEvent(self, event: QPaintEvent) -> None:
        button = self._button()
        if button.width() >= self._one_line().width():
            super().paintEvent(event)  # type: ignore[misc]
            return
        option = QStyleOptionButton()
        button.initStyleOption(option)  # type: ignore[attr-defined]
        option.text = self._wrapped(button.width())
        painter = QStylePainter(button)
        painter.drawControl(self._element, option)
        painter.end()


class WrapButton(_Wraps, QPushButton):
    """A push button whose words wrap onto more lines when it's narrower
    than them (polyglotic-hq 354): a whole sentence on a switch, a help
    topic - never cut, never pushing the page wider than the window."""

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._setup()

    def _one_line(self) -> QSize:
        return QPushButton.sizeHint(self)


class WrapCheckBox(_Wraps, QCheckBox):
    """A check box whose words wrap, as `WrapButton`'s do."""

    _element = QStyle.ControlElement.CE_CheckBox

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._setup()

    def _one_line(self) -> QSize:
        return QCheckBox.sizeHint(self)


class WrapRadioButton(_Wraps, QRadioButton):
    """A radio button whose label wraps at narrow widths."""

    _element = QStyle.ControlElement.CE_RadioButton

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._setup()

    def _one_line(self) -> QSize:
        return QRadioButton.sizeHint(self)

    def hitButton(self, pos: QPoint) -> bool:
        if self.width() < self._one_line().width():
            # Qt's native hit area can cover only the unwrapped line.
            return self.rect().contains(pos)
        return super().hitButton(pos)


def right_row(*buttons: QWidget) -> Flow:
    """`buttons` at a row's right - and onto more lines, still at the
    right, where the room runs out (polyglotic-hq 354)."""
    row = Flow(right=True)
    for button in buttons:
        row.addWidget(button)
    return row


def label(
    text: str = "", role: str | None = None, wrap: bool = False, copyable: bool = True
) -> Measured:
    """A label; `role` is its object name for the stylesheet (`Dim`,
    `Faint`, `CardTitle`, ...) - and its `role` property, which the
    stylesheet reads too for the quieter roles (`style.QUIET_ROLES`), so a
    note given a name of its own afterwards (`setObjectName`, for a test or
    the lab) stays the note it was: eleven such notes drew at the full
    text colour and size (polyglotic-hq 403). Its words can be selected and copied
    (`copying.Text`) - `copyable=False` only for a label inside
    something a click anywhere on works, such as Home's rows of apps to
    add, where a selectable label would take the click; and not for a
    window that never takes the keyboard (a caption window's settings),
    where its menu would take the mouse from the game under it. Wrapped,
    its lines keep to a readable length (`copying.Measured`)."""
    found = Text(text) if copyable else Measured(text)
    if isinstance(found, Text):
        found.ink_links()  # a link in the text: readable on the theme (377)
    if role:
        found.setObjectName(role)
        found.setProperty("role", role)
    found.setWordWrap(wrap)
    return found


@contextmanager
def focus_kept(within: QWidget) -> Iterator[None]:
    """Rows inside `within` made again with the keyboard where it was: on the same
    control of the row made again (or the same one, not made again), found
    by its object name and which of its parts had the keyboard (a
    `Segmented`'s choice); with none, on nothing. Wrap the making again in
    it; each old row is hidden as it goes.

    Qt hands the keyboard of a widget that hides to the next control along,
    and a page scrolls that one into view: as each old card hid in turn,
    Learning ran down to about its middle at every setting changed
    (polyglotic-hq 480). Taken from the old control before its row hides,
    the keyboard is handed to nothing; given to the new one, nothing
    scrolls - the page stays where it was. The window's keyboard, active or
    not: one made again behind a dialog (Change your level's) has it back
    on the same control when the dialog closes."""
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
        return  # gone with its row, or not one to be sure of
    found: QWidget | None = again[0]
    if part >= 0:
        parts = again[0].findChildren(QWidget)
        found = parts[part] if part < len(parts) else None
    if found is not None and type(found) is type(focused):
        found.setFocus(Qt.FocusReason.OtherFocusReason)


def _place(focused: QWidget, within: QWidget) -> tuple[str, int] | None:
    """Where `focused` is inside `within`: the object name of the nearest
    widget at or above it that no other in `within` has, and which of that
    one's widgets it is (-1: that one). None: not inside `within`, or under
    no such name (a label's role, a card's "Card")."""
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
    """The widgets called `name` in `within` that show, or will once they're
    shown - not one in a row hidden as it goes (it's deleted later), nor
    one hidden on purpose. A row just made isn't shown until the event loop
    comes round, and a second making again can come first: "Mark known"
    shows the page twice in one click."""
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
    """One setting: its title and what it does, with its control under them
    (`beside`: at their right), so the row fits any width. Its words start
    at INSET, as a `SwitchRow`'s do. `tip`: what it does when the title
    says enough to use it - on hover and to a screen reader, not under it
    (151's P2, 176: one sentence at most under a control)."""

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
"""Where every row's words start inside its card or popover: a button's
border and padding - so titles, notes, buttons and ticked choices line up."""
TICK = 16
"""The column a ticked choice's tick sits in, before its words (at 100 %
text size: it grows with the tick, `style.px`)."""
SWITCH = (28, 16)
"""The on / off switch's size: on, it's filled with the accent."""
DROP = "▾"
"""What marks a control that opens a list: a chip's ("EN ▾") and a
`Combo`'s alike."""
DROP_ROOM = 22
"""The room a `Combo` keeps at its right for `DROP` (at 100 % text size)."""
DROP_INSET = 10
"""...and how far in from the box's right edge the mark ends: a field's
own padding, so it sits where a chip's does."""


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


class Combo(QComboBox):
    """A box that opens a list of choices, marked as the chips are - `DROP`
    at its right, in its text's colour - where Qt's own style draws a
    bevelled arrow box that pokes past the field's rounded border
    (polyglotic-hq 376, 403). The stylesheet leaves the arrow's room empty
    (`QComboBox[drop="own"]`); this draws the mark in it, and elides a label
    that is wider than its field."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("drop", "own")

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
    """A small button whose face is one of the interface's own drawn icons
    (`glyphs`), in the theme's colours at paint time: dim, the accent while
    checked, faint while off to clicks. Home's "show my speech in this
    window" was the 🎤 emoji as the button's text - Windows' colour emoji
    font in one place, a drawn mic on the caption window in another
    (polyglotic-hq 403). `ink`: (dim, accent, faint) - the theme's if not
    given."""

    GLYPH = 14
    """The icon's square (at 100 % text size)."""
    TARGET = 24
    """Its least height, a target WCAG 2.5.8 accepts: a Mac's smaller font
    made it 23 px (polyglotic-hq 421)."""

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
        """As wide as the icon font's glyph made a button (`glyphs.text_width`)
        with the stylesheet's padding either side; as tall as a chip beside
        it, and never under a target's least height (`TARGET`)."""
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
    """A row button with an on / off switch at its right: on, filled with
    the accent and the knob at the right. The whole row is the switch; its
    words wrap when the row is narrower than them (`WrapButton`).
    `ink`: (accent, dim, the knob on the accent) - the theme's if not given."""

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
    """`control` and, when it holds others (a slider and its value), each
    of them that takes the focus - a selectable label takes it from a click
    only: not one of them."""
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
    shown on hover: for a line already on the screen under its name (1013:
    no tooltip repeats what's shown)."""
    for each in _focus_takers(control):
        if not each.accessibleDescription():
            each.setAccessibleDescription(text)


class SwitchRow(QWidget):
    """A setting that is on or off: its title on a row-wide switch
    (`SwitchButton`), and what it does under it - or, with `tip`, on hover
    (as `Row`'s)."""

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
        self.detail = label(detail, "Faint", wrap=True)
        self.detail.setContentsMargins(INSET, 0, SWITCH[0] + INSET, 0)
        if not detail:  # hidden, never shown: shown before it has a parent, a
            self.detail.hide()  # label is a window of its own for a moment
        column.addWidget(self.detail)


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
            not shiboken6.isValid(button)
            or button.isChecked()
            or page is None
            or not shiboken6.isValid(page)
            or (inner := page.widget()) is None
        ):
            self._pending = None
            return False
        if (
            not page.isVisible()
            or not button.isVisibleTo(inner)
            or inner.height() == before_height
        ):
            return False
        page.verticalScrollBar().setValue(
            max(0, button.mapTo(inner, QPoint()).y() - before_y)
        )
        if finish:
            self._pending = None
        return True
