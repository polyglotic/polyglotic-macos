"""Historical policy for keeping a finished listening session and its recording."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionIndex


class SessionAudio(Protocol):
    """A listening session's recording files, kept by the audio adapter
    (`platform.session_audio.SessionAudio`): what the historical recording
    lifetime policy deletes when a session isn't kept. The
    session's id is passed by position, as the adapter names it `session`."""

    def delete(self, session: str, /) -> None: ...


class SessionClips(Protocol):
    """The part of the clip store a discarded session needs: its clips,
    to delete all but the saved sentences'."""

    def recordings(self) -> list[Recording]: ...

    def delete(
        self, *, sentence: str | None = None, session: str | None = None
    ) -> None: ...


class RecordingMode(StrEnum):
    """What the learner chose for a finished session's recording. A value
    outside these three is refused (`ValueError`), never read as keep."""

    AUTO_SAVE = "auto-save"
    ASK = "ask"
    NEVER = "never"


class AskAnswer(StrEnum):
    """The learner's answer when the mode is Ask; None: not answered."""

    KEEP = "keep"
    DONT_KEEP = "dont-keep"


@dataclass(frozen=True, slots=True)
class Disposition:
    keep_lines: bool
    keep_audio: bool


def _decide(
    mode: RecordingMode,
    answer: AskAnswer | None,
    *,
    captured_ms: int,
    explicit_discard: bool,
) -> Disposition:
    """Resolve the learner's recording-lifetime choice at session end.

    An unanswered Ask is deliberately recoverable. Only an explicit discard,
    Don't keep, Never, or a capture with no audio removes session content.
    """
    discard = (
        captured_ms == 0
        or explicit_discard
        or mode is RecordingMode.NEVER
        or (mode is RecordingMode.ASK and answer is AskAnswer.DONT_KEEP)
    )
    return Disposition(keep_lines=not discard, keep_audio=not discard)


def _apply(
    disposition: Disposition,
    history: SessionIndex,
    audio: SessionAudio,
    clips: SessionClips,
    *,
    session_id: str,
) -> None:
    """Apply one session's disposition without touching neighbouring sessions."""
    if not disposition.keep_lines:
        history.delete_session(session_id)
    if not disposition.keep_audio:
        audio.delete(session_id)
        for recording in clips.recordings():
            if recording.session == session_id and recording.mode != ClipMode.SENTENCE:
                clips.delete(sentence=recording.key)


def finish_session(
    history: SessionIndex,
    audio: SessionAudio,
    clips: SessionClips,
    *,
    session_id: str,
    mode: RecordingMode,
    answer: AskAnswer | None,
    captured_ms: int,
    explicit_discard: bool,
) -> Disposition:
    """Resolve and apply the recording policy at the session-end boundary.
    Nothing in the app calls it yet: the session-end wiring in `main` and the
    setting that supplies `mode` are U19's (Claude's ruling, 2026-12-04)."""
    disposition = _decide(
        RecordingMode(mode),  # refuses a value outside the three
        AskAnswer(answer) if answer is not None else None,
        captured_ms=captured_ms,
        explicit_discard=explicit_discard,
    )
    _apply(disposition, history, audio, clips, session_id=session_id)
    return disposition
