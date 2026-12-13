"""The learner's rules for keeping caption sessions on this PC."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class AppCategory(Enum):
    VIDEO = "video"
    STREAM = "stream"
    GAME = "game"
    MICROPHONE = "microphone"
    BROWSER = "browser"
    SYSTEM = "system"
    MUSIC = "music"
    OTHER = "other"


class KeepFor(Enum):
    NEVER = 0
    DAYS_7 = 7
    DAYS_30 = 30
    FOREVER = -1
    ASK = -2


DEFAULT_KEEP_FOR = KeepFor.FOREVER


@dataclass(frozen=True, slots=True)
class Retention:
    """Archive choices. ``never_keep_from`` holds apps' local names."""

    keep_for: KeepFor = DEFAULT_KEEP_FOR
    never_keep_from: frozenset[str] = frozenset()

    def writes_new_sessions(self) -> bool:
        """Ask sessions stay recoverable until the learner answers at Quit."""
        return self.keep_for in (KeepFor.FOREVER, KeepFor.ASK)

    def never_from(self, names: tuple[str, ...]) -> bool:
        """Whether any of an app's names is on the never-keep list."""
        never = self.never_keep_from
        return bool(never) and any(name in never for name in names)


def may_write_lines(
    source: str,
    *,
    kept: bool,
    rules: Retention,
) -> bool:
    """The archive's last check before a session's lines reach the disk."""
    if source in rules.never_keep_from:
        return False
    # Finite compatibility values pause automatic capture until the learner
    # explicitly chooses full History or opts out.
    return kept or rules.writes_new_sessions()
