"""Minimal declarative form and row primitives built on kit.controls."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Self

from PySide6.QtCore import QEvent, QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QHBoxLayout,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next.kit.controls import (
    INSET,
    Card,
    Flow,
    Measured,
    Segmented,
    label,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QChildEvent
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QComboBox, QLabel, QLayout, QScrollArea

type Item = QWidget | QLayout | int | None


def named[W: QWidget](
    widget: W, name: str = "", spoken: str = "", **props: object
) -> W:
    """Apply objectName, accessibleName, and Qt dynamic properties in place."""
    if name:
        widget.setObjectName(name)
    if spoken:
        widget.setAccessibleName(spoken)
    for key, value in props.items():
        widget.setProperty(key, value)
    return widget


def fill[L: QBoxLayout](layout: L, *items: Item) -> L:
    """Append widgets, layouts, stretches (int), or skipped Nones in order."""
    for item in items:
        if item is None:
            continue
        if isinstance(item, int):
            layout.addStretch(item)
        elif isinstance(item, QWidget):
            layout.addWidget(item)
        else:
            layout.addLayout(item)
    return layout


def card(title: str, *items: QWidget | QLayout | None, subtitle: str = "") -> Card:
    """Create a Card with its contents, preserving objectName == 'Card'."""
    built = Card(title, subtitle)
    for item in items:
        if item is not None:
            built.add(item)
    return built


def action_view(action: QAction, kind: str = "") -> QPushButton:
    """Create a button mirroring a QAction's text, enabled, and visible state."""
    button = named(QPushButton(action.text()), action.objectName())
    if kind:
        button.setProperty("kind", kind)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(action.trigger)

    def sync() -> None:
        button.setText(action.text())
        button.setVisible(action.isVisible())
        button.setEnabled(action.isEnabled())

    action.changed.connect(sync)
    return button


def say(target: QLabel, text: str) -> None:
    """Set label text and hide when empty; skip redundant updates."""
    if target.text() != text:
        target.setText(text)
    if target.isHidden() != (not text):
        target.setHidden(not text)


class Bound[V]:
    """Applies a view to widgets, touching only rules whose selected value changed."""

    def __init__(self) -> None:
        self._rules: list[Callable[[V, bool], None]] = []

    def on[S](self, select: Callable[[V], S], *apply: Callable[[S], object]) -> Self:
        seen: list[S] = []

        def rule(view: V, force: bool) -> None:
            value = select(view)
            if not force and seen and seen[0] == value:
                return
            seen[:] = [value]
            for each in apply:
                each(value)

        self._rules.append(rule)
        return self

    def show(self, view: V, *, force: bool = False) -> None:
        for rule in self._rules:
            rule(view, force)


def segmented(
    choices: Sequence[tuple[str, str]],
    name: str = "",
    spoken: str = "",
    *,
    initial: str | None = None,
    on_change: Callable[[str], object] | None = None,
) -> Segmented:
    """Create a named, accessible Segmented control wired to an optional callback."""
    widget = named(Segmented(list(choices), initial), name, spoken)
    if on_change is not None:
        widget.changed.connect(lambda value: on_change(str(value)))
    return widget


def note(
    text: str = "",
    name: str = "",
    role: str = "Faint",
    *,
    wrap: bool = True,
    hidden: bool = False,
) -> Measured:
    """Create a labelled note with optional objectName and initial visibility."""
    widget = named(label(text, role, wrap=wrap), name)
    if hidden:
        widget.setHidden(True)
    return widget


def column(
    parent: QWidget | None = None,
    *,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int | None = None,
) -> QVBoxLayout:
    """Create a QVBoxLayout with tight margins and optional spacing."""
    layout = QVBoxLayout(parent) if parent is not None else QVBoxLayout()
    layout.setContentsMargins(*margins)
    if spacing is not None:
        layout.setSpacing(spacing)
    return layout


def row(
    *items: Item,
    parent: QWidget | None = None,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 8,
) -> QHBoxLayout:
    """Create a QHBoxLayout with tight margins, spacing, and filled items."""
    layout = QHBoxLayout(parent) if parent is not None else QHBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return fill(layout, *items)


