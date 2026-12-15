"""Whole-session recordings use History's reserved durable identity."""

from __future__ import annotations

import json
import sqlite3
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


def _guarded_signal(frequency_hz: float) -> np.ndarray:
    """1.5 s signal: [+0.9 guard (0..0.5s), tone (0.5..1.0s), -0.9 guard (1.0..1.5s)]."""
    half = VAD_SAMPLE_RATE // 2
    t = np.arange(half, dtype=np.float32) / VAD_SAMPLE_RATE
    left_guard = np.full(half, 0.9, dtype=np.float32)
    body = (0.35 * np.sin(2 * np.pi * frequency_hz * t)).astype(np.float32)
    right_guard = np.full(half, -0.9, dtype=np.float32)
    return np.concatenate((left_guard, body, right_guard))


def _pcm_from_clip(store: ClipStore, key: str) -> np.ndarray:
    chunks = [np.frombuffer(data, dtype="<i2") for data, _ in store.playback(key)]
    assert chunks, f"clip {key!r} produced no audio"
    return np.concatenate(chunks)


def test_owned_audio_is_one_exact_span(tmp_path: Path) -> None:
    """Two simultaneous sources with identical times and guard samples on both sides.

    Exercises live save+flush and post-finalisation save, rejects mismatched,
    empty and ambiguous overlapping sources, and admits zero guard samples.
    """
    store = ClipStore(tmp_path / "clips.db")
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(store, session_audio=audio, clock=lambda: 0.0)
    session_id = "dual-session"
    src_a_pcm = _guarded_signal(440.0)
    src_b_pcm = _guarded_signal(752.0)
    half = VAD_SAMPLE_RATE // 2

    try:
        # Start two simultaneous sources on the same session clock [0, 1500 ms).
        clips.start(
            "src-a",
            "Source A",
            ClipMode.SESSION,
            session_id=session_id,
            session_origin=0.0,
        )
        clips.start(
            "src-b",
            "Source B",
            ClipMode.SESSION,
            session_id=session_id,
            session_origin=0.0,
        )
        clips.frame("src-a", 0.0, src_a_pcm)
        clips.frame("src-b", 0.0, src_b_pcm)
        clips.drain()

        # Live save while both session writers are still open (defers to flush/finalisation).
        clips.save_sentence_span(
            "owned-a-live",
            session_id,
            "src-a",
            500,
            1000,
            margin_ms=0,
            label="Source A",
        )
        clips.drain()

        # Flush / finalise both live sources.
        clips.stop("src-a")
        clips.stop("src-b")
        clips.drain()

        # Post-finalisation save of the second simultaneous source.
        clips.save_sentence_span(
            "owned-b-sealed",
            session_id,
            "src-b",
            500,
            1000,
            margin_ms=0,
            label="Source B",
        )
        # Reject mismatched and empty sources.
        clips.save_sentence_span(
            "bad-missing", session_id, "src-unknown", 500, 1000, margin_ms=0
        )
        clips.save_sentence_span("bad-empty", session_id, "", 500, 1000, margin_ms=0)
        clips.drain()

        assert not store.has("bad-missing")
        assert not store.has("bad-empty")

        # Independent span oracle read directly from each sealed Opus file.
        opus_by_source: dict[str, Path] = {}
        for sidecar in sorted((audio.root / session_id).glob("*.json")):
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
            opus_by_source[meta["source"]] = sidecar.with_suffix(".opus")
        assert set(opus_by_source) == {"src-a", "src-b"}

        for key, source, expected_hz in (
            ("owned-a-live", "src-a", 440.0),
            ("owned-b-sealed", "src-b", 752.0),
        ):
            assert store.has(key)
            oracle_f32, rate = sf.read(
                opus_by_source[source], start=half, frames=half, dtype="float32"
            )
            assert rate == VAD_SAMPLE_RATE and len(oracle_f32) == half
            oracle_i16 = np.rint(np.clip(oracle_f32, -1, 32767 / 32768) * 32768).astype(
                np.int16
            )
            actual = _pcm_from_clip(store, key)
            assert len(actual) == half, (
                f"expected exact {half} frames, got {len(actual)}"
            )
            assert np.array_equal(actual, oracle_i16)
            assert _dominant_frequency(actual.astype(np.float32)) == pytest.approx(
                expected_hz, abs=5
            )

        # Ambiguous overlapping Opus files for the same source must be rejected.
        dup = audio.open(session_id, "src-a", "Source A duplicate", 0)
        dup.write(src_b_pcm)
        dup.close()
        clips.save_sentence_span(
            "bad-ambiguous", session_id, "src-a", 500, 1000, margin_ms=0
        )
        clips.drain()
        assert not store.has("bad-ambiguous")

        # Legacy ClipStore FLAC session recording: exact span, no guards, reject ambiguity.
        legacy_session = "legacy-flac-session"
        legacy_i16 = np.rint(np.clip(src_a_pcm, -1, 32767 / 32768) * 32768).astype(
            np.int16
        )
        other_i16 = np.rint(np.clip(src_b_pcm, -1, 32767 / 32768) * 32768).astype(
            np.int16
        )
        store.append(
            Recording("leg-a", legacy_session, 0.0, ClipMode.SESSION, "src-a", 0),
            [(0, flac(legacy_i16))],
            history_origin_frame=0,
        )
        store.append(
            Recording("leg-b", legacy_session, 0.0, ClipMode.SESSION, "src-b", 0),
            [(0, flac(other_i16))],
            history_origin_frame=0,
        )
        clips.save_sentence_span(
            "legacy-owned-a", legacy_session, "src-a", 500, 1000, margin_ms=0
        )
        clips.drain()
        legacy_actual = _pcm_from_clip(store, "legacy-owned-a")
        assert len(legacy_actual) == half
        assert np.array_equal(legacy_actual, legacy_i16[half : half * 2])
        # Zero lossless guard samples (guards sit at +/-0.9 -> +/-29491; body peaks at 0.35).
        assert float(np.max(np.abs(legacy_actual))) / 32768.0 < 0.7

        # Overlapping duplicate legacy recording with same source must be rejected.
        store.append(
            Recording("leg-a-dup", legacy_session, 0.0, ClipMode.SESSION, "src-a", 0),
            [(0, flac(other_i16))],
            history_origin_frame=0,
        )
        clips.save_sentence_span(
            "legacy-ambiguous", legacy_session, "src-a", 500, 1000, margin_ms=0
        )
        clips.drain()
        assert not store.has("legacy-ambiguous")
    finally:
        clips.close()


