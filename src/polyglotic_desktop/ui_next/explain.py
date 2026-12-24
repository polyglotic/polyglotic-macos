"""Explanations kept off the page until they're asked for:

- **An ⓘ** beside a setting's name (`InfoButton`): its words show beside
  it while it's hovered or has the keyboard. No row has a tooltip of its
  own, and none repeats words already on the screen.
- **A choice menu's explanations** (`DescribedCombo`): short names in the
  list, and the highlighted choice explained in a box beside the open
  list, never over it. The box follows the highlight, by mouse or key.

Both boxes keep to about `NOTE_MEASURE` characters a line.
"""

from html import escape

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFocusEvent,
    QFont,
    QFontMetricsF,
    QHideEvent,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QWidget

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import Combo

NOTE_MEASURE = 40
"""Tooltip line length in average characters (30-50) for readability."""
NOTE_GAP = 6
"""Logical pixels (4-10) between an open menu and its description."""
NOTE_TEXT = 13
"""The boxes' text, in logical pixels at 100 % text size (12-14): the
mock's 12.5 px, rounded to a whole pixel."""
INFO_FACE = 16
"""The circle's diameter at 100 % text size (14–18 px), from `.info`."""
INFO_TARGET = 24
"""Minimum target side in logical pixels (24, WCAG 2.5.8)."""
INFO_TEXT_MIN = 12
"""The smallest readable size of the painted letter, in logical pixels."""


def _tr(text: str) -> str:
    return QApplication.translate("Explain", text)


class _Note(QLabel):
    """An explanation's box: a window of its own over everything, as a
    tooltip is, that never takes the keyboard or the mouse. It belongs to
    the control it explains and goes with it."""

    def __init__(self, owner: QWidget) -> None:
        super().__init__(
            owner, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
        )
        self.setObjectName("explain.note")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setTextFormat(Qt.TextFormat.RichText)
        self.setWordWrap(True)
        self.setContentsMargins(10, 8, 10, 8)

    def say(self, text: str, title: str = "") -> None:
        """`text` (plain), after `title` in bold when there is one, sized to
        `NOTE_MEASURE` characters a line at most."""
        theme = style.current()
        bg, fg, head, border = (
            theme["SURFACE_2"],
            theme["TEXT_DIM"],
            theme["TEXT"],
            "none",
        )
        owner = self.parentWidget()
        custom = owner.property("noteColors") if owner is not None else None
        if isinstance(custom, tuple) and len(custom) == 4:
            bg, fg, head, border = (
                custom[0],
                custom[1],
                custom[2],
                f"1px solid {custom[3]}",
            )
        self.setStyleSheet(
            f"QLabel#explain\\.note {{ background: {bg};"
            f" color: {fg}; border: {border};"
            f" border-radius: 12px; font-size: {style.px(NOTE_TEXT)}px; }}"
        )
        self.ensurePolished()
        heading = (
            f'<b style="color: {head}">{escape(title, quote=False)}</b><br>'
            if title
            else ""
        )
        self.setText(heading + escape(text, quote=False))
        margins = self.contentsMargins()
        sides = margins.left() + margins.right()
        font = QFont(self.font())
        longest = max(
            QFontMetricsF(font).horizontalAdvance(text),
            QFontMetricsF(self._bold(font)).horizontalAdvance(title),
        )
        limit = QFontMetricsF(font).averageCharWidth() * NOTE_MEASURE
        width = round(min(longest, limit)) + sides + 1
        self.resize(width, self.heightForWidth(width))

    @staticmethod
    def _bold(font: QFont) -> QFont:
        bold = QFont(font)
        bold.setBold(True)
        return bold

    def show_at(self, place: QPoint) -> None:
        self.move(place)
        self.show()
        self.raise_()


def _room(near: QWidget) -> QRect:
    screen = near.screen() or QApplication.primaryScreen()
    return screen.availableGeometry()


