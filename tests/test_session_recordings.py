"""Whole-session recordings use History's reserved durable identity."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import numpy as np
import pytest
import soundfile as sf

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording

NOW = datetime(2026, 12, 4, tzinfo=UTC)
STRETCH_FRAMES = VAD_SAMPLE_RATE // 4


def _tone(frequency_hz: float) -> np.ndarray:
    at = np.arange(STRETCH_FRAMES, dtype=np.float32) / VAD_SAMPLE_RATE
    return (0.4 * np.sin(2 * np.pi * frequency_hz * at)).astype(np.float32)


def _dominant_frequency(samples: np.ndarray) -> float:
    spectrum = np.abs(np.fft.rfft(samples))
    return float(np.fft.rfftfreq(len(samples), 1 / VAD_SAMPLE_RATE)[spectrum.argmax()])


def _finished(source: str) -> CaptionUpdate:
    language = Language("en")
    return CaptionUpdate(
        CaptionId(f"{source}-caption"),
        SourceId(source),
        CaptionKind.FINISHED,
        (Clause("Synthetic lesson audio."),),
        language,
        (language,),
    )


@pytest.mark.parametrize("record_before_caption", [True, False])
def test_recording_started_before_the_first_caption_adopts_the_durable_history_id(
    tmp_path: Path, record_before_caption: bool
) -> None:
    history_path = tmp_path / "history.db"
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"), session_audio=audio, clock=lambda: 1.0
    )
    live = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(), now=NOW),
        rules=Retention(),
        now=lambda: NOW,
        enabled=True,
        recording=clips,
    )
    assert live is not None

    first = _tone(440)
    second = _tone(880)

    def start_recording() -> None:
        clips.start(
            "lesson",
            "Synthetic",
            ClipMode.SESSION,
            session_id=live.session_id_for("lesson"),
            session_origin=live.session_origin,
        )

    try:
        if record_before_caption:
            start_recording()
            clips.frame("lesson", 1.0, first)
            clips.drain()
        live(_finished("lesson"))
        live(_finished("other-real-session"))
        if record_before_caption:
            clips.frame("lesson", 1.25, second)
        else:
            start_recording()
            clips.frame("lesson", 1.0, first)
        clips.stop("lesson")
        live.close()
        clips.drain()

        reopened = SqliteHistory(history_path, rules=Retention(), now=NOW)
        try:
            sessions = {row.source_id: row.id for row in reopened.list_sessions()}
        finally:
            reopened.close()

        # Row 113 marker: the durable database identity locates the original packets.
        [recording] = (audio.root / sessions["lesson"]).glob("*.opus")
        with audio.read(sessions["lesson"], recording.name) as readable:
            decoded, rate = sf.read(readable, dtype="float32")
        assert rate == VAD_SAMPLE_RATE
        expected_frames = STRETCH_FRAMES * (2 if record_before_caption else 1)
        assert len(decoded) == expected_frames
        assert np.sqrt(np.mean(decoded**2)) > 0.1
        assert _dominant_frequency(decoded[:STRETCH_FRAMES]) == pytest.approx(
            440, abs=5
        )
        if record_before_caption:
            assert _dominant_frequency(decoded[STRETCH_FRAMES:]) == pytest.approx(
                880, abs=5
            )
        metadata = json.loads(
            recording.with_suffix(".json").read_text(encoding="utf-8")
        )
        assert metadata["end_ms"] - metadata["start_ms"] == round(
            expected_frames * 1000 / VAD_SAMPLE_RATE
        )
        assert not (audio.root / sessions["other-real-session"]).exists()
        assert sorted(path.name for path in audio.root.iterdir()) == [
            sessions["lesson"]
        ]
    finally:
        clips.close()


def test_recovered_opus_replays_the_original_history_clock(tmp_path: Path) -> None:
    root = tmp_path / "session-recordings"
    history_id = "kept-session"
    origin = 100.0
    now = 102.25
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"),
        session_audio=SessionAudio(root),
        clock=lambda: now,
    )
    try:
        clips.start(
            "lesson",
            "Synthetic",
            ClipMode.SESSION,
            session_id=history_id,
            session_origin=origin,
        )
        clips.frame("lesson", now, _tone(440))
        clips.stop("lesson")
        now = 112.25
        clips.start(
            "lesson",
            "Synthetic",
            ClipMode.SESSION,
            session_id=history_id,
            session_origin=origin,
        )
        clips.frame("lesson", now, _tone(880))
    finally:
        clips.close()

    _, last_sidecar = sorted((root / history_id).glob("*.json"))
    # The process ended before committing the final sidecar.
    metadata = json.loads(last_sidecar.read_text(encoding="utf-8"))
    metadata["end_ms"] = None
    last_sidecar.write_text(json.dumps(metadata), encoding="utf-8")

    reopened = SessionAudio(root)
    session = reopened.recorded_session(history_id)
    assert session is not None and session.has_history_timing
    assert list(session.recorded_ranges()) == [(2250, 2500), (12250, 12500)]
    assert session.duration_ms == 12500
    for requested, start, frequency in [(0, 2250, 440), (7000, 12250, 880)]:
        progress: list[int] = []
        chunks = session.playback(requested, Event(), progress.append)
        pcm, rate = next(chunks)
        assert progress == [start] and rate == VAD_SAMPLE_RATE
        assert _dominant_frequency(np.frombuffer(pcm, dtype="<i2")) == pytest.approx(
            frequency, abs=5
        )
        chunks.close()


def test_sentence_and_recent_clips_keep_the_shared_local_session(
    tmp_path: Path,
) -> None:
    store = ClipStore(tmp_path / "clips.db")
    clips = ClipRecorder(store, clock=lambda: 0)
    sentence_audio = np.tile(_tone(440), 4)
    recent_audio = _tone(880)
    neighbour_audio = _tone(660)

    try:
        clips.start("lesson", "Synthetic sentence", ClipMode.SENTENCE)
        clips.frame("lesson", 0, sentence_audio)
        clips.mark("lesson", "caption", 0.25, 0.5)
        clips.save_sentence("sentence", [("lesson", "caption")])
        clips.drain()

        clips.start("video", "Synthetic recent", ClipMode.RECENT)
        clips.frame("video", 0, recent_audio)
        clips.clip_recent("video")
        clips.drain()

        original = store.recordings()
        assert len(original) == 2
        [original_session] = {recording.session for recording in original}
        assert all(list(store.playback(recording.key)) for recording in original)

        clips.end_session()
        clips.start("neighbour", "Neighbouring recent", ClipMode.RECENT)
        clips.frame("neighbour", 0, neighbour_audio)
        clips.clip_recent("neighbour")
        clips.drain()
        [neighbour] = [
            recording
            for recording in store.recordings()
            if recording.session != original_session
        ]
        assert list(store.playback(neighbour.key))

        clips.delete(original_session)
        clips.drain()
        assert [recording.key for recording in store.recordings()] == [neighbour.key]
        assert list(store.playback(neighbour.key))
    finally:
        clips.close()


def test_recording_stopped_before_a_finished_caption_leaves_no_orphan(
    tmp_path: Path,
) -> None:
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(
        ClipStore(tmp_path / "clips.db"), session_audio=audio, clock=lambda: 1.0
    )
    live = caption_archive(
        lambda: SqliteHistory(tmp_path / "history.db", rules=Retention(), now=NOW),
        rules=Retention(),
        now=lambda: NOW,
        enabled=True,
        recording=clips,
    )
    assert live is not None
    session_id = live.session_id_for("lesson")

    try:
        clips.start("lesson", "Synthetic", ClipMode.SESSION, session_id=session_id)
        clips.frame("lesson", 1.0, _tone(440))
        clips.stop("lesson")
        finished = live.finish_session()
        clips.drain()

        assert finished.complete.result(timeout=5) == {}
        assert not (audio.root / session_id).exists()
        reopened = SqliteHistory(tmp_path / "history.db", rules=Retention(), now=NOW)
        try:
            assert reopened.list_sessions() == []
        finally:
            reopened.close()
    finally:
        live.close()
        clips.close()


def _record_session_stretches(
    tmp_path: Path, *session_ids: str
) -> tuple[ClipRecorder, ClipStore, SessionAudio]:
    """A ClipRecorder with session audio, one SESSION stretch recorded and
    stopped under each History id, the worker drained."""
    store = ClipStore(tmp_path / "clips.db")
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(store, session_audio=audio, clock=lambda: 1.0)
    for number, session_id in enumerate(session_ids):
        source = f"source-{number}"
        clips.start(source, "Synthetic", ClipMode.SESSION, session_id=session_id)
        clips.frame(source, 1.0, _tone(440 + 220 * number))
        clips.stop(source)
    clips.drain()
    for session_id in session_ids:
        folder = audio.root / session_id
        assert sorted(path.suffix for path in folder.iterdir()) == [".json", ".opus"]
    return clips, store, audio


def test_deleting_a_history_session_removes_its_session_audio(tmp_path: Path) -> None:
    """Deleting one History session's audio removes that session's folder
    (its .opus and .json) and leaves another session's recording alone
    (desk desktop-fd1, PR #1537, fix 2)."""
    clips, _store, audio = _record_session_stretches(tmp_path, "history-1", "history-2")
    try:
        clips.delete("history-1")
        clips.drain()
        assert not (audio.root / "history-1").exists()
        kept = audio.root / "history-2"
        assert sorted(path.suffix for path in kept.iterdir()) == [".json", ".opus"]
    finally:
        clips.close()


def test_audio_deletion_finishes_after_reader_and_keeps_saved_and_neighbour(
    tmp_path: Path,
) -> None:
    store = ClipStore(tmp_path / "clips.db")
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(store, session_audio=audio)
    target, neighbour = "target", "neighbour"
    samples = _tone(440)
    pcm = np.rint(samples * 32768).astype(np.int16)
    for key, session, mode in (
        ("target-flac", target, ClipMode.SESSION),
        ("same-session-saved", target, ClipMode.SENTENCE),
        ("neighbour-flac", neighbour, ClipMode.SESSION),
    ):
        store.append(Recording(key, session, 0, mode, session, 0), [(0, flac(pcm))])
    for session in (target, neighbour):
        writer = audio.open(session, session, session, 0)
        writer.write(samples)
        writer.close()

    finished = Event()
    results: list[bool] = []

    def complete(success: bool) -> None:
        results.append(success)
        finished.set()

    try:
        (target_path,) = (audio.root / target).glob("*.opus")
        with (
            audio.read(target, target_path.name) as pinned,
            pinned.open("rb") as stream,
        ):
            assert stream.read(4) == b"OggS"
            audio.prevent_playback(target)
            with pytest.raises(FileNotFoundError), audio.read(target, target_path.name):
                pass
            clips.discard_session(target, finished=complete)
            assert not finished.is_set() and target_path.is_file()
        assert finished.wait(5)
        assert results == [True]
        assert audio.recorded_session(target) is None
        assert store.session_audio(target) is None
        assert store.session_audio(neighbour) is not None
        assert audio.recorded_session(neighbour) is not None
        (chunk,) = store.playback("same-session-saved")
        assert chunk == (pcm.tobytes(), VAD_SAMPLE_RATE)
    finally:
        clips.close()


def test_deleting_everything_removes_all_session_audio(tmp_path: Path) -> None:
    """Deleting everything empties the clip store and leaves no session
    recording on disk (desk desktop-fd1, PR #1537, fix 1: red at
    782774636077, where both folders stayed)."""
    clips, store, audio = _record_session_stretches(tmp_path, "history-1", "history-2")
    try:
        clips.delete()
        clips.drain()
        assert store.recordings() == []
        assert list(audio.root.rglob("*.opus")) == []
        assert list(audio.root.rglob("*.json")) == []
    finally:
        clips.close()
