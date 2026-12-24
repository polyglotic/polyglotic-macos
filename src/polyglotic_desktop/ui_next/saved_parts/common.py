"""Shared constants, dataclasses, and translation helpers for Saved Sentences."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING

from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.kit.list_keys import UndoEntry

if TYPE_CHECKING:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.ui_next.saved_sentence_view import SentenceFilter

SHOWN = 20
"""Sentences listed at first, and how many more Show more adds."""
SEARCH_AFTER_MS = 150
"""The search runs this long after the last key (as Your words')."""
CLIP_PLAYHEAD_MS = 16
"""Saved-clip karaoke refresh interval in ms (matches SessionPlayback)."""
OPENED_LIT_SEC = tunable(
    "words.opened_sentence_lit",
    2.0,
    "seconds",
    (0.5, 10.0),
    source=(
        "1744: the sentence the Saved toast's Open in Polyglotic lands on is lit "
        "as long as the Change link's (CROSSWALK row 64, about 2 s): long "
        "enough to find on a full page, gone before it reads as a state"
    ),
)
UNDO_TILE_SEC = tunable(
    "words.sentence_undo_tile",
    8.0,
    "seconds",
    (2.0, 20.0),
    source=(
        "2934: in-place Undo tile after deleting a saved sentence stays 8 s "
        "(long enough to notice and undo in place, short enough to clear on its own)"
    ),
)


@dataclass
class _PendingSentenceUndo:
    entry: UndoEntry
    slots: list[list[object]]  # mutable [display_index, SentenceUndoTile] pairs
    timer: QTimer


@contextmanager
def _block_signals(target: object) -> Iterator[None]:
    """Pure-Python equivalent of QSignalBlocker for Qt-free helpers."""
    block = getattr(target, "blockSignals", None)
    was = bool(block(True)) if callable(block) else False
    try:
        yield
    finally:
        if callable(block):
            block(was)


def active_undo_slots(
    entries: Sequence[_PendingSentenceUndo], is_valid: Callable[[object], bool]
) -> list[tuple[int, QWidget]]:
    """Return live `(display_index, tile_widget)` pairs across pending Undo entries."""
    return [
        (int(pair[0]), pair[1])  # type: ignore[misc]
        for pending in entries
        for pair in pending.slots
        if isinstance(pair[0], int) and pair[1] is not None and is_valid(pair[1])
    ]


def _fill_filter(
    combo: SentenceFilter, first: str, choices: Sequence[tuple[str, object]]
) -> None:
    chosen = combo.currentData()
    with _block_signals(combo):
        combo.clear()
        combo.addItem(first, None)
        for text, value in choices:
            combo.addItem(text, value)
        combo.setCurrentIndex(
            max(combo.findData(chosen) if chosen is not None else 0, 0)
        )
