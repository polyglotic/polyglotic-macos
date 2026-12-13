"""What a caption window's strip buttons do, said on hover (polyglotic-hq
395: "hovering caption nav bar icons should say what they do").

Qt shows a widget's tooltip only while its window, or a window above it,
is the active one (`QApplication`'s tooltip timer asks `isActiveWindow`),
and a caption window never is: it never takes the focus
(`Qt.WindowDoesNotAcceptFocus`), so a full-screen game keeps it. Its
buttons' tooltips were never shown. So the strip has a hover label of its
own (`HoverLabel`): shown `REST_MS` after the mouse comes to rest on a
button - at once when it moves from one button to the next - with the
button's own tooltip (in the interface language, at the app's text
size), and gone when the mouse leaves or presses.

It never takes the focus and lets clicks through, like the window. It
sits just above the window, clear of the captions; only when the window
is at the top of its screen does it go under the strip, over the
captions, and then for `OVER_CAPTIONS_MS` at most.
"""

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFocusEvent,
    QGuiApplication,
    QMouseEvent,
    QResizeEvent,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QToolButton, QWidget

from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.views.caption_window import NOTICE_KEYCAP_GAP_PX

REST_MS = 500
"""How long the mouse rests on a button before its label shows (Qt's own
tooltips wait 700 ms)."""
SHOWN_MS = 10000
"""The longest a label stays above the window - long enough to read the
longest (Fill the width's)."""
OVER_CAPTIONS_MS = 3000
"""The longest a label stays over the captions (a window at the top of
its screen has no room above it)."""
TEXT = "#e9ecf2"
"""The caption windows' words (`caption_window.TEXT`): on its own dark panel."""
GAP = 4
WIDEST = 360
"""A label wider than this, in pixels at 100 % text size, wraps."""
"""Pixels between the label and the window (or the strip)."""
TipText = Callable[[QPoint], str]
"""A widget's label at a point in it (a button's is the same everywhere)."""


def tip_place(
    size: tuple[int, int],
    button: QRect,
    window: QRect,
    area: QRect,
    *,
    near_button: bool = False,
) -> tuple[QRect, bool]:
    """Where a label of `size` (width, height) goes for `button` (on the
    screen) on `window` (its window's frame, on the screen) inside `area`
    (the screen's work area): centred over the button, just above the
    window (or directly above `button` when `near_button` is True) - or, with
    no room there, just under the button, over the captions (the second value,
    True). Never off the screen."""
    width, height = size
    x = button.center().x() - width // 2
    x = max(area.left(), min(x, area.right() + 1 - width))
    anchor_top = button.top() if near_button else window.top()
    above = anchor_top - GAP - height
    if above >= area.top():
        return QRect(x, above, width, height), near_button
    below = min(button.bottom() + 1 + GAP, area.bottom() + 1 - height)
    return QRect(x, below, width, height), True


def label_style() -> str:
    """The label's look, at the text size now: the caption windows' notice
    colours, opaque, so it reads over any game or video."""
    return (
        f"background: rgb(25,29,36); color: {TEXT}; border: 1px solid #3a4150;"
        f" border-radius: 6px; padding: 4px 8px; font-size: {style.px(12)}px;"
    )


class HoverLabel(QLabel):
    """The label itself: on top of everything, never active, never in the
    mouse's way."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(
            parent,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setObjectName("strip_tip")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setWordWrap(True)
        self.over_captions = False
        """Whether it's shown under the strip, over the captions."""


