"""Connect recording-first sentence playback to `LineSpeaker`."""

from __future__ import annotations

import io
import logging
import sqlite3
import threading
import wave
from collections.abc import Callable, Iterator
from functools import partial
from typing import TYPE_CHECKING, NamedTuple

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.listening.clip_limits import MARGIN
from polyglotic_desktop.ports.history import LineRef, SessionIndex, SessionLine
from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.views.sentence_playback import (
    PlaybackTarget,
    RecordingSlice,
    session_line_slice,
)
from polyglotic_desktop.ui_next.word_speech import WordSpeech

if TYPE_CHECKING:
    import numpy as np

    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.session_audio import SessionAudio
    from polyglotic_desktop.ui_next.views.lookup import Learner

_log = logging.getLogger(__name__)


class _Deps(NamedTuple):
    line_speaker: LineSpeaker
    local_speaker: ClipSpeaker
    word_speech: WordSpeech
    hush: Sounding
    clips: ClipRecorder
    session_audio: SessionAudio | None
    archive: SessionIndex | None
    every_learner: Callable[[], tuple[Learner, ...]]


_SUPPORTED_EXPORT_FORMATS = frozenset({"mp3", "wav", "flac", "ogg"})
_MP3_SAMPLE_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
_OPUS_SAMPLE_RATES = (8000, 12000, 16000, 24000, 48000)


def _resample_pcm(
    audio_arr: np.ndarray[tuple[int, ...], np.dtype[np.int16]],
    rate: int,
    target_rate: int,
    channels: int,
) -> np.ndarray[tuple[int, ...], np.dtype[np.int16]]:
    import numpy as np

    float_audio = audio_arr.astype(np.float32) / 32768.0
    n_in = len(float_audio)
    n_out = max(1, round(n_in * target_rate / rate))
    x_in = np.arange(n_in, dtype=np.float32)
    x_out = np.linspace(0, max(0, n_in - 1), n_out, dtype=np.float32)
    if float_audio.ndim == 2:
        resampled = np.column_stack(
            [np.interp(x_out, x_in, float_audio[:, ch]) for ch in range(channels)]
        )
    else:
        resampled = np.interp(x_out, x_in, float_audio)
    return np.clip(np.rint(resampled * 32768.0), -32768, 32767).astype(np.int16)


