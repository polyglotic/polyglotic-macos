"""Small controls shared by dialogs on both sides of the interface migration.

These controls live outside both interface generations so migrated dialogs and
their remaining compatibility callers use one implementation without creating a
cross-generation dependency.
"""

import weakref
from collections.abc import Callable, Sequence

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices, QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QLabel,
    QLayout,
    QLayoutItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

BASE_TEXT_PX = 13
"""The interface's base text at a text-size factor of 1.0, in px.

The new interface's stylesheet (``ui_next.style.stylesheet``, ``px(13)``)
styles these dialogs, but this generation-neutral module cannot import it.
"""
BACK = 2
WINDOW_FRAME = 40
"""Room for the title bar and borders when fitting inside the work area."""
MIN_SCROLL = 120
"""The least scrollable explanation left visible on the shortest screen."""


def scrolling_body(
    body: QWidget, name: str, *, hide_vertical: bool = True
) -> QScrollArea:
    """Put the dialog's middle in a frameless body that only scrolls vertically."""
    scroll = QScrollArea()
    scroll.setObjectName(name)
    scroll.setWidget(body)
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    if hide_vertical:
        set_scrolls(scroll, False)
    scroll.viewport().setAutoFillBackground(False)
    return scroll


def set_scrolls(scroll: QScrollArea, scrolls: bool) -> None:
    """Leave room for a vertical bar only when the dialog needs to scroll."""
    scroll.setVerticalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAsNeeded
        if scrolls
        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    )


def wrapped_height(body: QWidget, width: int) -> int:
    """The body height at this width, using its hint if it can't wrap."""
    height = body.heightForWidth(width)
    return height if height >= 0 else body.sizeHint().height()


def single_shot_weak[T: QObject](
    ms: int,
    owner: T,
    callback: Callable[[T], object],
) -> None:
    """Schedule a one-shot timer on ``owner`` without pinning ``owner`` alive.

    In PySide6, ``QTimer.singleShot(ms, owner, callable)`` leaks the callable
    when ``owner`` is deleted before the timer fires. Calling ``callback``
    through a ``weakref`` only while ``owner`` is alive and C++-valid keeps
    ``owner``'s thread affinity without retaining deleted widgets.
    """
    ref = weakref.ref(owner)

    def _fire() -> None:
        target = ref()
        if target is not None and isValid(target):
            callback(target)

    QTimer.singleShot(ms, owner, _fire)


def keep_on_screen(window: QWidget) -> None:
    """Move a visible window as little as keeps its frame on the work area."""
    screen = window.screen()
    if screen is None or not window.isVisible():
        return
    area = screen.availableGeometry()
    frame = window.frameGeometry()
    left = max(area.left(), min(frame.left(), area.right() + 1 - frame.width()))
    top = max(area.top(), min(frame.top(), area.bottom() + 1 - frame.height()))
    if (left, top) != (frame.left(), frame.top()):
        window.move(left, top)