class StripTips(QObject):
    """Hover labels for the buttons of one window's strip (`watch`)."""

    def __init__(self, owner: QWidget) -> None:
        super().__init__(owner)
        self.label = HoverLabel(owner)
        self.texts: dict[QWidget, TipText] = {}
        self._near: set[QWidget] = set()
        self.over: QWidget | None = None
        """The watched widget the mouse is on, or None."""
        self.at = QPoint()
        """Where the mouse is on it."""
        self._rest = QTimer(self, singleShot=True, interval=REST_MS)
        self._rest.timeout.connect(self._show)
        self._gone = QTimer(self, singleShot=True)
        self._gone.timeout.connect(self.hide)

    def watch(
        self, widget: QWidget, text: TipText | None = None, *, near: bool = False
    ) -> None:
        """Say `widget`'s `text` on hover - by default its action's tooltip
        (a strip button's) or its own, read each time, so a changed tip
        (Stop captioning's app, word links turned off) is the one said."""
        self.texts[widget] = text or partial(_tooltip_at, widget)
        if near:
            self._near.add(widget)
        widget.installEventFilter(self)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if not isinstance(watched, QWidget) or watched not in self.texts:
            return False
        kind = event.type()
        if kind is QEvent.Type.ToolTip:
            return True  # Qt's own, should the window ever be active: ours instead
        if isinstance(event, (QEnterEvent, QMouseEvent)):
            self.at = event.position().toPoint()
        if kind is QEvent.Type.Enter:
            self.over = watched
            if self.label.isVisible():
                self._show()  # from one button to the next: at once
            else:
                self._rest.start()
        elif (
            kind is QEvent.Type.FocusIn
            and isinstance(event, QFocusEvent)
            and event.reason()
            in (
                Qt.FocusReason.TabFocusReason,
                Qt.FocusReason.BacktabFocusReason,
                Qt.FocusReason.ShortcutFocusReason,
                Qt.FocusReason.OtherFocusReason,
            )
        ):
            self.over = watched
            self.at = watched.rect().center()
            self._rest.stop()
            self._show()
        elif kind is QEvent.Type.MouseMove and watched is self.over:
            if self.label.isVisible():
                self._show()  # a widget whose tip depends on the place (the label's mic)
        elif (
            kind in (QEvent.Type.Leave, QEvent.Type.Hide, QEvent.Type.FocusOut)
            and watched is self.over
        ):
            self.over = None
            self.hide()
        elif kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            self.hide()
        return False

    def _show(self) -> None:
        widget = self.over
        if widget is None or not widget.isVisible():
            return
        text = self.texts[widget](self.at)
        if not text:
            self.hide()
            return
        label = self.label
        label.setStyleSheet(label_style())
        label.setText(text)
        fit(label, style.px(WIDEST))
        button = QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())
        window = widget.window().frameGeometry()
        screen = widget.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else window
        place, over = tip_place(
            (label.width(), label.height()),
            button,
            window,
            area,
            near_button=widget in self._near,
        )
        label.over_captions = over
        label.setGeometry(place)
        label.show()
        label.raise_()
        self._gone.start(OVER_CAPTIONS_MS if over else SHOWN_MS)

    def hide(self) -> None:
        self._rest.stop()
        self._gone.stop()
        self.label.hide()


def fit(label: QLabel, widest: int) -> None:
    """`label` on one line, or wrapped at `widest` pixels if that's wider."""
    label.setWordWrap(False)
    label.ensurePolished()
    hint = label.sizeHint()
    if hint.width() <= widest:
        label.resize(hint)
        return
    label.setWordWrap(True)
    label.resize(widest, label.heightForWidth(widest))


def _tooltip_at(widget: QWidget, _at: QPoint) -> str:
    return tooltip_of(widget)


def tooltip_of(widget: QWidget) -> str:
    """A strip button's tooltip: its action's, or its own."""
    if isinstance(widget, QToolButton) and widget.defaultAction() is not None:
        return widget.defaultAction().toolTip()
    return widget.toolTip()


_KEYCAP_RADIUS_PX = 3
_KEYCAP_TEXT_PX = 12
_NOTICE_INSET_X = 13  # 1 px border + 12 px horizontal padding from notice_style()


