"""Save failure feedback shared by the live caption and transcript windows.

Keep the original SentenceCard translation context for the retry message.
"""

from collections.abc import Callable

import shiboken6
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.ui_next.kit.toast import show_toast


def _tr(text: str) -> str:
    return QApplication.translate("SentenceCard", text)


def retry_sentence_save(
    owner: QWidget, at: QPoint | None, work: Callable[[], None]
) -> None:
    if shiboken6.isValid(owner) and owner.isVisible():
        retry = QApplication.translate("Learning", "Retry")
        show_toast(f"{_tr("Couldn't save it")} — {retry}", owner, at, action=work)
