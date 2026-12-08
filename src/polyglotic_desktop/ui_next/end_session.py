"""The quiet card left over captions when a listening session ends."""

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next import style

END_CARD_SEC = tunable(
    "history.end_card",
    12.0,
    "seconds",
    (5.0, 30.0),
    source="1137: enough time to read the session result and undo Don't keep",
)


def _tr(text: str) -> str:
    return QApplication.translate("EndSessionCard", text)


def _trn(text: str, count: int) -> str:
    return QApplication.translate("EndSessionCard", text, None, count)


class EndSessionCard(QFrame):
    """A non-focusing overlay; deletion is committed only when it leaves."""

    def __init__(
        self,
        parent: QWidget,
        captions: int,
        *,
        kept: bool,
        delete: Callable[[], None],
    ) -> None:
        super().__init__(parent)
        self.setObjectName("caption.end_session")
        theme = style.current()
        self.setStyleSheet(
            style.stylesheet(theme)
            + f"""
QFrame#caption\\.end_session {{ background: {theme["BG"]}; }}
QPushButton[kind="inline"] {{
    color: {theme["TEXT_DIM"]}; background: transparent; border: none;
    border-bottom: 1px solid transparent; padding: 0;
}}
QPushButton[kind="inline"]:hover, QPushButton[kind="inline"]:focus {{
    color: {theme["TEXT"]}; background: transparent;
    border-bottom: 1px solid {theme["TEXT"]};
}}
"""
        )
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._delete = delete
        self._discard = False
        self._quiet_row: QWidget | None = None
        parent.installEventFilter(self)
        self.setGeometry(parent.rect())

        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        count = QLabel(_trn("%n caption(s)", captions), self)
        count.setObjectName("caption.end_session.count")
        count.setAlignment(Qt.AlignmentFlag.AlignCenter)
        count.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        count.setWordWrap(True)
        layout.addWidget(count)

        self.line = QVBoxLayout()
        self.line.setSpacing(0)
        self.line.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(self.line)
        if kept:
            self._show_kept()
        else:
            message = QLabel(_tr("Not kept: this app is on your never-keep list"), self)
            message.setObjectName("caption.end_session.status")
            message.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            message.setWordWrap(True)
            self.line.addWidget(message)

        self._timer = QTimer(
            self, singleShot=True, interval=round(END_CARD_SEC.value * 1000)
        )
        self._timer.timeout.connect(self.finish)
        self._timer.start()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parent() and event.type() == QEvent.Type.Resize:
            parent = self.parentWidget()
            if parent is not None:
                self.setGeometry(parent.rect())
                self._layout_quiet_line()
        return super().eventFilter(watched, event)

    def _clear_line(self) -> None:
        while self.line.count():
            item = self.line.takeAt(0)
            if item is not None:
                widget = item.widget()
                if widget is not None:
                    widget.hide()
                    widget.deleteLater()

    def _quiet_line(
        self,
        status_text: str,
        action_text: str,
        action: Callable[[], None],
        name: str,
    ) -> None:
        """Put an indivisible separator/action after the whole status text."""
        self._clear_line()
        row = QWidget(self)
        row.setObjectName("caption.end_session.quiet_line")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)

        status = QLabel(status_text, row)
        status.setObjectName("caption.end_session.status")
        status.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row_layout.addWidget(status)

        action_group = QWidget(row)
        action_group.setObjectName("caption.end_session.action_group")
        action_layout = QHBoxLayout(action_group)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(6)
        separator = QLabel("·", action_group)
        separator.setObjectName("caption.end_session.separator")
        separator.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        action_layout.addWidget(separator)
        button = QPushButton(action_text, action_group)
        button.setObjectName(name)
        button.setProperty("kind", "inline")
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(action)
        action_layout.addWidget(button)
        row_layout.addWidget(action_group)
        self.line.addWidget(row, alignment=Qt.AlignmentFlag.AlignCenter)
        self._quiet_row = row
        self._layout_quiet_line()

    def _layout_quiet_line(self) -> None:
        # A narrow card wraps before the inseparable dot/action pair.  The
        # status remains a whole translated string, so a line never ends in a dot.
        row = self._quiet_row
        if row is None:
            return
        row_layout = row.layout()
        assert isinstance(row_layout, QBoxLayout)
        card_layout = self.layout()
        assert card_layout is not None
        margins = card_layout.contentsMargins()
        available = max(0, self.width() - margins.left() - margins.right())
        horizontal_width = 0
        for index in range(row_layout.count()):
            item = row_layout.itemAt(index)
            widget = item.widget() if item is not None else None
            if widget is not None:
                horizontal_width += widget.sizeHint().width()
        horizontal_width += row_layout.spacing() * max(0, row_layout.count() - 1)
        direction = (
            QBoxLayout.Direction.TopToBottom
            if horizontal_width > available
            else QBoxLayout.Direction.LeftToRight
        )
        row_layout.setDirection(direction)
        row_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _button(self, text: str, action: Callable[[], None], name: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setObjectName(name)
        button.setProperty("kind", "small")
        button.setMinimumWidth(button.sizeHint().width() + 24)
        button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button.clicked.connect(action)
        return button

    def _show_kept(self) -> None:
        self._quiet_line(
            _tr("Session kept in History"),
            _tr("Don't keep"),
            self.dont_keep,
            "caption.end_session.dont_keep",
        )

    def dont_keep(self) -> None:
        self._discard = True
        self._quiet_line(
            _tr("Not kept"),
            _tr("Undo"),
            self.undo,
            "caption.end_session.undo",
        )

    def undo(self) -> None:
        self._discard = False
        self._show_kept()

    def finish(self) -> None:
        if self._discard:
            self._delete()
            self._discard = False
        self.hide()
        parent = self.parent()
        if parent is not None:
            parent.removeEventFilter(self)
        self.deleteLater()