def _place_under(owner: QWidget, note: _Note) -> QPoint:
    """Position `note` below `owner`, or above it when near the screen bottom."""
    corner = owner.mapToGlobal(QPoint(0, 0))
    mine = QRect(corner, owner.size())
    size, room = note.size(), _room(owner)
    x = mine.center().x() - size.width() // 2
    y = mine.bottom() + 1 + NOTE_GAP
    if y + size.height() > room.bottom():
        y = mine.top() - NOTE_GAP - size.height()
    x = max(room.left(), min(x, room.right() + 1 - size.width()))
    return QPoint(x, y)


class InfoButton(QAbstractButton):
    """An ⓘ beside a setting's name: `text` shows under it (over it where
    the screen ends) while it's hovered or has the keyboard, and goes when
    it has neither, or at Escape. A click shows it too. A screen reader
    reads `text` as its description; it has no tooltip."""

    def __init__(
        self,
        text: str,
        name: str,
        parent: QWidget | None = None,
        *,
        accessible_name: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self.text_shown = text
        self.setAccessibleName(accessible_name or _tr("More about this"))
        self.setAccessibleDescription(text)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._note: _Note | None = None
        self.clicked.connect(self.show_note)

    @property
    def note(self) -> _Note:
        if self._note is None:
            self._note = _Note(self)
        return self._note

    def sizeHint(self) -> QSize:
        side = max(style.px(INFO_FACE), INFO_TARGET)
        return QSize(side, side)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def show_note(self) -> None:
        note = self.note
        note.say(self.text_shown)
        note.show_at(_place_under(self, note))

    def hide_note(self) -> None:
        if self._note is not None:
            self._note.hide()

    def enterEvent(self, event: QEnterEvent) -> None:
        super().enterEvent(event)
        self.show_note()

    def leaveEvent(self, event: QEvent) -> None:
        super().leaveEvent(event)
        if not self.hasFocus():
            self.hide_note()
        self.update()

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        self.show_note()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        if not self.underMouse():
            self.hide_note()

    def hideEvent(self, event: QHideEvent) -> None:
        self.hide_note()
        super().hideEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if (
            event.key() == Qt.Key.Key_Escape
            and self._note is not None
            and self._note.isVisible()
        ):
            self.hide_note()
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        theme = style.current()
        lit = self.underMouse() or self.hasFocus()
        ink = theme["TEXT"] if lit else theme["TEXT_FAINT"]
        side = style.px(INFO_FACE)
        face = QRectF(0, 0, side, side)
        face.moveCenter(QRectF(self.rect()).center())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.hasFocus():
            painter.setPen(QPen(QColor(theme["FOCUS"]), 1.5))
            painter.drawEllipse(face.adjusted(-2.5, -2.5, 2.5, 2.5))
        painter.setPen(QPen(QColor(ink), 1.4))
        painter.drawEllipse(face.adjusted(0.7, 0.7, -0.7, -0.7))
        font = QFont(self.font())
        font.setBold(True)
        font.setPixelSize(max(INFO_TEXT_MIN, round(side * 0.66)))
        painter.setFont(font)
        painter.drawText(face, Qt.AlignmentFlag.AlignCenter, "i")
        painter.end()


class DescribedCombo(Combo):
    """A choice menu whose open list has the highlighted choice explained in
    a box beside it - at its left, else its right, else under it: never
    over the list. Each choice's explanation comes with it
    (`add_choice`); a choice without one shows no box. The box follows the
    highlight, by the mouse or the keys, and goes with the list."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._note: _Note | None = None
        self._notes: list[str] = []
        self._open = False
        self.highlighted.connect(self._follow)
        self.currentIndexChanged.connect(self._describe_current)

    @property
    def note(self) -> _Note:
        if self._note is None:
            self._note = _Note(self)
            self._note.hide()
        return self._note

    def add_choice(self, text: str, data: object, note: str) -> None:
        self.addItem(text, data)
        self._notes.append(note)
        self._describe_current()

    def note_for(self, index: int) -> str:
        return self._notes[index] if 0 <= index < len(self._notes) else ""

    def showPopup(self) -> None:
        super().showPopup()
        # Windows may roll the list open: it shows after this returns, so
        # the box follows `_open`, not whether the list is visible yet.
        self._open = True
        self.view().window().installEventFilter(self)
        self._follow(self.view().currentIndex().row())

    def hidePopup(self) -> None:
        self._closed()
        super().hidePopup()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Hide and watched is self.view().window():
            self._closed()  # closed some other way: a click elsewhere
        return super().eventFilter(watched, event)

    def _closed(self) -> None:
        self._open = False
        if self._note is not None:
            self._note.hide()

    def _describe_current(self) -> None:
        """What the chosen one does, for a screen reader on the closed box."""
        self.setAccessibleDescription(self.note_for(self.currentIndex()))

    def _follow(self, index: int) -> None:
        text = self.note_for(index)
        if not text or not self._open:
            if self._note is not None:
                self._note.hide()
            return
        self.note.say(text, self.itemText(index))
        self.note.show_at(self.beside(self.view().window().frameGeometry()))

    def beside(self, menu: QRect) -> QPoint:
        """Where the box goes for the open list at `menu` (global): at its
        left if there's room on the screen, else at its right, else under
        it."""
        size, room = self.note.size(), _room(self)
        top = max(room.top(), min(menu.top(), room.bottom() + 1 - size.height()))
        left = menu.left() - NOTE_GAP - size.width()
        if left >= room.left():
            return QPoint(left, top)
        right = menu.right() + 1 + NOTE_GAP
        if right + size.width() <= room.right() + 1:
            return QPoint(right, top)
        return QPoint(
            max(room.left(), min(menu.left(), room.right() + 1 - size.width())),
            menu.bottom() + 1 + NOTE_GAP,
        )


class _ControlTip(QObject):
    """Shared filter showing an explanation `_Note` for buttons on hover or Tab focus."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(watched, QAbstractButton):
            return False
        kind = event.type()
        if kind == QEvent.Type.ToolTip:
            self._show(watched)
            return True
        if (
            kind == QEvent.Type.FocusIn
            and isinstance(event, QFocusEvent)
            and event.reason()
            in (
                Qt.FocusReason.TabFocusReason,
                Qt.FocusReason.BacktabFocusReason,
                Qt.FocusReason.ShortcutFocusReason,
            )
        ):
            self._show(watched)
        elif kind == QEvent.Type.Leave:
            if not watched.hasFocus():
                self._hide(watched)
        elif kind in (QEvent.Type.FocusOut, QEvent.Type.Hide):
            self._hide(watched)
        elif (
            kind == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and event.key() == Qt.Key.Key_Escape
        ):
            note = watched.findChild(
                _Note, "explain.note", Qt.FindChildOption.FindDirectChildrenOnly
            )
            if note is not None and note.isVisible():
                note.hide()
                event.accept()
                return True
        return False

    def _show(self, widget: QAbstractButton) -> None:
        text = widget.toolTip()
        if not text:
            self._hide(widget)
            return
        note = widget.findChild(
            _Note, "explain.note", Qt.FindChildOption.FindDirectChildrenOnly
        )
        if note is None:
            note = _Note(widget)
        note.say(text)
        note.show_at(_place_under(widget, note))

    @staticmethod
    def _hide(widget: QAbstractButton) -> None:
        note = widget.findChild(
            _Note, "explain.note", Qt.FindChildOption.FindDirectChildrenOnly
        )
        if note is not None:
            note.hide()


def tip_control(widget: QWidget, text: str) -> None:
    """Attach an accessible explanation to `widget`, shown on hover and Tab focus."""
    widget.setToolTip(text)
    widget.setAccessibleDescription(text)
    if not isinstance(widget, QAbstractButton):
        return
    app = QApplication.instance()
    if app is None:
        return
    tips = app.findChild(_ControlTip, options=Qt.FindChildOption.FindDirectChildrenOnly)
    widget.installEventFilter(tips if tips is not None else _ControlTip(app))
