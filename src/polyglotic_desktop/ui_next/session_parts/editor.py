"""Inline line editor widget for fixing a transcript line or its saved copy."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.ui_next.kit.form import column, fill, named, row


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


class SessionLineEditor(QWidget):
    """Inline editor for fixing a transcript line or its saved copy."""

    def __init__(
        self,
        *,
        on_save: Callable[[], None],
        on_cancel: Callable[[], None],
        on_restore: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.original = named(QLineEdit(self), spoken=_tr("Fixed line"))
        self.translation = named(QLineEdit(self), spoken=_tr("Fixed translation"))
        self.as_heard = QLabel(self)
        self.as_heard.setWordWrap(True)
        self.fix_transcript = QCheckBox(_tr("Also fix it in the transcript"), self)
        self.fix_transcript.setChecked(True)
        self.save_button = QPushButton(_tr("Save edit"), self)
        self.cancel_button = named(
            QPushButton(_tr("Cancel"), self), "session_page.cancel_edit", kind="quiet"
        )
        self.restore_button = named(
            QPushButton(_tr("Back to as heard"), self),
            "session_page.restore_edit",
            kind="quiet",
        )
        self.restore_button.hide()
        fill(
            column(self, margins=(16, 8, 16, 8), spacing=6),
            self.original,
            self.translation,
            self.as_heard,
            self.fix_transcript,
            row(self.save_button, self.cancel_button, self.restore_button, 1),
        )
        self.hide()
        self.save_button.clicked.connect(on_save)
        self.cancel_button.clicked.connect(on_cancel)
        self.restore_button.clicked.connect(on_restore)