def test_delete_all_releases_held_session_and_erases_all_folders(
    tmp_path: Path,
) -> None:
    """H1: delete(session=None) releases active _session_holds, erases all folders,
    runs finished(), and never re-seals a held session on close()."""
    store = ClipStore(tmp_path / "clips.sqlite")
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(store, session_audio=audio, clock=lambda: 0.0)
    sid_held = "00000000-0000-0000-0000-000000000001"
    sid_later = "zzzzzzzz-0000-0000-0000-000000000002"
    finished = Event()

    try:
        writer = audio.open(sid_later, "src-b", "Source B", 0)
        writer.write(_tone(752.0))
        writer.close()
        store.append(
            Recording("owned-1", sid_later, 1.0, ClipMode.SENTENCE, "src-b", 0),
            [(0, flac(np.rint(_tone(440.0) * 32768).astype(np.int16)))],
        )

        clips.start(
            "src-a",
            "Source A",
            ClipMode.SESSION,
            session_id=sid_held,
            session_origin=0.0,
        )
        clips.frame("src-a", 0.0, _tone(440.0))
        clips.drain()
        clips.hold_session(sid_held).result(timeout=5)

        clips.delete(session=None, finished=finished.set)
        clips.drain()

        assert finished.is_set(), "delete(None) failed to invoke finished()"
        assert store.recordings() == []
        assert not (audio.root / sid_held).exists()
        assert not (audio.root / sid_later).exists()
    finally:
        clips.close()

    surviving = sorted(
        str(p.relative_to(audio.root)) for p in audio.root.rglob("*") if p.is_file()
    )
    assert surviving == [], f"files survived delete(None)+close(): {surviving}"

    # SessionAudio.delete_all() must still erase later folders if an earlier one fails.
    class _BusyFirstAudio(SessionAudio):
        def delete(self, session: str) -> None:
            if session == "000-busy":
                raise PermissionError("simulated WinError 32")
            super().delete(session)

    busy_audio = _BusyFirstAudio(tmp_path / "busy-recordings")
    for sid in ("000-busy", "zzz-ok"):
        w = busy_audio.open(sid, "src-a", "Source A", 0)
        w.write(_tone(440.0))
        w.close()
    with pytest.raises(PermissionError, match="WinError 32"):
        busy_audio.delete_all()
    assert not (busy_audio.root / "zzz-ok").exists()


