"""Caption-window focus activation and line copy helpers (polyglotic-hq 1424).

Kept outside `caption_window.py` so the window stays below its size ceiling
while hover, click-focus and held-selection Ctrl+C share one path.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent, QKeySequence
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.history import Caption, join_text
from polyglotic_desktop.ui_next.copying import copied_to_clipboard
from polyglotic_desktop.ui_next.toast import show_toast
from polyglotic_desktop.ui_next.views.captions import (
    CaptionLines,
    Line,
    original_utterance,
)


def activate_caption_window(widget: QWidget) -> None:
    """Activate and focus a caption window after an explicit click inside it.

    Uses `QApplication.setActiveWindow` (matching `transcript_window.py`) so
    clicking back onto a caption or joined window activates it even where Qt's
    `activateWindow()` is ignored on passive or offscreen windows.
    """
    QApplication.setActiveWindow(widget.window())
    widget.setFocus(Qt.FocusReason.MouseFocusReason)


def caption_line_text(view: CaptionLines, line: Line) -> str:
    """The card's original rows, as Listen hears them, without its heading."""
    utterance = original_utterance(line)
    return utterance[0] if utterance is not None else ""


def _card_text(captions: Sequence[Caption], languages: Sequence[Language]) -> str:
    """Join each language into a passage and copy each distinct passage once."""
    rows = [join_text(caption.original for caption in captions)]
    for language in languages:
        translated = join_text(caption.translation(language) for caption in captions)
        if translated and translated not in rows:
            rows.append(translated)
    return "\n".join(row for row in rows if row)


def copy_line_with_translations(
    owner: QWidget,
    view: CaptionLines,
    finished: Sequence[Line],
    key: int,
    target: Language | None,
    second: Language | None,
) -> None:
    """Copy one finished card's original text and shown translations."""
    line = next((item for item in finished if item.key == key), None)
    if line is None:
        return
    languages = [] if target is None else [target]
    if second is not None and second != target:
        languages.append(second)
    text = _card_text(view.captions_of([line]), languages)
    if text:
        QGuiApplication.clipboard().setText(text)
        show_toast(copied_to_clipboard(), owner)


def copy_line_by_key(
    owner: QWidget,
    view: CaptionLines,
    key: int | None,
    *,
    at: QPoint | None = None,
) -> bool:
    """Copy the caption line identified by `key` to the clipboard with a toast."""
    if key is None:
        return False
    line = next((item for item in view.lines if item.key == key), None)
    if line is None:
        return False
    text = caption_line_text(view, line)
    if not text:
        return False
    QGuiApplication.clipboard().setText(text)
    show_toast(copied_to_clipboard(), owner, at)
    return True


def handle_caption_copy_key(
    owner: QWidget,
    event: QKeyEvent,
    *,
    has_selection: bool,
    copy_selection: Callable[[], bool],
    copy_line: bool,
    view: CaptionLines,
    hovered_line: int | None,
    clicked_line: int | None,
) -> bool:
    """Copy the held selection or a hovered or clicked caption."""
    if (
        has_selection
        and event.matches(QKeySequence.StandardKey.Copy)
        and not event.isAutoRepeat()
        and copy_selection()
    ):
        return True
    if not copy_line:
        return False
    if hovered_line is not None and copy_line_by_key(owner, view, hovered_line):
        return True
    return clicked_line is not None and copy_line_by_key(owner, view, clicked_line)
