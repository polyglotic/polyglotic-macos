"""Single decision point for sentence playback: kept recording, else current voice.

Plain Python (no Qt) so every surface shares the same rule and tests can drive
it directly without widgets or audio devices.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared.tunables import Applies, tunable
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.views.captions import Line, original_utterance
from polyglotic_desktop.ui_next.views.sentences import SavedLines, saved_key

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession


PC_VOICE_NOTICE_SEC = tunable(
    "line_actions.pc_voice_notice",
    4.5,
    "seconds",
    (2.0, 10.0),
    source="1017 §5 / 2915: one-time toast saying Listen uses a voice on this PC",
)
SEEK_STEP_MS = tunable(
    "session_playback.seek_step",
    1000,
    "ms",
    (100, 5000),
    source="3029: arrow keys move about a word at a time",
    applies=Applies.NEW_WINDOWS,
)
SEEK_PAGE_MS = tunable(
    "session_playback.seek_page",
    5000,
    "ms",
    (1000, 60000),
    source="3029: Page keys move about a phrase at a time",
    applies=Applies.NEW_WINDOWS,
)


type PlayKey = tuple[
    str, str, str | None, LineRef | tuple[str | None, CaptionId | None] | None
]


class PlaybackSource(StrEnum):
    """Where a line's Play action will get its sound."""

    RECORDING = "recording"
    VOICE = "voice"


@dataclass(frozen=True, slots=True)
class PlaybackTarget:
    """Identity and text of one line or saved sentence to play."""

    text: str
    language: str
    sentence_id: str | None = None
    line_ref: LineRef | None = None
    source_id: str | None = None
    live: bool = False
    caption_id: CaptionId | None = None
    clip_start_ms: int | None = None
    clip_end_ms: int | None = None

    @property
    def play_key(self) -> PlayKey:
        # A saved sentence or History row already identifies the occurrence.
        occurrence = self.line_ref
        if occurrence is None and self.sentence_id is None:
            return (self.text, self.language, None, (self.source_id, self.caption_id))
        return (self.text, self.language, self.sentence_id, occurrence)


@dataclass(frozen=True, slots=True)
class RecordingSlice:
    """Resolved kept audio for one line (saved clip or session recording span)."""

    recorded: RecordedSession | None = None
    start_ms: int = 0
    end_ms: int = 0
    line_start_ms: int | None = None
    line_end_ms: int | None = None
    words_json: str = ""
    heard_original: str = ""
    clip_key: str | None = None
    session_id: str | None = None
    held_clip: Callable[[], bytes] | None = field(default=None, repr=False)


def session_line_slice(
    recorded: RecordedSession | None,
    start_ms: int | None,
    end_ms: int | None,
    *,
    margin_ms: int,
    open_live: bool = False,
) -> tuple[int, int] | None:
    """Return ``(clip_start_ms, clip_end_ms)`` if ``recorded`` has audio for the line.

    When ``open_live`` is True (an open live recording stretch), returns ``None``
    until the stretch has flushed past the line's span so playback never plays
    silence or a tiny premature stub.
    """
    if recorded is None or start_ms is None or end_ms is None or end_ms <= start_ms:
        return None
    ranges = tuple(recorded.recorded_ranges())
    # Allow pauses between stretches. The final word must have reached
    # disk, even if the optional trailing margin is still being recorded.
    if not ranges or (open_live and ranges[-1][1] < end_ms):
        return None
    if not any(max(start, start_ms) < min(end, end_ms) for start, end in ranges):
        return None
    clip_start = max(0, start_ms - margin_ms)
    clip_end = min(recorded.duration_ms, end_ms + margin_ms)
    if clip_end <= clip_start:
        return None
    if not any(max(start, clip_start) < min(end, clip_end) for start, end in ranges):
        return None
    return clip_start, clip_end


def has_playable_audio(found: RecordingSlice | None) -> bool:
    """True only when a resolved recording slice has non-empty audio to play."""
    if found is None:
        return False
    if found.clip_key is not None or found.held_clip is not None:
        return True
    if found.recorded is None or found.end_ms <= found.start_ms:
        return False
    return any(
        max(start, found.start_ms) < min(end, found.end_ms)
        for start, end in found.recorded.recorded_ranges()
    )


def decide_line_playback(
    target: PlaybackTarget,
    resolve_recording: Callable[[PlaybackTarget], RecordingSlice | None] | None,
) -> tuple[PlaybackSource, RecordingSlice | None]:
    """The one decision for every sentence Play: recording if ready, else voice.

    Lines still being heard (``target.live``) always fall back to voice until
    finished and flushed.
    """
    if target.live or resolve_recording is None:
        return PlaybackSource.VOICE, None
    found = resolve_recording(target)
    if has_playable_audio(found):
        return PlaybackSource.RECORDING, found
    return PlaybackSource.VOICE, None


def target_for_line(
    line: Line,
    saved: SavedLines,
    line_for: Callable[[CaptionId], LineRef | None] | None = None,
) -> PlaybackTarget | None:
    """Build a ``PlaybackTarget`` from a rendered caption or transcript line."""
    utterance = original_utterance(line)
    if utterance is None:
        return None
    text, language = utterance
    occ = saved.get(saved_key(line))
    sentence_id = str(occ[1]) if occ is not None else None
    ref = line_for(line.caption_id) if line_for is not None else None
    return PlaybackTarget(
        text=text,
        language=language,
        sentence_id=sentence_id,
        line_ref=ref,
        source_id=str(line.source),
        live=line.live,
        caption_id=line.caption_id,
    )
