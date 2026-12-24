"""The offer after an improper exit: send its content-free crash details?"""

from collections.abc import Callable

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import form, style

OFFER_WIDTH = 460
PREVIEW_HEIGHT = 220
ANY_WIDTH = 16_777_215


def _tr(text: str) -> str:
    return QApplication.translate("CrashOffer", text)


def balanced_width(words: QLabel, room: int) -> int:
    """Narrowest width keeping the same line count as `room` (balanced wrap)."""
    if (lines := words.heightForWidth(room)) <= 0:
        return room
    narrow, wide = room // 2, room
    while narrow < wide:
        middle = (narrow + wide) // 2
        if words.heightForWidth(middle) <= lines:
            wide = middle
        else:
            narrow = middle + 1
    return wide


def _button(text: str, name: str, kind: str) -> QPushButton:
    button = form.named(QPushButton(text), name, kind=kind)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


class CrashOffer(QDialog):
    """Modeless offer whose preview is exactly the attachment to be sent."""

    send_wanted = Signal(str)

    def __init__(self, report: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._report = report
        self.setObjectName("CrashOffer")
        self.setWindowTitle(_tr("Polyglotic closed unexpectedly"))
        self.setModal(False)
        self._column = form.column(self)
        self.message = form.note(
            _tr(
                "Polyglotic closed unexpectedly last time. Send the crash details "
                "to help fix it?"
            ),
            "crash_offer.message",
            "",
        )
        self.preview = form.named(
            QPlainTextEdit(report), "crash_offer.preview", _tr("See what's sent")
        )
        self.preview.setReadOnly(True)
        self.preview.setMinimumHeight(style.px(PREVIEW_HEIGHT))
        self.preview.setVisible(False)
        self.see = _button(_tr("See what's sent"), "crash_offer.see", "quiet")
        self.dismiss = _button(_tr("Don't send"), "crash_offer.dismiss", "quiet")
        self.send = _button(_tr("Send"), "crash_offer.send", "primary")
        self.send.setDefault(True)
        self.send.clicked.connect(self._send)
        self.dismiss.clicked.connect(self.close)
        self.see.clicked.connect(lambda: self.show_details(self.preview.isHidden()))
        buttons = form.fill(QHBoxLayout(), self.see, 1, self.dismiss, self.send)
        self._column.addWidget(self.message)
        self._column.addWidget(self.preview, 1)
        self._column.addLayout(buttons)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._fit()

    def show_details(self, shown: bool = True) -> None:
        self.preview.setVisible(shown)
        self.see.setText(_tr("Hide what's sent") if shown else _tr("See what's sent"))
        self._fit()

    def _fit(self) -> None:
        layout = self._column
        self.message.setMaximumWidth(ANY_WIDTH)
        layout.activate()
        width = max(style.px(OFFER_WIDTH), layout.minimumSize().width())
        self.setFixedWidth(width)
        margins = layout.contentsMargins()
        room = width - margins.left() - margins.right()
        self.message.setMaximumWidth(balanced_width(self.message, room))
        layout.activate()
        height = (
            layout.totalHeightForWidth(width)
            if layout.hasHeightForWidth()
            else layout.sizeHint().height()
        )
        self.setMinimumHeight(height)
        self.resize(width, height)

    def _send(self) -> None:
        self.send_wanted.emit(self._report)
        self.close()


def offer_previous_crash(
    report: str | None,
    parent: QWidget,
    report_problem: Callable[[str], None],
) -> CrashOffer | None:
    if report is None:
        return None
    offer = CrashOffer(report, parent)
    offer.send_wanted.connect(report_problem)
    offer.show()
    return offer