def _wav_bytes(blocks: list[tuple[bytes, int]], channels: int = 1) -> bytes:
    rate = blocks[0][1]
    if rate <= 0 or channels < 1:
        return b""
    pcm = b"".join(data for data, r in blocks if data and r == rate)
    if not pcm:
        return b""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _encode_clip_bytes(
    blocks: list[tuple[bytes, int]], channels: int = 1, fmt: str = "mp3"
) -> tuple[bytes, str] | None:
    if not blocks:
        return None
    normalized = fmt.lower().lstrip(".")
    if normalized == "wav":
        data = _wav_bytes(blocks, channels)
        return (data, "wav") if data else None
    if normalized not in _SUPPORTED_EXPORT_FORMATS:
        _log.warning("unsupported clip export format: %s", fmt)
        return None
    rate = blocks[0][1]
    if rate <= 0 or channels < 1:
        return None
    pcm = b"".join(data for data, r in blocks if data and r == rate)
    if not pcm:
        return None
    import numpy as np
    import soundfile as sf

    def _fallback_wav() -> tuple[bytes, str] | None:
        data = _wav_bytes(blocks, channels)
        return (data, "wav") if data else None

    samples = np.frombuffer(pcm, dtype=np.int16)
    audio_data: object
    audio_arr: np.ndarray[tuple[int, ...], np.dtype[np.int16]]
    if channels > 1:
        usable = (len(samples) // channels) * channels
        if usable <= 0:
            return None
        audio_arr = samples[:usable].reshape(-1, channels)
        audio_data = audio_arr
    else:
        audio_arr = samples
        audio_data = audio_arr
    buf = io.BytesIO()
    if normalized == "mp3":
        if "MP3" not in sf.available_formats():
            _log.warning("libsndfile lacks MP3 support; falling back to WAV")
            return _fallback_wav()
        if "MPEG_LAYER_III" not in sf.available_subtypes("MP3"):
            _log.warning("libsndfile lacks MPEG_LAYER_III subtype; falling back to WAV")
            return _fallback_wav()
        if rate not in _MP3_SAMPLE_RATES:
            target_rate = 44100 if rate <= 44100 else 48000
            audio_data = _resample_pcm(audio_arr, rate, target_rate, channels)
            rate = target_rate
        try:
            sf.write(buf, audio_data, rate, format="MP3", subtype="MPEG_LAYER_III")
        except sf.LibsndfileError:
            _log.warning("MP3 encoding failed; falling back to WAV")
            return _fallback_wav()
        return (buf.getvalue(), "mp3") if buf.tell() else _fallback_wav()
    if normalized == "flac":
        sf.write(buf, audio_data, rate, format="FLAC", subtype="PCM_16")
        return (buf.getvalue(), "flac") if buf.tell() else None
    subtypes = sf.available_subtypes("OGG")
    if "OPUS" in subtypes:
        if rate not in _OPUS_SAMPLE_RATES:
            target_rate = 48000
            audio_data = _resample_pcm(audio_arr, rate, target_rate, channels)
            rate = target_rate
        sf.write(buf, audio_data, rate, format="OGG", subtype="OPUS")
        return (buf.getvalue(), "ogg") if buf.tell() else None
    if "VORBIS" in subtypes:
        sf.write(buf, audio_data, rate, format="OGG", subtype="VORBIS")
        return (buf.getvalue(), "ogg") if buf.tell() else None
    _log.warning("libsndfile has no usable OGG subtype")
    return None


def _stretch_blocks(
    raw_blocks: list[tuple[bytes, int]], speed: float
) -> list[tuple[bytes, int]]:
    if speed == 1.0 or not raw_blocks:
        return raw_blocks
    import numpy as np

    from polyglotic_desktop.app.transcript_player import _wsola

    out: list[tuple[bytes, int]] = []
    for pcm, rate in raw_blocks:
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
        if len(samples) >= 32:
            scaled = _wsola(samples, speed, rate)
            pcm = np.clip(np.rint(scaled), -32768, 32767).astype(np.int16).tobytes()
        out.append((pcm, rate))
    return out


def _open_recorded(
    d: _Deps, session_id: str, source: str | None
) -> tuple[RecordedSession | None, bool]:
    if d.session_audio is not None and (d.session_audio.root / session_id).is_dir():
        # Keep the source filter after recording stops: inputs can overlap.
        live = (
            d.clips.session_of(source) == session_id
            if source is not None
            else d.clips.has_active_session(session_id)
        )
        if not live:
            d.clips.wait_closed(session_id)
        audio = d.session_audio.recorded_session(
            session_id, live_source=source, include_open=source is None and live
        )
        if audio is not None or live:
            return audio, live
    return d.clips.store.session_audio(session_id), False


def _resolve_context(
    d: _Deps, target: PlaybackTarget
) -> tuple[
    SavedSentence | None,
    LineRef | None,
    bool,
    SessionLine | None,
    Callable[[], bytes] | None,
]:
    sentence = None
    if target.sentence_id is not None:
        sid = SentenceId(target.sentence_id)
        for each in d.every_learner():
            if (sentence := each.vocabulary.sentence(sid)) is not None:
                break
    ref = target.line_ref
    if (
        ref is None
        and sentence
        and sentence.session_id
        and sentence.line_number is not None
    ):
        ref = LineRef(sentence.session_id, sentence.line_number)
    pending = getattr(d.archive, "audio_deletion_pending", None)
    deleted = bool(ref and callable(pending) and pending(ref.session_id))
    row: SessionLine | None = None
    if d.archive is not None and ref is not None and not deleted:
        try:
            rows = d.archive.open_at(ref.session_id, ref.line_number, limit=1)
        except (RuntimeError, OSError, sqlite3.Error):
            rows = []
        if rows and rows[0].number == ref.line_number:
            row = rows[0]
    held = (
        d.clips.held_clip(target.source_id, target.caption_id)
        if not deleted
        and target.sentence_id is None
        and target.source_id
        and target.caption_id
        else None
    )
    return sentence, ref, deleted, row, held


def _resolve_recording(d: _Deps, target: PlaybackTarget) -> RecordingSlice | None:
    sentence, ref, deleted, row, held = _resolve_context(d, target)

    def pick(lo: int, hi: int, *, with_margin: bool = False) -> RecordingSlice | None:
        if deleted or ref is None or hi <= lo:
            return None
        src = (row.source_id if row is not None else "") or target.source_id
        rec, open_live = _open_recorded(d, ref.session_id, src)
        margin = round(MARGIN.value * 1000) if with_margin else 0
        span = session_line_slice(rec, lo, hi, margin_ms=margin, open_live=open_live)
        if span is None or rec is None:
            return None
        return RecordingSlice(
            recorded=rec,
            start_ms=span[0],
            end_ms=span[1],
            line_start_ms=lo,
            line_end_ms=hi,
            words_json=row.words_json if row is not None else "",
            heard_original=row.original if row is not None else target.text,
            session_id=ref.session_id,
        )

    if (
        target.clip_start_ms is not None
        and target.clip_end_ms is not None
        and (found := pick(target.clip_start_ms, target.clip_end_ms)) is not None
    ):
        return found
    if held is not None or (
        target.sentence_id is not None and d.clips.has(target.sentence_id)
    ):
        heard = row.original if row else (sentence.heard_original if sentence else "")
        start = (
            max(0, row.start_ms - round(MARGIN.value * 1000))
            if held and row and row.start_ms
            else 0
        )
        return RecordingSlice(
            held_clip=held,
            start_ms=start,
            line_start_ms=row.start_ms if row else None,
            line_end_ms=row.end_ms if row else None,
            words_json=row.words_json if row else "",
            heard_original=heard,
            clip_key=target.sentence_id,
            session_id=ref.session_id if ref else None,
        )
    if (
        sentence
        and sentence.clip_start_ms is not None
        and sentence.clip_end_ms is not None
        and (found := pick(sentence.clip_start_ms, sentence.clip_end_ms)) is not None
    ):
        return found
    if row is None or row.start_ms is None or row.end_ms is None:
        return None
    return pick(row.start_ms, row.end_ms, with_margin=True)


def _slice_blocks(
    d: _Deps, slice_info: RecordingSlice, speed: float = 1.0, check_key: object = None
) -> tuple[list[tuple[bytes, int]], bool, int]:
    if slice_info.held_clip is not None:
        import soundfile as sf

        if check_key is not None and not d.line_speaker.recording_current(check_key):
            return [], False, 1
        audio = slice_info.held_clip()
        if not audio:
            return [], False, 1
        pcm, rate = sf.read(io.BytesIO(audio), dtype="int16")
        if check_key is not None and (
            not d.line_speaker.recording_current(check_key)
            or not slice_info.held_clip()
        ):
            return [], False, 1
        ch = int(pcm.shape[1]) if pcm.ndim > 1 else 1
        return [(pcm.tobytes(), int(rate))], False, ch
    key = slice_info.clip_key
    blocks = [(p, r) for p, r in d.clips.playback(key) if p] if key is not None else []
    if not blocks and slice_info.recorded is not None:
        blocks = [
            (pcm, r)
            for pcm, r in slice_info.recorded.playback(
                slice_info.start_ms,
                threading.Event(),
                lambda _pos: None,
                speed=speed,
                end_ms=slice_info.end_ms,
            )
            if pcm
        ]
        return blocks, bool(blocks), 1
    return blocks, False, 1


def _resolve_padded_recording(
    d: _Deps, target: PlaybackTarget, context_pad_ms: int
) -> RecordingSlice | None:
    if context_pad_ms <= 0:
        return None
    sentence, ref, deleted, row, _held = _resolve_context(d, target)
    if deleted or ref is None:
        return None
    if target.clip_start_ms is not None and target.clip_end_ms is not None:
        lo, hi = target.clip_start_ms, target.clip_end_ms
    elif (
        sentence is not None
        and sentence.clip_start_ms is not None
        and sentence.clip_end_ms is not None
    ):
        lo, hi = sentence.clip_start_ms, sentence.clip_end_ms
    elif row is not None and row.start_ms is not None and row.end_ms is not None:
        lo, hi = row.start_ms, row.end_ms
    else:
        return None
    if hi <= lo:
        return None
    src = (row.source_id if row is not None else "") or target.source_id
    rec, open_live = _open_recorded(d, ref.session_id, src)
    if rec is None:
        return None
    span = session_line_slice(
        rec,
        max(0, lo - context_pad_ms),
        hi + context_pad_ms,
        margin_ms=0,
        open_live=open_live,
    )
    if span is None:
        return None
    return RecordingSlice(
        recorded=rec,
        start_ms=span[0],
        end_ms=span[1],
        line_start_ms=lo,
        line_end_ms=hi,
        words_json=row.words_json if row is not None else "",
        heard_original=row.original if row is not None else target.text,
        session_id=ref.session_id,
    )


def _resolve_clip_bytes(
    d: _Deps,
    target: PlaybackTarget,
    *,
    fmt: str = "mp3",
    context_pad_ms: int = 0,
) -> tuple[bytes, str] | None:
    slice_info = (
        _resolve_padded_recording(d, target, context_pad_ms)
        if context_pad_ms > 0
        else None
    )
    if slice_info is None:
        slice_info = _resolve_recording(d, target)
    if slice_info is None:
        return None
    try:
        blocks, _stretched, channels = _slice_blocks(d, slice_info)
        return _encode_clip_bytes(blocks, channels, fmt)
    except Exception as exc:
        # Allow LibsndfileError without eagerly importing soundfile on WAV paths.
        if (
            not isinstance(exc, (OSError, RuntimeError, ValueError, wave.Error))
            and type(exc).__name__ != "LibsndfileError"
        ):
            raise
        _log.warning("clip export failed (%s)", type(exc).__name__)
        return None


def _play_recording(
    d: _Deps,
    slice_info: RecordingSlice,
    target: PlaybackTarget,
    play_key: object,
    ended: Callable[[bool], None],
) -> bool:
    voice = d.word_speech.voice(target.language, target.text)
    speed = max(0.5, min(2.0, float(d.line_speaker.active_rate)))
    reported, duration_ms = False, 0

    def load_blocks() -> Iterator[tuple[bytes, int]]:
        nonlocal duration_ms
        blocks, stretched, _ = _slice_blocks(d, slice_info, speed, play_key)
        if blocks:
            played_ms = sum(len(pcm) / (2 * rate) for pcm, rate in blocks) * 1000
            # Report 1x media duration so karaoke playheads scale by active_rate.
            duration_ms = round(played_ms * speed if stretched else played_ms)
            if not stretched:
                blocks = _stretch_blocks(blocks, speed)
        yield from blocks

    def sounding(at: float, seconds: float) -> None:
        nonlocal reported
        d.hush(at, seconds)
        if not reported and duration_ms > 0:
            reported = True
            ls = d.line_speaker
            ls.report_recording_started(play_key, at, duration_ms, slice_info)
            if target.sentence_id is not None:
                ls.report_clip_started(target.sentence_id, at, duration_ms)

    hint = (target.text, voice) if voice else None
    d.local_speaker.play_clip(load_blocks, sounding, ended, hint)
    return True


def _listen_clip_first(
    d: _Deps, key: str, text: str, language: str, ended: Callable[[bool], None]
) -> bool:
    target = PlaybackTarget(text=text, language=language, sentence_id=key)
    if (s := _resolve_recording(d, target)) is None:
        return False
    return _play_recording(d, s, target, target.play_key, ended)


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
    """Use the same recording selection for playback and clip availability."""
    deps = _Deps(
        line_speaker,
        local_speaker,
        word_speech,
        hush,
        clips,
        session_audio,
        archive,
        every_learner,
    )
    has_clip = lambda k: line_speaker.has_recording(
        PlaybackTarget("", "", sentence_id=k)
    )
    line_speaker.recording_resolver = partial(_resolve_recording, deps)
    line_speaker.play_recording = partial(_play_recording, deps)
    line_speaker.clip_first = partial(_listen_clip_first, deps)
    line_speaker.has_clip = has_clip
    line_speaker.clip_bytes = partial(_resolve_clip_bytes, deps)
    return has_clip
