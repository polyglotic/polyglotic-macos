"""Pronunciation by character span (decision 0155, docs/reading-lines.md).

A reading stays separate from the text so lookups and selections keep
their offsets. Never log a reading, which can reveal caption text.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

RESPELLED_WORD_LIMIT = 10_000
"""How many of the commonest English words the bundled dictionaries respell."""


@dataclass(frozen=True, slots=True)
class Reading:
    """Characters `[start, end)` of a text are read `text`. `ends_word`:
    the last of its word - a layout may leave a little more room after
    it, so the words show in a script written without spaces."""

    start: int
    end: int
    text: str
    ends_word: bool = True
    mark: bool = False
    """A mark on its character rather than a reading above it - Russian's
    stress, an accent over the vowel: drawn in the
    text's own size, where an accent on that letter would be."""
    below: bool = False
    """Draw this secondary reading below its word. Japanese ``Both`` uses
    this for romaji while its conventional kana stays above the kanji."""


Readings = Callable[[str, str | None], Sequence[Reading] | None]
"""The readings of a text in a language (its code, None if not known):
none for a language without a reading line - and None while they can't
be said yet (the dictionary still being read): ask again."""
