"""Local audio belonging to a listening session or saved sentence."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import NamedTuple, Protocol


class ClipMode(StrEnum):
    SENTENCE = "sentence"
    RECENT = "recent"
    SESSION = "session"


# Local source and caption ids, in the order selected on screen.
type CaptionRefs = Sequence[tuple[str, str]]
# History session, source, speech start and exclusive end (ms), local label.
type SentenceSpan = tuple[str, str, int, int, str]


class ClipTiming(NamedTuple):
    """Map [start, end) to clip_start in 16 kHz frames.

    Input is relative to history_session, or on the app capture clock if None.
    """

    source: str
    start: int
    end: int
    clip_start: int
    history_session: str | None


@dataclass(frozen=True, slots=True)
class Recording:
    key: str
    session: str
    created: float
    mode: str
    source: str
    size: int


@dataclass(frozen=True, slots=True)
class InterruptedRecording:
    session: str
    source: str
    label: str
    clock_origin: datetime
    ended_at: datetime


class RecoveryChoice(StrEnum):
    KEEP = "keep"
    DISCARD = "discard"
    RETRY = "retry"


class SentenceClips(Protocol):
    def save_sentence(self, key: str, captions: CaptionRefs) -> None: ...
    def mark_sentence_removed(self, key: str) -> None: ...
    def restore_sentence_clip(self, key: str) -> None: ...
    def delete_sentence(self, key: str) -> None: ...
