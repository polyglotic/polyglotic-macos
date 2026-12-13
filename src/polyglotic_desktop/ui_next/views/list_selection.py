"""Pure-Python selection, grid navigation, copy formatting and multi-step Undo
for Words lists and tile grids (polyglotic-hq 1424).

No Qt imports (`views-no-qt`), so every rule can be checked directly in plain
Python as well as through Qt widgets in `ui_next/list_keys.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.views.words import WordText

WORDS_UNDO_DEPTH = tunable(
    "words.undo_depth",
    10,
    "steps",
    (1, 50),
    source=(
        "1424: enough removals back to recover from rapid Delete presses while "
        "keeping removed items bounded in memory"
    ),
)
WORDS_PAGE_STEP = tunable(
    "words.page_step",
    10,
    "rows",
    (3, 50),
    source=(
        "1424: rows jumped by Page Up / Page Down when a list scrolls inside its page"
    ),
)
UNDO_TOAST_SEC = tunable(
    "words.undo_toast",
    5.0,
    "seconds",
    (1.5, 15.0),
    source=(
        "1424: long enough to notice a removal and click Undo on the toast without "
        "crowding the page"
    ),
)


class NavKey(StrEnum):
    UP = "up"
    DOWN = "down"
    LEFT = "left"
    RIGHT = "right"
    HOME = "home"
    END = "end"
    PAGE_UP = "page_up"
    PAGE_DOWN = "page_down"


def sentences_copy_text(sentences: Sequence[SavedSentence]) -> str:
    """Format saved sentences for the clipboard: what was said, then its
    translation, one per line. Holds caption text: never log it."""
    lines: list[str] = []
    for sentence in sentences:
        original = sentence.original.strip()
        translation = sentence.translation.strip()
        if original:
            lines.append(original)
        if translation:
            lines.append(translation)
    return "\n".join(lines)


def words_copy_text(texts: Sequence[WordText | None]) -> str:
    """Format selected words for the clipboard: one headword per line."""
    return "\n".join(
        text.headword for text in texts if text is not None and text.headword
    )


def restore_sentence(vocabulary: Vocabulary, sentence: SavedSentence) -> bool:
    """Restore a removed sentence with 1124/1138's `Vocabulary.restore_sentence`,
    keeping its id, parts and timestamp."""
    vocabulary.restore_sentence(sentence)
    return True


def restore_word(vocabulary: Vocabulary, word: SavedWord) -> bool:
    """Restore a removed saved word with the same id, timestamp and note."""
    vocabulary.restore_word(word)
    return True


class ListSelection:
    """Selection and keyboard focus index state for a vertical list or tile grid.

    Every mutating method returns the set of indices whose selected state
    changed, so widgets update only the 1-2 rows touched on an arrow key press
    instead of walking the entire list.
    """

    def __init__(self) -> None:
        self.current: int | None = None
        self.anchor: int | None = None
        self.selected: set[int] = set()

    @property
    def has_selection(self) -> bool:
        return bool(self.selected)

    def ordered(self) -> list[int]:
        """Selected indices in visual order."""
        return sorted(self.selected)

    def reset(
        self, count: int, indices: Sequence[int] = (), current: int | None = None
    ) -> set[int]:
        """Replace selection after a list rebuild; returns the newly selected indices."""
        self.selected = {i for i in indices if 0 <= i < count}
        if current is not None and 0 <= current < count:
            self.current = current
        elif self.selected:
            self.current = min(self.selected)
        else:
            self.current = None
        self.anchor = self.current
        return set(self.selected)

    def click(
        self, index: int, count: int, *, shift: bool = False, ctrl: bool = False
    ) -> set[int]:
        """Handle a click at `index`; returns indices whose selection changed."""
        if not (0 <= index < count):
            return set()
        before = set(self.selected)
        if shift:
            anchor = self.anchor if self.anchor is not None else index
            low, high = sorted((anchor, index))
            self.selected = set(range(low, high + 1))
            self.anchor = anchor
            self.current = index
        elif ctrl:
            if index in self.selected:
                self.selected.remove(index)
            else:
                self.selected.add(index)
            self.anchor = index
            self.current = index
        else:
            self.selected = {index}
            self.anchor = index
            self.current = index
        return before ^ self.selected

    def step(
        self,
        key: NavKey,
        count: int,
        *,
        extend: bool = False,
        columns: int = 1,
        page_step: int | None = None,
    ) -> tuple[int | None, set[int]]:
        """Move selection for an arrow, Home/End or Page Up/Down key.

        Returns `(new_current, changed_indices)`. Returns `(None, set())` if
        `key` is not handled for this geometry (e.g. Left/Right in a 1-column list).
        """
        if count <= 0:
            return None, set()
        cols = max(1, columns)
        if key in (NavKey.LEFT, NavKey.RIGHT) and cols <= 1:
            return None, set()
        jump = max(1, WORDS_PAGE_STEP.value if page_step is None else page_step)
        cur = self.current
        if cur is None:
            target = count - 1 if key in (NavKey.UP, NavKey.LEFT, NavKey.END) else 0
        elif key is NavKey.DOWN:
            target = min(count - 1, cur + cols)
        elif key is NavKey.UP:
            target = max(0, cur - cols)
        elif key is NavKey.RIGHT:
            target = min(count - 1, cur + 1)
        elif key is NavKey.LEFT:
            target = max(0, cur - 1)
        elif key is NavKey.HOME:
            target = 0
        elif key is NavKey.END:
            target = count - 1
        elif key is NavKey.PAGE_DOWN:
            target = min(count - 1, cur + jump)
        else:
            target = max(0, cur - jump)

        before = set(self.selected)
        if extend:
            anchor = (
                self.anchor
                if self.anchor is not None
                else (cur if cur is not None else target)
            )
            low, high = sorted((anchor, target))
            self.selected = set(range(low, high + 1))
            self.anchor = anchor
        else:
            self.selected = {target}
            self.anchor = target
        self.current = target
        return target, before ^ self.selected

    def select_all(self, count: int) -> set[int]:
        """Select every shown item `0..count-1`; returns newly selected indices."""
        if count <= 0:
            return self.clear()
        before = set(self.selected)
        self.selected = set(range(count))
        if self.current is None or self.current >= count:
            self.current = 0
        if self.anchor is None or self.anchor >= count:
            self.anchor = self.current
        return before ^ self.selected

    def clear(self) -> set[int]:
        """Clear selection; returns indices that were selected."""
        before = set(self.selected)
        self.selected.clear()
        self.anchor = None
        return before


@dataclass(slots=True)
class UndoEntry:
    """One undoable removal group on the Words page."""

    restore: Callable[[], None]
    finalize: Callable[[], None] | None = None
    done: bool = False
    seq: int = 0
    """The push order: a newer removal has a higher number."""


class UndoStack:
    """Bounded stack of recent removals for Ctrl+Z and Undo toasts.

    When an entry falls past `WORDS_UNDO_DEPTH` or the page closes, its
    `finalize` hook runs so any deferred deletion (such as a removed sentence's
    audio recording) completes and no extra data is kept.
    """

    def __init__(self, depth: Callable[[], int] | None = None) -> None:
        self._depth = depth or (lambda: WORDS_UNDO_DEPTH.value)
        self._entries: list[UndoEntry] = []
        self._pushed = 0

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def available(self) -> bool:
        return bool(self._entries)

    def push(
        self,
        restore: Callable[[], None],
        finalize: Callable[[], None] | None = None,
    ) -> UndoEntry:
        self._pushed += 1
        entry = UndoEntry(restore=restore, finalize=finalize, seq=self._pushed)
        self._entries.append(entry)
        limit = max(1, self._depth())
        while len(self._entries) > limit:
            evicted = self._entries.pop(0)
            self._finalize(evicted)
        return entry

    def undo(self) -> bool:
        """Undo the most recent removal."""
        while self._entries:
            entry = self._entries.pop()
            if not entry.done:
                entry.done = True
                entry.restore()
                return True
        return False

    def undo_entry(self, entry: UndoEntry) -> bool:
        """Undo a specific entry (used when clicking its toast's Undo)."""
        if entry.done or entry not in self._entries:
            return False
        self._entries.remove(entry)
        entry.done = True
        entry.restore()
        return True

    def finalize_through(self, entry: UndoEntry) -> int:
        """Finalize and drop `entry` and every older entry once its toast has
        expired; returns how many were finalized.

        The page shows one toast at a time, so a newer removal's toast
        replaces an older one's without its expiry: when the newest toast
        expires, no Undo can reach the older entries either, and finalizing
        only `entry` would leave them for Ctrl+Z out of order and keep their
        recordings marked until quit (polyglotic-hq 1424, desk 1429)."""
        due = [e for e in self._entries if e.seq <= entry.seq]
        self._entries = [e for e in self._entries if e.seq > entry.seq]
        if entry not in due:
            due.append(entry)
        finalized = 0
        for each in due:
            if not each.done:
                finalized += 1
            self._finalize(each)
        return finalized

    def finalize_all(self) -> None:
        """Discard all pending undos and run their deferred cleanup hooks."""
        entries, self._entries = self._entries, []
        for entry in entries:
            self._finalize(entry)

    @staticmethod
    def _finalize(entry: UndoEntry) -> None:
        if entry.done:
            return
        entry.done = True
        if entry.finalize is not None:
            entry.finalize()
