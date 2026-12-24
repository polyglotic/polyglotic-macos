"""The quiet card left over captions when a listening session ends."""

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QRect, Qt, QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import form, style
from polyglotic_desktop.ui_next.kit.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.views.caption_window import END_CARD_SEC


def _tr(text: str) -> str:
    return QApplication.translate("EndSessionCard", text)


def _trn(text: str, count: int) -> str:
    return QApplication.translate("EndSessionCard", text, None, count)


def caption_area(parent: QWidget) -> QRect:
    """The captions' own rectangle, never an attached Side panel's."""
    return (
        parent.caption_rect() if isinstance(parent, CaptionTopLevel) else parent.rect()
    )


def _quiet_label(text: str, name: str, parent: QWidget) -> QLabel:
    lbl = form.named(QLabel(text, parent), name)
    lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    lbl.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    lbl.setWordWrap(True)
    return lbl


class EndSessionCard(QFrame):
    """A non-focusing overlay; deletion is committed only when it leaves."""

    def __init__(
        self,
        parent: QWidget,
        captions: int | None,
        *,
        kept: bool,
        delete: Callable[[], None],
        saved: int = 0,
        new_words: int = 0,
        review: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("caption.end_session")
        t = style.current()
        self.setStyleSheet(
            style.stylesheet(t)
            + f"""
QFrame#caption\\.end_session {{ background: {t["BG"]}; }}
QPushButton[kind="inline"] {{
    color: {t["TEXT_DIM"]}; background: transparent; border: none;
    border-bottom: 1px solid transparent; padding: 0;
}}
QPushButton[kind="inline"]:hover, QPushButton[kind="inline"]:focus {{
    color: {t["TEXT"]}; background: transparent;
    border-bottom: 1px solid {t["TEXT"]};
}}
"""
        )
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._delete = delete
        self._discard = False
        self._quiet_row: QWidget | None = None
        parent.installEventFilter(self)
        self.setGeometry(caption_area(parent))

        layout = form.column(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if captions is not None:
            layout.addWidget(
                _quiet_label(
                    _trn("%n caption(s)", captions), "caption.end_session.count", self
                )
            )
        if saved or new_words or review is not None:
            summary = QHBoxLayout()
            summary.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if saved or new_words:
                #: Two counts for the just-ended session, separated by a middle dot.
                text = _tr("{saved} · {new_words}").format(
                    saved=_trn("%n saved", saved),
                    new_words=_trn("%n new word(s)", new_words),
                )
                totals = form.named(QLabel(text, self), "caption.end_session.totals")
                totals.setAlignment(Qt.AlignmentFlag.AlignCenter)
                totals.setWordWrap(True)
                summary.addWidget(totals)
            if review is not None:
                summary.addWidget(
                    self._button(_tr("Review"), review, "caption.end_session.review")
                )
            layout.addLayout(summary)

        self.line = form.column(spacing=0)
        self.line.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(self.line)
        if kept:
            self._show_kept()
        else:
            message = _quiet_label(
                self.never_keep_reason(), "caption.end_session.status", self
            )
            message.setAlignment(
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
            )
            self.line.addWidget(message)

        self._timer = QTimer(
            self, singleShot=True, interval=round(END_CARD_SEC.value * 1000)
        )
        self._timer.timeout.connect(self.finish)
        self._timer.start()

    @staticmethod
    def never_keep_reason() -> str:
        return _tr("Not kept: this app is on your never-keep list")

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.parent():
            kind = event.type()
            if kind is QEvent.Type.Close:
                self._timer.stop()
                watched.removeEventFilter(self)
                return super().eventFilter(watched, event)
            if (
                kind in (QEvent.Type.Resize, QEvent.Type.Move)
                and (parent := self.parentWidget()) is not None
            ):
                area = caption_area(parent)
                if area != self.geometry():
                    resized = area.size() != self.size()
                    self.setGeometry(area)
                    if resized:
                        self._layout_quiet_line()
        return super().eventFilter(watched, event)

    def _clear_line(self) -> None:
        while self.line.count():
            item = self.line.takeAt(0)
            if item is not None and (widget := item.widget()) is not None:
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
        row = form.named(QWidget(self), "caption.end_session.quiet_line")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        status = form.named(QLabel(status_text, row), "caption.end_session.status")
        status.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        action_group = form.named(QWidget(row), "caption.end_session.action_group")
        action_layout = QHBoxLayout(action_group)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(6)
        separator = form.named(
            QLabel("·", action_group), "caption.end_session.separator"
        )
        separator.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        button = form.named(QPushButton(action_text, action_group), name, kind="inline")
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(action)
        form.fill(action_layout, separator, button)
        form.fill(row_layout, status, action_group)
        self.line.addWidget(row, alignment=Qt.AlignmentFlag.AlignCenter)
        self._quiet_row = row
        self._layout_quiet_line()

    def _layout_quiet_line(self) -> None:
        row = self._quiet_row
        if row is None:
            return
        row_layout, card_layout = row.layout(), self.layout()
        assert isinstance(row_layout, QBoxLayout) and card_layout is not None
        margins = card_layout.contentsMargins()
        available = max(0, self.width() - margins.left() - margins.right())
        width = sum(
            w.sizeHint().width()
            for i in range(row_layout.count())
            if (item := row_layout.itemAt(i)) is not None
            and (w := item.widget()) is not None
        ) + row_layout.spacing() * max(0, row_layout.count() - 1)
        row_layout.setDirection(
            QBoxLayout.Direction.TopToBottom
            if width > available
            else QBoxLayout.Direction.LeftToRight
        )
        row_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def _button(self, text: str, action: Callable[[], None], name: str) -> QPushButton:
        button = form.named(QPushButton(text, self), name, kind="small")
        button.setMinimumWidth(button.sizeHint().width() + 24)
        button.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        button.clicked.connect(action)
        return button

    def _show_kept(self) -> None:
        self._quiet_line(
            _tr("Session kept in History"),
            _tr("Don't keep"),
            self.dont_keep,
            "caption.end_session.dont_keep",
        )

    @staticmethod
    def not_kept_reason() -> str:
        return _tr("Not kept")

    def dont_keep(self) -> None:
        self._discard = True
        self._quiet_line(
            self.not_kept_reason(), _tr("Undo"), self.undo, "caption.end_session.undo"
        )

    def undo(self) -> None:
        self._discard = False
        self._show_kept()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._timer.stop()
        if (parent := self.parent()) is not None:
            parent.removeEventFilter(self)
        super().closeEvent(event)

    def finish(self) -> None:
        self._timer.stop()
        if self._discard:
            self._delete()
            self._discard = False
        self.hide()
        if (parent := self.parent()) is not None:
            parent.removeEventFilter(self)
        self.deleteLater()
