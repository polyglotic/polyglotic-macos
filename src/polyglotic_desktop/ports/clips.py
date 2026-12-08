"""Local audio belonging to a listening session or saved sentence."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class ClipMode(StrEnum):
    SENTENCE = "sentence"
    RECENT = "recent"
    SESSION = "session"


# Local source and caption ids, in the order selected on screen.
type CaptionRefs = Sequence[tuple[str, str]]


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


class SessionAudio(Protocol):
    """A listening session's recording files, kept by the audio adapter
    (`platform.session_audio.SessionAudio`): what core's recording lifetime
    (`core.history.audio_lifetime`) deletes when a session isn't kept. The
    session's id is passed by position, as the adapter names it `session`."""

    def delete(self, session: str, /) -> None: ...


class SessionClips(Protocol):
    """The part of the clip store a discarded session needs: its clips,
    to delete all but the saved sentences'."""

    def recordings(self) -> list[Recording]: ...

    def delete(
        self, *, sentence: str | None = None, session: str | None = None
    ) -> None: ...