def test_pending_live_span_survives_prevent_playback_and_discard_session(
    tmp_path: Path,
) -> None:
    """H2: pending live sentence spans cut cleanly before session deletion even when
    prevent_playback(sid) runs first, while excluded-app discards drop them."""
    store = ClipStore(tmp_path / "clips.sqlite")
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(store, session_audio=audio, clock=lambda: 0.0)
    half = VAD_SAMPLE_RATE // 2
    try:
        # Case 1: queued in _pending_spans before prevent_playback + discard_session.
        sid1 = "live-del-queued"
        sig1 = _guarded_signal(440.0)
        oracle_w = audio.open("oracle-1", "src-a", "Source A", 0)
        oracle_w.write(sig1)
        oracle_w.close()
        (oracle_opus,) = (audio.root / "oracle-1").glob("*.opus")
        oracle_f32, rate = sf.read(
            oracle_opus, start=half, frames=half, dtype="float32"
        )
        assert rate == VAD_SAMPLE_RATE and len(oracle_f32) == half
        oracle1_i16 = np.rint(np.clip(oracle_f32, -1, 32767 / 32768) * 32768).astype(
            np.int16
        )

        clips.start(
            "src-a", "Source A", ClipMode.SESSION, session_id=sid1, session_origin=0.0
        )
        clips.frame("src-a", 0.0, sig1)
        clips.drain()
        clips.save_sentence_span(
            "sent-queued", sid1, "src-a", 500, 1000, margin_ms=0, label="Source A"
        )
        clips.drain()
        audio.prevent_playback(sid1)
        clips.discard_session(sid1)
        clips.drain()
        assert not (audio.root / sid1).exists()
        assert store.has("sent-queued")
        pcm1 = _pcm_from_clip(store, "sent-queued")
        assert len(pcm1) == half
        assert np.array_equal(pcm1, oracle1_i16)
        assert _dominant_frequency(pcm1.astype(np.float32)) == pytest.approx(
            440.0, abs=5
        )

        # Case 2: immediate back-to-back save_sentence_span + prevent_playback + discard_session
        # without an intervening drain() (UI thread race).
        sid2 = "live-del-race"
        clips.start(
            "src-a", "Source A", ClipMode.SESSION, session_id=sid2, session_origin=0.0
        )
        clips.frame("src-a", 0.0, _guarded_signal(752.0))
        clips.drain()
        clips.save_sentence_span(
            "sent-race", sid2, "src-a", 500, 1000, margin_ms=0, label="Source A"
        )
        audio.prevent_playback(sid2)
        clips.discard_session(sid2)
        clips.drain()
        assert not (audio.root / sid2).exists()
        assert store.has("sent-race")
        pcm2 = _pcm_from_clip(store, "sent-race")
        assert len(pcm2) == half
        assert _dominant_frequency(pcm2.astype(np.float32)) == pytest.approx(
            752.0, abs=5
        )

        # Case 3: excluded app discard cancels pending spans and never cuts owned clip.
        sid3 = "live-del-excluded"
        clips.start(
            "src-a", "Source A", ClipMode.SESSION, session_id=sid3, session_origin=0.0
        )
        clips.frame("src-a", 0.0, _guarded_signal(440.0))
        clips.drain()
        clips.save_sentence_span(
            "sent-excluded", sid3, "src-a", 500, 1000, margin_ms=0, label="Source A"
        )
        clips.cancel_pending_spans(sid3)
        audio.prevent_playback(sid3)
        clips.discard_session(sid3, keep_pending_spans=False)
        clips.drain()
        assert not (audio.root / sid3).exists()
        assert not store.has("sent-excluded")
    finally:
        clips.close()


