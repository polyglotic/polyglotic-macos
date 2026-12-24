"""Shared widgets, layout helpers, and constants for Home."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence

from PySide6.QtCore import QEvent, QObject, QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import form, style, wheel
from polyglotic_desktop.ui_next.kit.controls import Card, WrapButton, label
from polyglotic_desktop.ui_next.kit.glyphs import Glyph, icon, paint
from polyglotic_desktop.ui_next.kit.languages import language_name

COLUMN = 720
MARGIN = 24
PANEL_GAP = 12
HOME_PAIR_WIDTH = 610
REFRESH_MS = 3000
NOTICE_ON_HOME_MS = 120_000
TICK_MS = 1000
MAINTENANCE_CHECK_MS = 30_000
MAX_LABEL = 40
NAME_LEAST = 96
WAVE_SIDE = 16
WAVE_FRAME_MS = 450
START_HEIGHT = 40

KEYS_THAT_CLICK = frozenset(
    {Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Select}
)


def wrapped_policy() -> QSizePolicy:
    policy = QSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
    policy.setHeightForWidth(True)
    return policy


def hbox(
    *items: form.Item,
    spacing: int | None = None,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
) -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(*margins)
    if spacing is not None:
        row.setSpacing(spacing)
    return form.fill(row, *items)


def _dress_button[B: QPushButton](
    button: B, kind: str | None, tip: str = "", name: str = ""
) -> B:
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    if name:
        button.setObjectName(name)
    if kind:
        button.setProperty("kind", kind)
    if tip:
        button.setToolTip(tip)
    return button


def make_button(
    text: str, kind: str | None = None, tip: str = "", name: str = ""
) -> QPushButton:
    return _dress_button(QPushButton(text), kind, tip, name)


def make_wrap_button(text: str, kind: str | None = None, name: str = "") -> WrapButton:
    return _dress_button(WrapButton(text), kind, name=name)


def bind_action_button(text: str, action: QAction) -> QPushButton:
    button = make_button(text)
    button.setCheckable(True)
    button.setChecked(action.isChecked())
    button.toggled.connect(action.setChecked)
    action.toggled.connect(button.setChecked)
    return button


def set_button_kind(button: QPushButton, kind: str) -> None:
    if button.property("kind") == kind:
        return
    button.setProperty("kind", kind)
    widget_style = button.style()
    widget_style.unpolish(button)
    widget_style.polish(button)
    button.update()


def tile_icon(glyph: Glyph, token: str) -> QLabel:
    shown = QLabel()
    side = style.px(16)
    shown.setPixmap(icon(glyph, style.current()[token], side).pixmap(side, side))
    return shown


def panel_card() -> Card:
    return form.named(Card(), homePanel=True)


def notice_card(
    text: str,
    buttons: tuple[QPushButton, ...],
    *,
    role: str | None = None,
    detail: str | None = None,
    object_name: str | None = None,
) -> tuple[Card, QLabel]:
    """Build a quiet single-row notice Card with optional explanatory line."""
    card = form.named(Card(), object_name or "")
    heading = label(text, role, wrap=True)
    row = hbox(spacing=8)
    row.addWidget(heading, 1)
    card.add(form.fill(row, *buttons))
    if detail:
        card.add(label(detail, "Faint", wrap=True))
    return card, heading


def hotkey_works(action: QAction) -> bool:
    """Return True when ``action`` holds an active shortcut on this machine."""
    return not action.shortcut().isEmpty()


def _unset_modifiers() -> Sequence[str]:
    raise RuntimeError("home_parts.widgets requires ui_next.home")


_own_modifiers_fn: Callable[[], Sequence[str]] = _unset_modifiers


def own_hotkey(action: QAction, letter: str) -> bool:
    """Return True when ``action`` still uses the app's default modifier + ``letter``."""
    own = QKeySequence("+".join([*_own_modifiers_fn(), letter]))
    return hotkey_works(action) and action.shortcut() == own


class OneClick(QObject):
    """Ignore the second click of a rapid double-click on moving picker buttons."""

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        where: Callable[[], QPoint] = QCursor.pos,
    ) -> None:
        super().__init__()
        self.clock = clock
        self.where = where
        self._last: tuple[float, QPoint] | None = None
        self._by_keyboard = False

    def watch(self, button: QWidget) -> None:
        button.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(event, QKeyEvent) and event.key() in KEYS_THAT_CLICK:
            self._by_keyboard = True
        elif event.type() in (
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
        ):
            self._by_keyboard = False
        return False

    def __call__(self, then: Callable[[], None]) -> None:
        by_keyboard, self._by_keyboard = self._by_keyboard, False
        if by_keyboard:
            self._last = None
            then()
            return
        now, at = self.clock(), self.where()
        hints = QGuiApplication.styleHints()
        if self._last is not None:
            then_, there = self._last
            soon = now - then_ < hints.mouseDoubleClickInterval() / 1000
            near = (at - there).manhattanLength() <= hints.mouseDoubleClickDistance()
            if soon and near:
                return
        self._last = (now, at)
        then()