def line(*items: QWidget, inset: bool = True, spacing: int | None = None) -> Flow:
    """Pack widgets into a wrapping Flow row with optional horizontal inset."""
    row = Flow(spacing=spacing) if spacing is not None else Flow()
    if inset:
        row.setContentsMargins(INSET, 0, INSET, 0)
    for item in items:
        row.addWidget(item)
    return row


def title_line(
    card: Card, control: QWidget, *, expand: bool = False, info: QWidget | None = None
) -> None:
    """Place `control` (and optional `info` button) beside `card.title`."""
    assert card.title is not None
    card.column.removeWidget(card.title)
    row = line(card.title, *((info,) if info is not None else ()))
    if not expand:
        row.add_stretch()
    row.add_widget(control, stretch=int(expand))
    card.column.insertLayout(0, row)
    if card.subtitle is not None:
        card.subtitle.setContentsMargins(INSET, 0, INSET, 0)


def ghost(text: str, name: str) -> QToolButton:
    """Create a ghost QToolButton suitable for setDefaultAction or click."""
    button = named(QToolButton(), name, kind="ghost")
    button.setText(text)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def choose_data(combo: QComboBox, data: object) -> None:
    """Select the item matching `data` without emitting change signals."""
    with QSignalBlocker(combo):
        combo.setCurrentIndex(max(0, combo.findData(data)))


def follow(
    owner: QWidget,
    subscribe: Callable[[Callable[[], None]], Callable[[], None]],
    sync: Callable[[], None],
) -> None:
    """Subscribe `sync` and unsubscribe automatically when `owner` is destroyed."""
    stop = subscribe(sync)
    owner.destroyed.connect(lambda *_: stop())


def fit_body_to_screen(
    window: QWidget,
    body: QWidget,
    frame_px: int,
    size_body: Callable[[int], int],
) -> bool:
    """Size `body` and `window` to fit the current screen height; True if resized."""
    screen, layout = window.screen(), window.layout()
    if screen is None or layout is None:
        return False
    body.setFixedHeight(0)
    layout.invalidate()
    rest = layout.totalHeightForWidth(window.width())
    if rest < 0:
        rest = layout.totalSizeHint().height()
    room = screen.availableGeometry().height() - frame_px - rest
    body.setFixedHeight(size_body(room))
    layout.invalidate()
    total = layout.totalHeightForWidth(window.width())
    if total < 0:
        total = layout.totalSizeHint().height()
    window.setMinimumHeight(total)
    if window.height() != total:
        window.resize(window.width(), total)
    return True


@dataclass(frozen=True, slots=True)
class Lazy:
    part: QWidget
    shown: Callable[[], bool]


class SheetParts:
    """Styles a page's visible parts; hidden ones wait until revealed."""

    def __init__(
        self,
        page: QScrollArea,
        always: Callable[[], Iterable[QWidget]],
        lazy: Sequence[Lazy] = (),
        *,
        skip: Callable[[QWidget], bool] | None = None,
    ) -> None:
        self._page, self._always, self._lazy, self._skip, self.sheet = (
            page,
            always,
            tuple(lazy),
            skip,
            "",
        )

    def use(self, sheet: str) -> None:
        if sheet == self.sheet:
            return
        self.sheet = sheet
        # Leave page, viewport, and body transparent so MainWindow's BG shows
        # through; setPalette() on the page cascades Polish into collapsed QMenus.
        self._page.setAutoFillBackground(False)
        (view := self._page.viewport()).setAutoFillBackground(False)
        if (body := self._page.widget()) is not None:
            body.setAutoFillBackground(False)
        for child in (*self._page.children(), *self._always()):
            if (
                isinstance(child, QWidget)
                and child is not view
                and (self._skip is None or not self._skip(child))
            ):
                self.reveal(child)
        for each in self._lazy:
            if each.shown():
                self.reveal(each.part)
        QApplication.postEvent(self._page, QEvent(QEvent.Type.StyleChange))

    def reveal(self, part: QWidget) -> None:
        """Style a stale part. Call before setVisible(True)."""
        if self.sheet and part.styleSheet() != self.sheet:
            part.setStyleSheet(self.sheet)

    def adopt(self, event: QChildEvent) -> None:
        """Style a dialog parented to the page."""
        c = event.child()
        if (
            event.type() == QEvent.Type.ChildPolished
            and isinstance(c, QWidget)
            and c.isWindow()
            and not c.styleSheet()
        ):
            self.reveal(c)
