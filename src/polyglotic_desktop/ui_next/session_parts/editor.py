"""Inline line editor widget for fixing a transcript line or its saved copy."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.ui_next.kit.form import column, fill, named, row

_VI_DISTINCT = frozenset(
    "ăâđêôơưĂÂĐÊÔƠƯảãạắằẳẵặấầẩẫậẻẽẹếềểễệỉĩịỏõọốồổỗộớờởỡợủũụứừửữựỷỹỵ"
)
_EDIT_LANGUAGES: tuple[tuple[str, str], ...] = (
    ("", "Keep current"),
    ("vi", "Vietnamese"),
    ("th", "Thai"),
    ("zh", "Chinese"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("en", "English"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("de", "German"),
    ("ru", "Russian"),
    ("ar", "Arabic"),
    ("hi", "Hindi"),
    ("el", "Greek"),
)


def infer_edited_language(text: str) -> str | None:
    """Detect script/language for an edited caption line (fast local heuristic)."""
    if any(ch in _VI_DISTINCT for ch in text):
        return "vi"
    for ch in text:
        code = ord(ch)
        if 0x0E00 <= code <= 0x0E7F:
            return "th"
        if 0x3040 <= code <= 0x30FF:
            return "ja"
        if 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
            return "ko"
        if 0x0400 <= code <= 0x04FF:
            return "ru"
        if 0x0600 <= code <= 0x06FF:
            return "ar"
        if 0x0900 <= code <= 0x097F:
            return "hi"
        if 0x0370 <= code <= 0x03FF:
            return "el"
    if any(0x4E00 <= ord(ch) <= 0x9FFF for ch in text):
        return "zh"
    return None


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
        self.language = named(
            QComboBox(self), "session_page.edit_language", spoken=_tr("Line language")
        )
        for code, label in _EDIT_LANGUAGES:
            self.language.addItem(_tr(label), code)
        self.stale_hint = QLabel(
            _tr("Original changed — update the translation below if needed."), self
        )
        self.stale_hint.setWordWrap(True)
        self.stale_hint.setObjectName("session_page.edit_stale_hint")
        self.stale_hint.hide()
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
            self.stale_hint,
            self.translation,
            self.as_heard,
            self.fix_transcript,
            row(self.language, 1),
            row(self.save_button, self.cancel_button, self.restore_button, 1),
        )
        self.hide()
        self.save_button.clicked.connect(on_save)
        self.cancel_button.clicked.connect(on_cancel)
        self.restore_button.clicked.connect(on_restore)