def test_pending_live_span_has_matches_playback_until_finalised(
    tmp_path: Path,
) -> None:
    """M1: while a span waits in _pending_spans, clips.has() must not lie True while
    playback() and sentence_flac() are empty."""
    store = ClipStore(tmp_path / "clips.sqlite")
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(store, session_audio=audio, clock=lambda: 0.0)
    sid = "live-pending-has"
    try:
        clips.start(
            "src-a", "Source A", ClipMode.SESSION, session_id=sid, session_origin=0.0
        )
        clips.frame("src-a", 0.0, _guarded_signal(440.0))
        clips.drain()
        clips.save_sentence_span("sent-live", sid, "src-a", 500, 1000, margin_ms=0)
        clips.drain()

        assert not clips.has("sent-live")
        assert list(clips.playback("sent-live")) == []
        assert clips.sentence_flac("sent-live") is None

        clips.stop("src-a")
        clips.drain()
        assert clips.has("sent-live")
        assert len(list(clips.playback("sent-live"))) == 1
        assert clips.sentence_flac("sent-live") is not None
    finally:
        clips.close()


def test_span_pcm_rejects_bad_sidecar_and_empty_resample_slice(
    tmp_path: Path,
) -> None:
    """L2: span_pcm rejects bool start_ms/end_ms, end_ms < start_ms, and empty slices
    in non-16 kHz resampling without raising ValueError."""
    audio = SessionAudio(tmp_path / "session-recordings")
    sid = "edge-sidecar"
    w = audio.open(sid, "src-a", "Source A", 0)
    w.write(_tone(440.0))
    w.close()
    (sidecar,) = sorted((audio.root / sid).glob("*.json"))
    meta = json.loads(sidecar.read_text(encoding="utf-8"))

    sidecar.write_text(
        json.dumps(dict(meta, start_ms=1000, end_ms=500)), encoding="utf-8"
    )
    assert audio.span_pcm(sid, "src-a", 16000, 20000) is None

    sidecar.write_text(
        json.dumps(dict(meta, start_ms=True, end_ms=500)), encoding="utf-8"
    )
    assert audio.span_pcm(sid, "src-a", 16, 1600) is None

    sidecar.write_text(
        json.dumps(dict(meta, start_ms=0, end_ms=True)), encoding="utf-8"
    )
    assert audio.span_pcm(sid, "src-a", 0, 1600) is None

    # 48 kHz Opus file where requested slice falls at/past raw_frames (empty read).
    class _EmptyReadAudio(SessionAudio):
        def _read_frames(
            self,
            session: str,
            name: str,
            offset: int,
            frames: int,
            *,
            allow_pending_deletion: bool = False,
        ) -> np.ndarray:
            return np.zeros(0, dtype=np.float32)

    audio48 = _EmptyReadAudio(tmp_path / "session-recordings-48k")
    sid48 = "edge-48k"
    folder48 = audio48.root / sid48
    folder48.mkdir(parents=True)
    opus48 = folder48 / "000000000000-test.opus"
    json48 = folder48 / "000000000000-test.json"
    with sf.SoundFile(
        opus48, "w", samplerate=48000, channels=1, format="OGG", subtype="OPUS"
    ) as handle:
        handle.write(np.zeros(4800, dtype=np.float32))
    json48.write_text(
        json.dumps({"source": "src-a", "label": "A", "start_ms": 0, "end_ms": 100}),
        encoding="utf-8",
    )
    # Must not raise ValueError from np.interp on empty raw.
    pcm48 = audio48.span_pcm(sid48, "src-a", 0, 160)
    assert pcm48 is not None and len(pcm48) == 160