class Page(QScrollArea):
    """Scrolling column of cards capped at ``width`` logical px and centred."""

    def __init__(self, title: str, width: int = COLUMN) -> None:
        super().__init__()
        self.setObjectName("Page")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        inner = form.named(QWidget(), "Page")
        row = QHBoxLayout(inner)
        row.setContentsMargins(MARGIN, MARGIN, MARGIN, MARGIN)
        self._row = row
        row.addStretch(1)
        column = QWidget()
        column.setMaximumWidth(style.px(width))
        self._column, self._width = column, width
        column.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        row.addWidget(column, 1000)
        row.addStretch(1)
        self.content = form.column(column, spacing=32)
        self.content.addWidget(label(title, "PageTitle"))
        self.setWidget(inner)
        wheel.guard(self)
        self.verticalScrollBar().rangeChanged.connect(self._keep_gutter)
        self._keep_gutter()

    def _keep_gutter(self) -> None:
        bar = self.verticalScrollBar()
        spare = 0 if bar.maximum() > bar.minimum() else bar.sizeHint().width()
        margins = self._row.contentsMargins()
        if margins.right() != MARGIN + spare:
            margins.setRight(MARGIN + spare)
            self._row.setContentsMargins(margins)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.StyleChange:
            self.fit_column()
            self._keep_gutter()

    def fit_column(self) -> None:
        self._column.setMaximumWidth(style.px(self._width))


class PlayingWave(QWidget):
    """Animated speaker icon for a playing source (static under reduced motion)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(style.px(WAVE_SIDE), style.px(WAVE_SIDE))
        self.frame = Glyph.SPEAKER
        self.timer = QTimer(self, interval=WAVE_FRAME_MS)
        self.timer.timeout.connect(self.advance)

    def advance(self) -> None:
        self.frame = Glyph.SPEAKING if self.frame is Glyph.SPEAKER else Glyph.SPEAKER
        self.update()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        hints = QGuiApplication.styleHints()  # held: its accessibility() is its child
        preference = hints.accessibility().motionPreference()
        if preference is not Qt.MotionPreference.ReducedMotion:
            self.timer.start()

    def hideEvent(self, event: QHideEvent) -> None:
        self.timer.stop()
        super().hideEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        paint(
            painter, self.frame, QRectF(self.rect()), QColor(style.current()["ACCENT"])
        )
        painter.end()


class HomePanelPair(QWidget):
    """Pair supporting cards side by side when wide enough, otherwise stack."""

    def __init__(self, first: QWidget, second: QWidget) -> None:
        super().__init__()
        self.panels = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.panels.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.panels.setContentsMargins(0, 0, 0, 0)
        self.panels.setSpacing(PANEL_GAP)
        self.panels.addWidget(first, 1)
        self.panels.addWidget(second, 1)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        direction = (
            QBoxLayout.Direction.LeftToRight
            if event.size().width() >= style.px(HOME_PAIR_WIDTH)
            else QBoxLayout.Direction.TopToBottom
        )
        if direction != self.panels.direction():
            self.panels.setDirection(direction)


class _RecentSessionRow(QPushButton):
    """Reusable Recent row sized to its wrapped title and metadata."""

    def __init__(self, name: str, on_open: Callable[[str], None]) -> None:
        super().__init__()
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.session_id: str | None = None
        self._languages: tuple[str, ...] = ()
        self.language_tags: list[QLabel] = []
        form.named(self, name, lastSessionRow=True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(
            lambda: on_open(self.session_id) if self.session_id else None
        )
        self._head_row = hbox(spacing=6)
        self.title_label = label("", "RowTitle", wrap=True, copyable=False)
        self.title_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._head_row.addWidget(self.title_label, 1)
        self.meta_label = label("", "Dim", wrap=True, copyable=False)
        self.meta_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        form.fill(
            form.column(self, margins=(12, 8, 12, 8), spacing=2),
            self._head_row,
            self.meta_label,
        )

    def _size_for(self, *, minimum: bool) -> QSize:
        layout = self.layout()
        if layout is None:
            return super().minimumSizeHint() if minimum else super().sizeHint()
        hint = layout.sizeHint()
        width = self.width() if self.isVisible() and self.width() > 0 else hint.width()
        height = (
            layout.heightForWidth(max(1, width))
            if layout.hasHeightForWidth()
            else hint.height()
        )
        base_w = layout.minimumSize().width() if minimum else hint.width()
        return QSize(base_w, height)

    def sizeHint(self) -> QSize:
        return self._size_for(minimum=False)

    def minimumSizeHint(self) -> QSize:
        return self._size_for(minimum=True)

    def hasHeightForWidth(self) -> bool:
        layout = self.layout()
        return layout.hasHeightForWidth() if layout is not None else False

    def heightForWidth(self, width: int) -> int:
        layout = self.layout()
        if layout is not None and layout.hasHeightForWidth():
            return layout.heightForWidth(width)
        return super().heightForWidth(width)

    def _set_languages(self, languages: tuple[str, ...]) -> None:
        if languages == self._languages:
            return
        self._languages = languages
        while self.language_tags:
            tag = self.language_tags.pop()
            self._head_row.removeWidget(tag)
            tag.hide()
            tag.deleteLater()
        if not languages:
            return
        from polyglotic_desktop.ui_next.language_tags import (
            LanguageTag,
            spoken_tag_text,
        )

        for code in languages:
            text = spoken_tag_text(code) or language_name(code)
            if not text:
                continue
            tag = LanguageTag(code, text, self)
            tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            self._head_row.addWidget(tag, 0, Qt.AlignmentFlag.AlignVCenter)
            self.language_tags.append(tag)

    def show_row(
        self,
        session_id: str,
        title: str,
        meta: str,
        accessible: str,
        *,
        languages: tuple[str, ...] = (),
    ) -> None:
        self.session_id = session_id
        self.title_label.setText(title)
        self._set_languages(languages)
        self.meta_label.setText(meta or " ")
        self.setAccessibleName(accessible)
        self.show()

    def clear_row(self) -> None:
        self.session_id = None
        self._set_languages(())
        self.hide()
