"""Overflow menu, delete confirmation, transcript export, and mark helpers for SessionPage."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QIODevice, QLocale, QSaveFile
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QWidget

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.saved_words import SavedWord
    from polyglotic_desktop.ports.history import SessionLine, SessionLines, SessionMark
    from polyglotic_desktop.ui_next.views.lookup import Learner


def _tr(text: str) -> str:
    return QApplication.translate("SessionPage", text)


def formatted_audio_size(size_bytes: int) -> str:
    """Format recording size in decimal SI units (kB / MB / GB), never MiB."""
    units = ((1_000_000_000, "GB"), (1_000_000, "MB"), (1_000, "kB"))
    divisor, unit = next(((n, word) for n, word in units if size_bytes >= n), units[-1])
    value = size_bytes / divisor
    decimals = 1 if value < 10 else 0
    return f"{QLocale().toString(value, 'f', decimals)} {unit}"


def build_more_menu(
    parent: QWidget,
    *,
    can_delete_audio: bool,
    encoded_bytes: int | None,
    on_delete_audio: Callable[[], None] | None,
    on_delete_session: Callable[[], None],
) -> QMenu:
    """Build the session header overflow menu with Delete audio (size) and Delete session."""
    menu = QMenu(parent)
    menu.setObjectName("session_page.more_menu")
    if can_delete_audio and on_delete_audio is not None:
        label = (
            _tr("Delete audio ({size})").format(
                size=formatted_audio_size(encoded_bytes)
            )
            if encoded_bytes is not None
            else _tr("Delete audio")
        )
        delete_audio_action = QAction(label, menu)
        delete_audio_action.setObjectName("history.delete_audio")
        delete_audio_action.triggered.connect(on_delete_audio)
        menu.addAction(delete_audio_action)
    delete_session_action = QAction(_tr("Delete session"), menu)
    delete_session_action.setObjectName("session_page.delete_session")
    delete_session_action.triggered.connect(on_delete_session)
    menu.addAction(delete_session_action)
    return menu


def confirm_delete_session(parent: QWidget, *, collections: Sequence[str] = ()) -> bool:
    """Confirm deleting a session from History when no delegate handler is wired."""
    box = QMessageBox(
        QMessageBox.Icon.Warning,
        _tr("Delete session"),
        _tr("Delete this session from History?"),
        QMessageBox.StandardButton.Cancel,
        parent,
    )
    if collections:
        box.setInformativeText(
            _tr("This session will also be removed from: {collections}.").format(
                collections=", ".join(collections)
            )
        )
    box.setObjectName("session_page.confirm_delete_session")
    delete = box.addButton(
        _tr("Delete session"), QMessageBox.ButtonRole.DestructiveRole
    )
    box.setDefaultButton(QMessageBox.StandardButton.Cancel)
    box.exec()
    return box.clickedButton() is delete


def write_session_transcript(
    path: Path,
    session_id: str,
    read_lines: Callable[[str, int | None, int], list[SessionLine]],
    local_time: Callable[[str], datetime],
    *,
    window_lines: int,
) -> None:
    """Export the full kept transcript (with edits) to ``path`` atomically."""
    target = QSaveFile(str(path))
    if not target.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError(target.errorString())
    after: int | None = None
    try:
        while rows := read_lines(session_id, after, window_lines):
            for line in rows:
                original = line.edited_original or line.edited or line.original
                translated = line.corrected_translation
                clock = local_time(line.at).strftime("%H:%M:%S")
                body = f"{original}\n{translated}" if translated else original
                entry = f"[{clock}] {body}\n\n".encode()
                if target.write(entry) != len(entry):
                    raise OSError(target.errorString())
            after = rows[-1].number
    except BaseException:
        target.cancelWriting()
        raise
    if not target.commit():
        raise OSError(target.errorString())


def saved_mark_entries(
    marks: Sequence[SessionMark],
    reader: SessionLines,
    session_id: str,
    lines: Sequence[SessionLine],
    indexes_by_number: dict[int, int],
    *,
    fallback_words: Sequence[SavedWord],
    learner: Learner | None,
    edited_mark_text: str,
) -> list[tuple[str, int, str | None]]:
    """Build ``(text, line_number, sentence_id)`` entries for mark-backed saved items."""
    from polyglotic_desktop.ui_next.session_words import saved_word_for_mark

    entries: list[tuple[str, int, str | None]] = []
    for mark in marks:
        row_index = indexes_by_number.get(mark.line)
        line = lines[row_index] if row_index is not None else None
        if line is None:
            consecutive = reader.lines_after(session_id, mark.line - 1, limit=1)
            if consecutive and consecutive[0].number == mark.line:
                line = consecutive[0]
        suffix = f" · {edited_mark_text}" if line is not None and line.has_edit else ""
        if mark.kind == "sentence":
            if line is not None:
                original = line.edited_original or line.edited or line.original
                translation = line.corrected_translation
                text = f"{original}\n{translation}" if translation else original
            else:
                text = mark.saved_id
        else:
            word = saved_word_for_mark(mark.saved_id, fallback_words, learner)
            head = word.headword if word is not None else mark.saved_id
            meaning = word.meaning if word is not None else ""
            text = f"{head}\n{meaning}" if meaning else head
        entries.append(
            (
                text + suffix,
                mark.line,
                mark.saved_id if mark.kind == "sentence" else None,
            )
        )
    return entries