def notice_keycap_style() -> str:
    """Keycap styling inside the dark notice pill, matching LivePill.keycap."""
    ink = QColor(TEXT)
    rgb = f"{ink.red()},{ink.green()},{ink.blue()}"
    return (
        f"color: {TEXT}; background: rgba({rgb},24);"
        f" border: 1px solid rgba({rgb},95);"
        f" border-radius: {_KEYCAP_RADIUS_PX}px; padding: 0px 4px;"
        f" font-size: {style.px(_KEYCAP_TEXT_PX)}px; font-weight: 400;"
    )


class NoticeLabel(QLabel):
    """A caption window's notice pill with an optional trailing keycap."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._key = ""
        self._base_sheet = ""
        self.keycap = QLabel(self)
        self.keycap.setObjectName("notice.keycap")
        self.keycap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.keycap.hide()

    def setStyleSheet(self, sheet: str) -> None:
        self._base_sheet = sheet
        self.keycap.setStyleSheet(notice_keycap_style())
        self._sync_keycap()

    def set_key(self, key: str) -> None:
        if key == self._key:
            return
        self._key = key
        self.keycap.setText(key)
        self.keycap.setVisible(bool(key))
        self._sync_keycap()

    def key(self) -> str:
        return self._key

    def _sync_keycap(self) -> None:
        self.setProperty("fitted", None)
        if not self._key:
            super().setStyleSheet(self._base_sheet)
            return
        self.keycap.ensurePolished()
        self.keycap.adjustSize()
        extra = style.px(NOTICE_KEYCAP_GAP_PX.value) + self.keycap.width()
        side = (
            "padding-left"
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            else "padding-right"
        )
        super().setStyleSheet(f"{self._base_sheet} {side}: {12 + extra}px;")
        self._place_keycap()

    def _place_keycap(self) -> None:
        if not self._key:
            return
        w, h = self.keycap.width(), self.keycap.height()
        x = (
            _NOTICE_INSET_X
            if self.layoutDirection() == Qt.LayoutDirection.RightToLeft
            else max(0, self.width() - _NOTICE_INSET_X - w)
        )
        self.keycap.move(x, max(0, (self.height() - h) // 2))

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        if self._key:
            hint.setHeight(max(hint.height(), self.keycap.height() + 6))
        return hint

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._place_keycap()


class KeptNoticeBar(QWidget):
    """Non-activating first-kept notice banner shared by W1 and W1j."""

    def __init__(
        self,
        parent: QWidget,
        prefix: str,
        text: str,
        change_label: str,
        ok_label: str,
        sheet: str,
        on_answer: Callable[[bool], None],
    ) -> None:
        super().__init__(parent)
        self.setObjectName(f"{prefix}.kept_notice")
        self.setStyleSheet(sheet)
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        self.label = QLabel(text)
        self.label.setWordWrap(True)
        row.addWidget(self.label, 1)
        self.change = QPushButton(change_label)
        self.change.setObjectName(f"{prefix}.kept_notice.change")
        self.ok = QPushButton(ok_label)
        self.ok.setObjectName(f"{prefix}.kept_notice.ok")
        for button in (self.change, self.ok):
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row.addWidget(self.change)
        row.addWidget(self.ok)
        self.change.clicked.connect(lambda: on_answer(True))
        self.ok.clicked.connect(lambda: on_answer(False))
        self.hide()

    def copy_texts_from(self, other: "KeptNoticeBar") -> None:
        self.label.setText(other.label.text())
        self.change.setText(other.change.text())
        self.ok.setText(other.ok.text())

    def place_in(self, caption: QRect) -> None:
        layout = self.layout()
        assert layout is not None
        width = min(self.sizeHint().width(), max(1, caption.width() - 8))
        height = max(layout.totalHeightForWidth(width), self.minimumSizeHint().height())
        self.setGeometry(
            caption.x() + (caption.width() - width) // 2, caption.y() + 4, width, height
        )
        self.raise_()