def test_playback_honors_in_memory_removed_and_deleted_guards(
    tmp_path: Path,
) -> None:
    """L3: ClipRecorder.playback() stays silent for removed/deleted sentences even if
    SQLite write fails."""

    class _FailingWriteStore(ClipStore):
        fail_mutations = False

        def mark_removed(self, key: str, *, at: float | None = None) -> None:
            if self.fail_mutations:
                raise sqlite3.OperationalError("locked")
            super().mark_removed(key, at=at)

        def delete(
            self, *, sentence: str | None = None, session: str | None = None
        ) -> None:
            if self.fail_mutations:
                raise sqlite3.OperationalError("locked")
            super().delete(sentence=sentence, session=session)

    store = _FailingWriteStore(tmp_path / "clips.sqlite")
    clips = ClipRecorder(store)
    clip_bytes = flac(np.rint(_tone(440.0) * 32768).astype(np.int16))
    try:
        store.append(
            Recording("sent-rem", "s1", 1.0, ClipMode.SENTENCE, "src", 0),
            [(0, clip_bytes)],
        )
        store.append(
            Recording("sent-del", "s1", 1.0, ClipMode.SENTENCE, "src", 0),
            [(0, clip_bytes)],
        )
        store.fail_mutations = True

        clips.mark_sentence_removed("sent-rem")
        assert list(clips.playback("sent-rem")) == []
        clips.delete_sentence("sent-del")
        assert list(clips.playback("sent-del")) == []
    finally:
        clips.close()


def test_owned_sentence_clips_resolves_unflushed_live_line(tmp_path: Path) -> None:
    """M2: live save before history.recorder flushes still gets fallback_span via
    CaptionArchiveSubscription.live_line_span when Clipping is OFF."""
    from types import SimpleNamespace

    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
    from polyglotic_desktop.core.history import KeepFor
    from polyglotic_desktop.core.learning.sentences import SentencePart
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.listening.captions import SpeechTimes
    from polyglotic_desktop.core.listening.clip_limits import MARGIN
    from polyglotic_desktop.main.sentence_audio import OwnedSentenceClips

    history_path = tmp_path / "history.sqlite"
    archive = SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER), now=NOW)
    store = ClipStore(tmp_path / "clips.sqlite")
    audio = SessionAudio(tmp_path / "session-recordings")
    clips = ClipRecorder(store, session_audio=audio, clock=lambda: 0.0)
    clips.set_clipping(False)
    # Slow/unflushed recorder: capture writes in a list without committing to archive.
    history = caption_archive(
        lambda: SqliteHistory(history_path, rules=Retention(KeepFor.FOREVER), now=NOW),
        rules=Retention(KeepFor.FOREVER),
        now=lambda: NOW,
        enabled=True,
        perf_clock=lambda: 0.0,
    )
    assert history is not None
    learn_store = SqliteLearningStore(tmp_path / "learning-en.sqlite")
    vocab = Vocabulary(learn_store, lambda _entry, _form: None, "ecdict")
    owned = OwnedSentenceClips(
        clips,
        lambda: archive,
        lambda: (SimpleNamespace(vocabulary=vocab),),
        live_span=history.live_line_span,
    )
    vocab.sentence_clips = owned
    try:
        history.begin_listening(0.0)
        sid = history.session_id_for("src-a")
        clips.start(
            "src-a", "Source A", ClipMode.SESSION, session_id=sid, session_origin=0.0
        )
        clips.frame("src-a", 0.0, _guarded_signal(440.0))
        clips.drain()

        # Hold live discard so captions stay buffered and uncommitted in SQLite.
        history.hold_live_discard("src-a")
        update = CaptionUpdate(
            CaptionId("cap-unflushed"),
            SourceId("src-a"),
            CaptionKind.FINISHED,
            (Clause("Unflushed live sentence."),),
            Language("en"),
            (Language("en"),),
            times=SpeechTimes(0.5, 1.0, 1.0, 1.0),
        )
        ref = history(update)
        assert ref is not None
        assert archive.get_session(ref.session_id) is None

        sent = vocab.save_sentence(
            (SentencePart("Unflushed live sentence.", ""),),
            "Unflushed live sentence.",
            "",
            session_id=ref.session_id,
            line_number=ref.line_number,
            spoken_language="en",
            captions=(("src-a", "cap-unflushed"),),
        )
        clips.stop("src-a")
        clips.stop_history_session(sid)
        clips.drain()
        assert store.has(sent.id)
        pcm = _pcm_from_clip(store, sent.id)
        margin_f = round(MARGIN.value * VAD_SAMPLE_RATE)
        assert len(pcm) == VAD_SAMPLE_RATE // 2 + 2 * margin_f
        assert _dominant_frequency(
            pcm[margin_f:-margin_f].astype(np.float32)
        ) == pytest.approx(440.0, abs=5)
    finally:
        clips.close()
        history.close()
        archive.close()
        learn_store.close()