class TextDialog(QDialog):
    """A dialog of wrapped paragraphs that is never shorter than they need.

    Qt sizes a dialog from its widgets' size hints, and a word-wrapped label's
    hint guesses a width. A long paragraph in a dialog with a fixed minimum
    width can consequently be cut off at the bottom: the Consent explanation
    once showed four of its nine lines. Once the
    dialog has its width, its layout knows the height the text really needs, so
    this class grows the dialog to that height. It also stays at least as wide
    as its widgets require.

    The whole frame remains on the screen's work area, above the taskbar. Qt
    places a dialog for its first size; after wrapped text makes it taller, it
    can extend below that area. The dialog is moved up, not
    shrunk. A screen too short for a dialog is a fit-test failure, while a long
    dialog such as Consent scrolls only its designated body.

    ``set_least_width`` scales its nominal width with the interface text size,
    because keeping 520 px fixed made Consent scroll at Normal text size on a
    1920 x 1080 screen (decision 0244). The scaled width is
    still bounded by the screen work area.
    """

    _least_width = 0

    def set_least_width(self, width: int) -> None:
        """Set a scaled lower width, capped at 90% of the screen work area."""
        self._least_width = width
        self._keep_least_width()

    def at_text_size(self, width: int) -> int:
        """Scale a width at factor 1.0 for this dialog's styled text size."""
        font = self.font()
        size = font.pixelSize() if font.pixelSize() > 0 else font.pointSizeF() / 0.75
        return round(width * max(1.0, size / BASE_TEXT_PX))

    def _keep_least_width(self) -> None:
        if not self._least_width:
            return
        width = self.at_text_size(self._least_width)
        screen = self.screen()
        if screen is not None:
            width = min(width, screen.availableGeometry().width() * 9 // 10)
        # Never go below what the contents need (`_fit_height`, or Consent's
        # agreement checkbox). The work-area cap governs only our preferred
        # text-fit width, not Qt's minimum for an actual control.
        self.setMinimumWidth(max(self.minimumWidth(), width))

    def showEvent(self, event: QShowEvent) -> None:
        # Styling has supplied the final font now; placement follows after Qt
        # has reacted to the scaled width.
        self._keep_least_width()
        super().showEvent(event)
        single_shot_weak(0, self, TextDialog.keep_on_screen)

    def event(self, event: QEvent) -> bool:
        handled = super().event(event)
        if event.type() == QEvent.Type.LayoutRequest and self.isVisible():
            # Refit after text changes. Without this, a multiline status update
            # can keep the height of its previous text.
            self._fit_height()
        return handled

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._fit_height()

    def _fit_height(self) -> None:
        layout = self.layout()
        if layout is None:
            return
        widest = layout.totalMinimumSize().width()
        if widest > self.minimumWidth():
            # Qt treats a dialog minimum width as its layout's minimum. Raising
            # it here keeps controls such as the level scheme's longest name
            # intact instead of accepting Qt's initial two-thirds-screen width.
            narrower = self.width() < widest
            self.setMinimumWidth(widest)
            if narrower:
                # A resize follows; calculate height then, at the new width.
                return
        needed = layout.totalHeightForWidth(self.width())
        if needed > self.height():
            self.setMinimumHeight(needed)
        if self.isVisible():
            self.keep_on_screen()

    def keep_on_screen(self) -> None:
        """Move this dialog only as far as needed to remain on the work area."""
        keep_on_screen(self)


class Flow(QLayout):
    """A row that wraps: its items left to right, and
    what doesn't fit on the next line - so a row of buttons, or a title and
    the choices beside it, fits the main window at its narrowest in every
    language and text size instead of making the page scroll sideways.

    Each line is as tall as its tallest item, the others centred in it. An
    item that wraps its own words (a label with word wrap, a `WrapButton`)
    is as wide as its words if they fit on a line, else the line's width.
    `add_stretch` is the room a line has to spare, given out as a
    QHBoxLayout's stretch is: on the line it falls on, it pushes what
    follows to the right (a stretch at the start of a line is nothing);
    a line with no stretch gives it to its items added with a stretch, if
    any. The least width is the widest item's least. `right`: each line's
    spare room on its left (a row of buttons at a card's right)."""

    def __init__(
        self,
        parent: QWidget | None = None,
        spacing: int = 8,
        line_spacing: int = 6,
        right: bool = False,
    ) -> None:
        super().__init__(parent)
        self._right = right
        self._items: list[QLayoutItem] = []
        self._stretch: dict[int, int] = {}  # id(item) -> its stretch
        self._spacing = spacing
        self._line_spacing = line_spacing
        self._heights: dict[int, int] = {}  # by width, until it's invalidated
        self._least: QSize | None = None
        self._single_hint: QSize | None = None
        self._item_mins: dict[int, QSize] = {}
        self._item_hints: dict[int, QSize] = {}
        self._placed = 0  # the width it was last laid out at
        self._height_placed = 0
        self.setContentsMargins(0, 0, 0, 0)

    # -- QLayout -------------------------------------------------------------

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)
        self.invalidate()

    def add_widget(self, widget: QWidget, stretch: int = 0) -> None:
        """`widget` at the line's end; with `stretch`, it takes a share of a
        line's spare room when the line has no `add_stretch`."""
        self.addWidget(widget)
        if stretch:
            self._stretch[id(self._items[-1])] = stretch

    def add_stretch(self, stretch: int = 1) -> None:
        spacer = QSpacerItem(
            0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        self.addItem(spacer)
        self._stretch[id(spacer)] = stretch

    def add_layout(self, layout: QLayout, stretch: int = 0) -> QWidget:
        """`layout` as one item, in a widget of its own (returned), its
        margins none: a layout held straight in a layout written in Python
        was deleted twice as its window closed (a crash)."""
        holder = QWidget()
        layout.setContentsMargins(0, 0, 0, 0)
        holder.setLayout(layout)
        self.add_widget(holder, stretch)
        return holder

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if not 0 <= index < len(self._items):
            return None
        item = self._items.pop(index)
        self._stretch.pop(id(item), None)
        self.invalidate()
        return item

    def setSpacing(self, spacing: int) -> None:
        self._spacing = spacing
        self.invalidate()

    def spacing(self) -> int:
        return self._spacing

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation.Horizontal

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        if width not in self._heights:  # asked thousands of times a restyle
            self._heights[width] = self._lay_out(QRect(0, 0, width, 0), place=False)
        return self._heights[width]

    def invalidate(self) -> None:
        self._heights.clear()
        self._least = None
        self._single_hint = None
        self._item_mins.clear()
        self._item_hints.clear()
        super().invalidate()

    def _cached_min(self, item: QLayoutItem) -> QSize:
        key = id(item)
        found = self._item_mins.get(key)
        if found is None:
            found = item.minimumSize()
            self._item_mins[key] = found
        return found

    def _cached_hint(self, item: QLayoutItem) -> QSize:
        key = id(item)
        found = self._item_hints.get(key)
        if found is None:
            found = item.sizeHint()
            self._item_hints[key] = found
        return found

    def _base_hint(self) -> QSize:
        if self._single_hint is None:
            hints = [self._cached_hint(item) for item in self._shown()]
            width = sum(hint.width() for hint in hints)
            width += self._spacing * max(0, len(hints) - 1)
            height = max((hint.height() for hint in hints), default=0)
            self._single_hint = QSize(width, height) + self._margins()
        return QSize(self._single_hint)

    def sizeHint(self) -> QSize:
        """All on one line - as tall as its lines are at its width now, so
        a widget of fixed height holding it is as tall as they are."""
        hint = self._base_hint()
        if 0 < self._placed < hint.width():
            hint.setHeight(self.heightForWidth(self._placed))
        return hint

    def minimumSize(self) -> QSize:
        if self._least is None:
            mins = [self._cached_min(item) for item in self._shown()]
            width = max((size.width() for size in mins), default=0)
            height = max((size.height() for size in mins), default=0)
            self._least = QSize(width, height) + self._margins()
        return QSize(self._least)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        old_hint_h = (
            self.sizeHint().height() if self._placed else self._base_hint().height()
        )
        height = self._lay_out(rect, place=True)
        self._heights[rect.width()] = height
        if rect.width() != self._placed and height != self._height_placed:
            self._placed, self._height_placed = rect.width(), height
            if self.sizeHint().height() != old_hint_h:
                self.invalidate()  # its size hint's height follows its lines
                self._heights[rect.width()] = height
        else:
            self._placed = rect.width()

    # -- the lines -----------------------------------------------------------

    def _margins(self) -> QSize:
        m = self.contentsMargins()
        return QSize(m.left() + m.right(), m.top() + m.bottom())

    def _shown(self) -> list[QLayoutItem]:
        """The items that take room: shown widgets, layouts (stretches
        take none until a line has room to spare)."""
        return [
            item
            for item in self._items
            if not item.isEmpty() and item.spacerItem() is None
        ]

    def _lay_out(self, rect: QRect, place: bool) -> int:
        """Places the items in `rect` (if `place`); its height either way."""
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        room = max(0, area.width())
        y = area.y()
        first = True
        spacing = self._spacing
        cached_min = self._cached_min
        cached_hint = self._cached_hint

        # Group items into wrapped lines while reusing per-pass item sizes.
        lines: list[tuple[list[QLayoutItem], list[QLayoutItem], dict[int, int]]] = []
        line: list[QLayoutItem] = []
        items: list[QLayoutItem] = []
        widths: dict[int, int] = {}
        used = 0
        for item in self._items:
            if item.spacerItem() is not None:
                line.append(item)
                continue
            if item.isEmpty():
                continue
            width = max(cached_min(item).width(), min(cached_hint(item).width(), room))
            if items and used + spacing + width > room:
                lines.append((line, items, widths))
                line = []
                items = []
                widths = {}
                used = 0
            used += width + (spacing if items else 0)
            line.append(item)
            items.append(item)
            widths[id(item)] = width
        if items:
            lines.append((line, items, widths))

        for line, items, widths in lines:
            # a stretch counts only between two of the line's items
            start = line.index(items[0])
            end = line.index(items[-1])
            active = line[start : end + 1]
            spacers = [i for i in active if i.spacerItem() is not None]
            spare = room - sum(widths.values()) - spacing * (len(items) - 1)
            stretched = [i for i in items if self._stretch.get(id(i))]
            extra = self._share(spare, spacers + stretched, line)
            tall = 0
            heights: dict[int, int] = {}
            for item in items:
                key = id(item)
                item_w = widths[key] + extra[key]
                widths[key] = item_w
                height = (
                    item.heightForWidth(item_w)
                    if item.hasHeightForWidth()
                    else cached_hint(item).height()
                )
                item_h = max(height, cached_min(item).height())
                heights[key] = item_h
                tall = max(tall, item_h)
            if not first:
                y += self._line_spacing
            first = False
            if place:
                x = area.x()
                if self._right and not any(extra.values()):
                    x += max(0, spare)
                for item in active:
                    if item.spacerItem() is not None:
                        x += extra[id(item)]
                        continue
                    if item.isEmpty():
                        continue
                    key = id(item)
                    width, height = widths[key], heights[key]
                    top = y + (tall - height) // 2
                    if item.alignment() & Qt.AlignmentFlag.AlignTop:
                        top = y
                    item.setGeometry(QRect(x, top, width, height))
                    x += width + spacing
            y += tall
        return y - area.y() + m.top() + m.bottom()

    def _share(
        self, spare: int, takers: list[QLayoutItem], line: list[QLayoutItem]
    ) -> dict[int, int]:
        """A line's `spare` room, given out to `takers` by their stretch, as
        a QHBoxLayout does: an item no wider than its maximum, what it
        can't take going to the stretches."""
        extra = {id(i): 0 for i in line}
        left = [i for i in takers if self._stretch.get(id(i))]
        while spare > 0 and left:
            total = sum(self._stretch[id(i)] for i in left)
            given, full = 0, []
            for item in left:
                part = spare * self._stretch[id(item)] // total
                if item.spacerItem() is None:
                    most = item.maximumSize().width() - item.sizeHint().width()
                    room = max(0, most - extra[id(item)])
                    if part >= room:
                        part = room
                        full.append(item)
                extra[id(item)] += part
                given += part
            spare -= given
            left = [i for i in left if i not in full]
            if not full:  # all given but the rounding's few px: to the last
                if left:
                    extra[id(left[-1])] += spare
                break
        return extra


class Segmented(QFrame):
    """A row of choices, one at a time - a handful that should all stay in
    view rather than in a dropdown. Each choice is a Tab stop: the one-at-a-
    time rule is kept here, not by an exclusive button group (which Qt
    makes a single Tab stop, reached only at its checked choice). Its
    choices wrap onto a second line where the room runs out (`Flow`), as
    in a long language at the main window's narrowest."""

    changed = Signal(object)

    def __init__(
        self, options: Sequence[tuple[object, str]], value: object = None
    ) -> None:
        super().__init__()
        self.setProperty("segmented", True)  # its name is free for tests
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        # as wide as its choices on one line at most; narrower, they wrap
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self._values = [v for v, _ in options]
        row = Flow(self, spacing=2, line_spacing=2)
        row.setContentsMargins(3, 3, 3, 3)
        self.buttons: list[QPushButton] = []
        for index, (_, text) in enumerate(options):
            button = self._make_button(text)
            button.setCheckable(True)
            # Keep platform styles (e.g. Windows 11 Light) from painting a native
            # bevel box if a stylesheet rule ever falls through on a child button.
            button.setFlat(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(lambda _=False, i=index: self._clicked(i))
            self.buttons.append(button)
            row.addWidget(button)
        self.set_value(value)

    def showEvent(self, event: QShowEvent) -> None:
        """Measure polished buttons before the first visible layout settles."""
        super().showEvent(event)
        self._remeasure_buttons()

    def resizeEvent(self, event: QResizeEvent) -> None:
        """Keep a wrapped row tall enough after each width reflow."""
        super().resizeEvent(event)
        self._remeasure_buttons()

    def _make_button(self, text: str) -> QPushButton:
        return QPushButton(text)

    def changeEvent(self, event: QEvent) -> None:
        """Remeasure the fixed-height frame after its buttons are restyled."""
        super().changeEvent(event)
        if event.type() is QEvent.Type.StyleChange:
            # A parent's style reaches this frame before it reaches the buttons.
            # Measure on the next event-loop turn, once their new hints are known.
            single_shot_weak(0, self, Segmented._remeasure_after_style)

    def _remeasure_after_style(self) -> None:
        self._remeasure_buttons()

    def _remeasure_buttons(self) -> None:
        if (row := self.layout()) is None:
            return
        # A platform style can change a button's hint when it is polished,
        # without sending this already-measured parent a StyleChange.  Ask the
        # real buttons after polish, rather than trusting Flow's construction-
        # time cache.  Include the frame around the layout's contents.
        for button in self.buttons:
            button.ensurePolished()
        row.invalidate()
        width = max(0, self.contentsRect().width())
        required = (
            max(
                row.minimumSize().height(),
                row.sizeHint().height(),
                row.heightForWidth(width),
            )
            + 2 * self.frameWidth()
        )
        if self.minimumHeight() != required:
            self.setMinimumHeight(required)
            self.updateGeometry()

    def _clicked(self, index: int) -> None:
        self.set_value(self._values[index])  # a click on the chosen one keeps it
        self.changed.emit(self._values[index])

    def button_for(self, value: object) -> QPushButton | None:
        """Return the button representing ``value``, when it is an option."""
        if value in self._values:
            return self.buttons[self._values.index(value)]
        return None

    def set_value(self, value: object) -> None:
        if value not in self._values:
            return
        chosen = self._values.index(value)
        for index, button in enumerate(self.buttons):
            button.setChecked(index == chosen)

    def value(self) -> object:
        for index, button in enumerate(self.buttons):
            if button.isChecked():
                return self._values[index]
        return None

    def choose(self, value: object) -> None:
        """Picks `value` as a click would."""
        self.buttons[self._values.index(value)].click()


def page_button(text: str, url: str, name: str) -> QPushButton:
    """Make a non-default button which opens one of the app's web pages.

    Papers open in the browser rather than being duplicated in the app, so the
    app and site cannot present different text. The button
    must never become Enter's default action: Consent once opened with focus on
    a page link, making Enter open the browser instead of continuing. Space and a
    click still activate the link.
    """
    button = QPushButton(text)
    button.setObjectName(name)
    button.setProperty("url", url)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setToolTip(QApplication.translate("Pages", "Opens in your browser"))
    button.setAutoDefault(False)
    button.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(url)))
    return button


def add_step(layout: QVBoxLayout, number: int) -> QLabel:
    """Add the quiet, screen-reader-visible position in the three-step run."""
    step = QLabel(
        QCoreApplication.translate("FirstRun", "Step {number} of 3").format(
            number=number
        )
    )
    step.setObjectName("first_run.step")
    step.setProperty("role", "Faint")
    layout.addWidget(step)
    return step


def add_back(dialog: QDialog, buttons: QDialogButtonBox) -> QPushButton:
    """Add the first-run Back button without making it the keyboard default."""
    back = buttons.addButton(
        QCoreApplication.translate("FirstRun", "Back"),
        QDialogButtonBox.ButtonRole.ResetRole,
    )
    back.setObjectName("first_run.back")
    back.setAutoDefault(False)
    back.setDefault(False)
    back.clicked.connect(lambda: dialog.done(BACK))
    back.hide()
    return back


def asked(dialog: QDialog, back: QPushButton, with_back: bool) -> int:
    """Show a first-run dialog with Back available when appropriate."""
    back.setVisible(with_back)
    if dialog.focusWidget() is back:
        back.clearFocus()
    return dialog.exec()
