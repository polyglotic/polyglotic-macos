"""Wire the one recording-first sentence playback path into `LineSpeaker` (2967)."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from typing import TYPE_CHECKING

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.listening.clip_limits import MARGIN
from polyglotic_desktop.ports.history import LineRef, SessionIndex
from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.views.sentence_playback import (
    PlaybackTarget,
    RecordingSlice,
    session_line_slice,
)
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.ui_next.views.lookup import Learner


def wire_sentence_playback(
    *,
    line_speaker: LineSpeaker,
    local_speaker: ClipSpeaker,
    word_speech: WordSpeech,
    hush: Sounding,
    clips: ClipRecorder,
    session_audio: SessionAudio | None,
    archive: SessionIndex | None,
    every_learner: Callable[[], tuple[Learner, ...]],
) -> Callable[[str], bool]:
    """Attach unified recording resolution and 2941 playback to `line_speaker`.

    Returns `has_sentence_clip(sentence_id)` routed through the same decision.
    """

    def _find_sentence(key: str) -> SavedSentence | None:
        sid = SentenceId(key)
        return next(
            (
                found
                for each in every_learner()
                if (found := each.vocabulary.sentence(sid)) is not None
            ),
            None,
        )

    def _open_recorded(
        session_id: str, live_sources: tuple[str, ...]
    ) -> tuple[RecordedSession | None, bool]:
        if session_audio is not None and (session_audio.root / session_id).is_dir():
            for source in live_sources:
                if clips.session_of(source) == session_id:
                    return (
                        session_audio.recorded_session(session_id, live_source=source),
                        True,
                    )
            closed = session_audio.recorded_session(session_id)
            if closed is not None:
                return closed, False
        return clips.store.session_audio(session_id), False

    def resolve_recording(target: PlaybackTarget) -> RecordingSlice | None:
        sentence = (
            _find_sentence(target.sentence_id)
            if target.sentence_id is not None
            else None
        )
        ref = target.line_ref
        if (
            ref is None
            and sentence is not None
            and sentence.session_id is not None
            and sentence.line_number is not None
        ):
            ref = LineRef(sentence.session_id, sentence.line_number)

        pending_delete = getattr(archive, "audio_deletion_pending", None)
        deleted = bool(
            ref is not None
            and callable(pending_delete)
            and pending_delete(ref.session_id)
        )
        row = None
        if archive is not None and ref is not None and not deleted:
            rows = archive.open_at(ref.session_id, ref.line_number, limit=1)
            if rows and rows[0].number == ref.line_number:
                row = rows[0]

        if target.sentence_id is not None and clips.has(target.sentence_id):
            return RecordingSlice(
                line_start_ms=row.start_ms if row is not None else None,
                line_end_ms=row.end_ms if row is not None else None,
                words_json=row.words_json if row is not None else "",
                heard_original=(
                    row.original
                    if row is not None
                    else sentence.heard_original
                    if sentence is not None
                    else ""
                ),
                clip_key=target.sentence_id,
                session_id=ref.session_id if ref is not None else None,
            )

        if (
            ref is None
            or row is None
            or row.start_ms is None
            or row.end_ms is None
            or row.end_ms <= row.start_ms
        ):
            return None

        live_sources = tuple(
            dict.fromkeys(src for src in (row.source_id, target.source_id) if src)
        )
        recorded, open_live = _open_recorded(ref.session_id, live_sources)
        span = session_line_slice(
            recorded,
            row.start_ms,
            row.end_ms,
            margin_ms=round(MARGIN.value * 1000),
            open_live=open_live,
        )
        if span is None or recorded is None:
            return None
        clip_start, clip_end = span
        return RecordingSlice(
            recorded=recorded,
            start_ms=clip_start,
            end_ms=clip_end,
            line_start_ms=row.start_ms,
            line_end_ms=row.end_ms,
            words_json=row.words_json,
            heard_original=row.original,
            session_id=ref.session_id,
        )

    def play_recording(
        slice_info: RecordingSlice,
        target: PlaybackTarget,
        play_key: object,
        ended: Callable[[bool], None],
    ) -> bool:
        voice = word_speech.voice(target.language, target.text)
        reported = False
        duration_ms = 0

        def load_blocks() -> Iterator[tuple[bytes, int]]:
            nonlocal duration_ms
            blocks: list[tuple[bytes, int]] = []
            if slice_info.clip_key is not None:
                blocks = [
                    (pcm, rate)
                    for pcm, rate in clips.playback(slice_info.clip_key)
                    if pcm
                ]
            if not blocks and slice_info.recorded is not None:
                blocks = [
                    (pcm, rate)
                    for pcm, rate in slice_info.recorded.playback(
                        slice_info.start_ms,
                        threading.Event(),
                        lambda _pos: None,
                        end_ms=slice_info.end_ms,
                    )
                    if pcm
                ]
            if blocks:
                duration_ms = round(
                    sum(len(pcm) / (2 * rate) for pcm, rate in blocks) * 1000
                )
            yield from blocks

        def sounding(at: float, seconds: float) -> None:
            nonlocal reported
            hush(at, seconds)
            if not reported and duration_ms > 0:
                reported = True
                line_speaker.report_recording_started(
                    play_key, at, duration_ms, slice_info
                )
                if target.sentence_id is not None:
                    line_speaker.report_clip_started(
                        target.sentence_id, at, duration_ms
                    )

        local_speaker.play_clip(
            load_blocks,
            sounding,
            ended,
            (target.text, voice) if voice else None,
        )
        return True

    def has_sentence_clip(key: str) -> bool:
        return line_speaker.has_recording(PlaybackTarget("", "", sentence_id=key))

    def listen_clip_first(
        key: str,
        text: str,
        language: str,
        ended: Callable[[bool], None],
    ) -> bool:
        target = PlaybackTarget(text=text, language=language, sentence_id=key)
        slice_info = resolve_recording(target)
        if slice_info is None:
            return False
        return play_recording(slice_info, target, target.play_key, ended)

    line_speaker.recording_resolver = resolve_recording
    line_speaker.play_recording = play_recording
    line_speaker.clip_first = listen_clip_first
    line_speaker.has_clip = has_sentence_clip
    return has_sentence_clip
