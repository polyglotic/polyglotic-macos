"""Saved words and finding them in a line."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from polyglotic_desktop.core.shared import EntryId, WordInLine


@dataclass(frozen=True)
class SavedWord:
    entry_id: EntryId
    headword: str  # simplified Chinese, or the English word
    traditional: str  # "" for English
    reading: str  # pinyin with tone marks, or IPA
    meaning: str  # short, as saved
    source_sentence: str  # the line it was saved from; stays on this PC
    source_translation: str  # that line's translation, if any
    saved_at: datetime
    note: str = ""  # the learner's own note; stays on this PC
    note_edited_at: datetime | None = None

    @property
    def is_chinese(self) -> bool:
        """A CC-CEDICT entry: it has a traditional form (ECDICT's don't)."""
        return bool(self.traditional)

    @property
    def forms(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(f for f in (self.headword, self.traditional) if f))


@dataclass(frozen=True, slots=True)
class SavedSpan:
    """A saved word found in a line: `line[start:end]`, of `entry_id`."""

    start: int
    end: int
    entry_id: EntryId


class SavedWordMatcher:
    """Finds saved words in a line. Built from the saved words and immutable
    once constructed, so History's worker can read it safely; build a new one
    when saved words change."""

    def __init__(self, words: Iterable[SavedWord]) -> None:
        ids: set[EntryId] = set()
        forms: dict[str, EntryId] = {}
        for word in words:
            ids.add(word.entry_id)
            if word.is_chinese:
                for form in word.forms:
                    forms.setdefault(form, word.entry_id)
        self._ids: frozenset[EntryId] = frozenset(ids)
        self._forms: dict[str, EntryId] = forms
        self._longest = max((len(f) for f in self._forms), default=0)

    @property
    def has_words(self) -> bool:
        return bool(self._ids or self._forms)

    def spans(self, line: str, words: Sequence[WordInLine]) -> list[SavedSpan]:
        """The saved words in `line`, left to right, never overlapping: at
        each point the longest saved Chinese form that doesn't cut across
        any of `words` (the line's word split), and any word whose entry is
        saved ("ran" for "run")."""
        if not self._ids and not self._forms:
            return []
        found = self._chinese_spans(line, words) if self._forms else []
        taken = [(s.start, s.end) for s in found]
        for word in words:
            if word.entry.entry_id in self._ids and not any(
                a < word.end and word.start < b for a, b in taken
            ):
                found.append(SavedSpan(word.start, word.end, word.entry.entry_id))
        return sorted(found, key=lambda s: s.start)

    def _chinese_spans(self, line: str, words: Sequence[WordInLine]) -> list[SavedSpan]:
        bounds = [(w.start, w.end) for w in words]
        found = []
        i, n = 0, len(line)
        while i < n:
            for length in range(min(self._longest, n - i), 0, -1):
                end = i + length
                entry_id = self._forms.get(line[i:end])
                if entry_id is not None and _within_words(bounds, i, end):
                    found.append(SavedSpan(i, end, entry_id))
                    i = end
                    break
            else:
                i += 1
        return found


def _within_words(words: Sequence[tuple[int, int]], start: int, end: int) -> bool:
    """Whether [start, end) doesn't cut across a word: every word it
    touches is either wholly inside it or wholly contains it."""
    for a, b in words:
        if b <= start or a >= end:
            continue
        if not (start <= a and b <= end) and not (a <= start and end <= b):
            return False
    return True
