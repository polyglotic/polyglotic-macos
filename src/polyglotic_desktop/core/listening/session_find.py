"""Find in a kept session: which lines hold the query, and stepping through them.

Rows 27 and 101 (U11, 2021). It matches what the session page's find does
today (`ui_next/session_page.py`'s `_find` and `_find_next`): a line is found
when its heard or its shown text holds the query, with case folded; Enter
steps to the next match and wraps; the count says "in the line as heard"
when the first match is a fixed line whose heard text holds the query.

Its caller is U13, which binds it to the new session view. Holds caption
text: never log it.
"""

from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class FindLine:
    """One line of the session: its number, the text as heard, and the text
    shown (the learner's fix, or the heard text when it was never fixed)."""

    number: int
    heard: str
    shown: str

    @property
    def fixed(self) -> bool:
        return self.shown != self.heard


class SessionFind:
    """The lines a query finds, in the session's order, and the current one."""

    def __init__(self, lines: Sequence[FindLine]) -> None:
        self._lines = tuple(lines)
        self.matches: tuple[int, ...] = ()
        self.as_heard = False
        self._at = -1

    @property
    def count(self) -> int:
        return len(self.matches)

    @property
    def current(self) -> int | None:
        """The current match's line number, or None with no match."""
        return self.matches[self._at] if self.matches else None

    def search(self, query: str) -> None:
        """Find the lines holding `query`; the first one becomes current."""
        needle = query.casefold()
        found = (
            [
                line
                for line in self._lines
                if needle in line.heard.casefold() or needle in line.shown.casefold()
            ]
            if needle
            else []
        )
        self.matches = tuple(line.number for line in found)
        self.as_heard = bool(
            found and found[0].fixed and needle in found[0].heard.casefold()
        )
        self._at = 0 if found else -1

    def next(self) -> int | None:
        """Step to the next match, wrapping after the last."""
        if not self.matches:
            return None
        self._at = (self._at + 1) % len(self.matches)
        return self.matches[self._at]
