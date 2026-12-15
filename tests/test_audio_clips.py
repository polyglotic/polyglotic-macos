"""Public FLEURS speech through the local recorder, caption sender and speaker port."""

import io
import sqlite3
import threading
import time
import tracemalloc
from contextlib import closing
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from tests.learning.fakes import MemoryLearningStore
from tests.learning.test_sentences import PARTS, vocabulary
from tests.test_exchange import AT, Rig
from tests.test_speaking import HUIHUI, Output, Voices, speaker_with
from tests.test_speech_pipeline import APP, T0, FakeCapture, LoudnessDetector, drain
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.connection.listening import SESSION_ENDED, session_ended
from polyglotic_desktop.core.listening.clip_limits import MARGIN, STORE_MIB
from polyglotic_desktop.core.listening.summary import SessionSummary
from polyglotic_desktop.core.listening.timing import (
    CaptionId,
    CaptionTiming,
    Decision,
    TranscriptionRequest,
)
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.speaker import ClipSpeaker

PUBLIC = Path(__file__).parent / "audio/fleurs-en-10098964113747380446.flac"
RATE = 16000


def audio() -> np.ndarray:
    samples, rate = sf.read(PUBLIC, dtype="float32")
    assert rate == RATE
    return samples


def pcm(samples: np.ndarray) -> bytes:
    return np.rint(samples * 32768).astype("int16").tobytes()


def read(store: ClipStore, key: str) -> bytes:
    return b"".join(block for block, rate in store.playback(key) if rate == RATE)


def test_sentence_uses_both_margins_and_an_early_save_waits_off_thread(
    tmp_path: Path,
) -> None:
    samples = audio()
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0.25)
    recorder.start("app", "Public fixture", ClipMode.SENTENCE)
    try:
        recorder.frame("app", 0, samples[: 2 * RATE])
        recorder.mark("app", "c", 1, 2)
        recorder.save_sentence("s", [("app", "c")])
        recorder.drain()
        assert not store.path.exists()
        assert recorder.has("s")  # still being saved: Listen plays it first
        assert not recorder.has("never-saved")
        recorder.frame("app", 2, samples[2 * RATE :])
        recorder.drain()
        margin = round(MARGIN.value * RATE)
        assert read(store, "s") == pcm(samples[RATE - margin : 2 * RATE + margin])
        assert recorder.has("s") and store.has("s")
        recorder.delete_sentence("s")
        recorder.drain()
        assert not store.recordings()
        assert not recorder.has("s")  # gone: Listen uses the PC's voice
        recorder.stop("app")
        recorder.save_sentence("off", [("app", "c")])
        recorder.drain()
        assert not store.recordings()
    finally:
        recorder.close()


def legacy_store(path: Path) -> None:
    """A 0.1.14 store (no `removed_at`) holding one public recording, 'keep'."""
    with closing(sqlite3.connect(path)) as legacy, legacy:
        legacy.execute("""CREATE TABLE recordings (
            id TEXT PRIMARY KEY, session TEXT NOT NULL, created REAL NOT NULL,
            mode TEXT NOT NULL, source TEXT NOT NULL)""")
        legacy.execute("""CREATE TABLE blocks (
            recording TEXT REFERENCES recordings(id) ON DELETE CASCADE,
            position INTEGER, audio BLOB NOT NULL, PRIMARY KEY(recording, position))""")
        legacy.execute(
            "INSERT INTO recordings VALUES ('keep','sess',1.0,'sentence','Public')"
        )
        legacy.execute("INSERT INTO blocks VALUES ('keep',0,?)", (PUBLIC.read_bytes(),))


def test_reopened_session_uses_history_time_after_a_late_recording_start(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio-clips.sqlite"
    now = 102.0
    recorder = ClipRecorder(ClipStore(path), clock=lambda: now)
    first = np.full(RATE, 0.25, dtype=np.float32)
    second = np.full(RATE, -0.25, dtype=np.float32)
    try:
        recorder.start(
            "app",
            "Public",
            ClipMode.SESSION,
            session_id="history",
            session_origin=100.0,
        )
        recorder.frame("app", now + 0.25, first)
        recorder.stop("app")
        now = 112.0
        recorder.start(
            "app",
            "Public",
            ClipMode.SESSION,
            session_id="history",
            session_origin=100.0,
        )
        recorder.frame("app", now + 0.25, second)
    finally:
        recorder.close()

    reopened = ClipStore(path).session_audio("history")
    assert reopened is not None
    assert list(reopened.recorded_ranges()) == [(2250, 3250), (12250, 13250)]
    assert reopened.has_history_timing
    assert reopened.duration_ms == 13250

    positions: list[int] = []
    playing = reopened.playback(0, threading.Event(), positions.append)
    frames, rate = next(playing)
    assert positions == [2250]
    assert frames == pcm(first[: len(frames) // 2]) and rate == RATE
    playing.close()

    positions.clear()
    playing = reopened.playback(7000, threading.Event(), positions.append)
    frames, rate = next(playing)
    assert positions == [12250]
    assert frames == pcm(second[: len(frames) // 2]) and rate == RATE
    playing.close()


def test_legacy_session_and_older_writer_stay_playable_after_clock_upgrade(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio-clips.sqlite"
    legacy_store(path)
    samples = np.full(RATE, 0.25, dtype=np.float32)
    encoded = flac(np.frombuffer(pcm(samples), dtype="<i2"))
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "INSERT INTO recordings VALUES ('old','history',1.0,'session','Public')"
        )
        db.execute("INSERT INTO blocks VALUES ('old',?,?)", (90 * RATE, encoded))

    upgraded = ClipStore(path)
    with closing(sqlite3.connect(path)) as db, db:
        # An earlier writer still supplies only its existing columns.
        db.execute(
            "INSERT INTO recordings (id,session,created,mode,source)"
            " VALUES ('resumed','history',2.0,'session','Public')"
        )
        db.execute("INSERT INTO blocks VALUES ('resumed',?,?)", (95 * RATE, encoded))

    session = upgraded.session_audio("history")
    assert session is not None
    assert list(session.recorded_ranges()) == [(0, 1000), (5000, 6000)]
    assert not session.has_history_timing
    assert session.encoded_bytes == 2 * len(encoded)
    assert read(upgraded, "old") == read(upgraded, "resumed") == pcm(samples)


def test_marked_clip_is_hidden_unmarked_on_undo_and_purged_on_reopen(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio-clips.sqlite"
    # Legacy schema without removed_at upgrades cleanly on open (add-only step).
    legacy_store(path)

    store = ClipStore(path)
    with sqlite3.connect(path) as db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(recordings)")}
    assert "removed_at" in cols

    gone_rec = Recording("gone", "sess", 2.0, ClipMode.SENTENCE, "Public", 0)
    store.append(gone_rec, [(0, PUBLIC.read_bytes())])
    assert [r.key for r in store.recordings()] == ["gone", "keep"]
    assert store.has("gone") and read(store, "gone")

    # Marking hides from Settings list, has() and playback, while Undo unmarks it.
    store.mark_removed("gone")
    assert [r.key for r in store.recordings()] == ["keep"]
    assert not store.has("gone") and store.has("keep")
    assert read(store, "gone") == b"" and read(store, "keep")

    store.unmark_removed("gone")
    assert [r.key for r in store.recordings()] == ["gone", "keep"]
    assert store.has("gone") and read(store, "gone")

    # A marked clip still present after a crash/kill is purged on next open (start).
    store.mark_removed("gone")
    reopened = ClipStore(path)
    assert [r.key for r in reopened.recordings()] == ["keep"]
    assert not reopened.has("gone")
    with sqlite3.connect(path) as db:
        assert (
            db.execute("SELECT count(*) FROM recordings WHERE id='gone'").fetchone()[0]
            == 0
        )
        assert (
            db.execute("SELECT count(*) FROM blocks WHERE recording='gone'").fetchone()[
                0
            ]
            == 0
        )
        assert (
            db.execute("SELECT count(*) FROM recordings WHERE id='keep'").fetchone()[0]
            == 1
        )


def test_a_failed_start_schema_step_is_retried_by_the_first_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1424 REWORK 2: a 0.1.14 store locked at the start keeps its clips
    playable, and a later mark still hides one."""
    path = tmp_path / "audio-clips.sqlite"
    legacy_store(path)

    def locked(self: ClipStore) -> int:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(ClipStore, "purge_removed", locked)
        store = ClipStore(path)
    with closing(sqlite3.connect(path)) as db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(recordings)")}
    assert "removed_at" not in cols  # the start's step didn't run

    assert store.has("keep")
    assert read(store, "keep")
    store.mark_removed("keep")
    assert not store.has("keep") and read(store, "keep") == b""

    # A second open locked at start still hides an already-marked row on reads,
    # and the next clean open purges it.
    with monkeypatch.context() as patch:
        patch.setattr(ClipStore, "purge_removed", locked)
        locked_store = ClipStore(path)
    assert not locked_store.has("keep") and read(locked_store, "keep") == b""
    assert ClipStore(path).recordings() == []


def test_clip_recorder_marks_restores_and_purges_removed_sentence_clip(
    tmp_path: Path,
) -> None:
    path = tmp_path / "audio-clips.sqlite"
    store = ClipStore(path)
    recorder = ClipRecorder(store, clock=lambda: 0)
    try:
        recorder.start("app", "Public fixture", ClipMode.SENTENCE)
        recorder.frame("app", 0, audio())
        recorder.mark("app", "c", 1, 2)
        recorder.save_sentence("s", [("app", "c")])
        recorder.drain()
        assert recorder.has("s") and store.has("s")

        recorder.mark_sentence_removed("s")
        recorder.drain()
        assert not recorder.has("s")
        assert not store.recordings()
        assert list(recorder.playback("s")) == []

        recorder.restore_sentence_clip("s")
        recorder.drain()
        assert recorder.has("s") and store.has("s")
        assert read(store, "s")

        recorder.mark_sentence_removed("s")
        recorder.drain()
    finally:
        recorder.close()

    reopened = ClipStore(path)
    assert reopened.recordings() == []
    assert not reopened.has("s")


def test_sentence_history_evicts_oldest_and_keeps_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import polyglotic_desktop.platform.clip_recorder as recording

    samples = audio()
    margin = round(MARGIN.value * RATE)
    one_caption = recording.flac(
        np.rint(samples[RATE - margin : 2 * RATE + margin] * 32768).astype("int16")
    )
    limit = len(one_caption) * 2 + 1
    monkeypatch.setattr(
        recording, "HISTORY_MIB", SimpleNamespace(value=limit / 1024**2)
    )
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0)
    try:
        recorder.start("app", "Public fixture", ClipMode.SENTENCE)
        recorder.frame("app", 0, samples)
        for key in ("oldest", "middle", "newest"):
            recorder.mark("app", key, 1, 2)
            recorder.drain()

        held = recorder._active["app"]
        assert recorder.mode("app") == ClipMode.SENTENCE
        assert held.history_bytes <= limit
        assert len(held.captions) == 2

        recorder.save_sentence("evicted", [("app", "oldest")])
        recorder.save_sentence("saved", [("app", "newest")])
        recorder.drain()
        assert read(store, "evicted") == b""
        assert read(store, "saved") == pcm(samples[RATE - margin : 2 * RATE + margin])
    finally:
        recorder.close()


def test_whole_session_and_last_two_minutes_keep_exact_samples_and_delete(
    tmp_path: Path,
) -> None:
    samples = audio()
    step = len(samples)
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0.125)
    try:
        recorder.start("app", "Public fixture", ClipMode.SESSION)
        recorder.frame("app", 0, samples)
        recorder.frame("other", 0, samples)
        recorder.end_session()
        recorder.drain()
        [whole] = store.recordings()
        assert read(store, whole.key) == pcm(samples[RATE // 8 :])
        assert whole.size < len(pcm(samples))
        recorder.start("app", "Public fixture", ClipMode.RECENT)
        for index in range(32):
            recorder.frame("app", index * step / RATE, samples)
            recorder.drain()
        assert store.recordings() == [whole]
        recorder.clip_recent("app")
        recorder.drain()
        recent, _ = store.recordings()
        assert read(store, recent.key) == pcm(np.tile(samples, 32)[-120 * RATE :])
        assert whole.session != recent.session
        recorder.delete(whole.session)
        recorder.drain()
        assert store.recordings() == [recent]
        recorder.delete()
        recorder.drain()
        assert store.recordings() == []
        assert recorder.mode("app") is None
    finally:
        recorder.close()


def test_recent_action_ages_out_speech_during_a_quiet_gap(tmp_path: Path) -> None:
    store = ClipStore(tmp_path / "clips.sqlite")
    now = 0.0
    recorder = ClipRecorder(store, clock=lambda: now)
    try:
        recorder.start("app", "Public fixture", ClipMode.RECENT)
        recorder.frame("app", 0, audio()[:RATE])
        now = 125.0
        recorder.clip_recent("app")
        recorder.drain()
        [snapshot] = store.recordings()
        assert read(store, snapshot.key) == bytes(120 * RATE * 2)
    finally:
        recorder.close()


def test_session_deletion_also_removes_attached_sentences(tmp_path: Path) -> None:
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0)
    try:
        recorder.start("app", "Public fixture", ClipMode.SENTENCE)
        recorder.frame("app", 0, audio())
        recorder.mark("app", "a", 1, 2)
        recorder.mark("app", "b", 2, 3)
        recorder.save_sentence("combined", [("app", "a"), ("app", "b")])
        recorder.drain()
        margin = round(MARGIN.value * RATE)
        assert read(store, "combined") == pcm(
            audio()[RATE - margin : 3 * RATE + margin]
        )
        [saved] = store.recordings()
        recorder.delete(saved.session)
        recorder.drain()
        assert read(store, saved.key) == b""
    finally:
        recorder.close()


def test_removing_a_category_after_restart_deletes_its_sentence_audio(
    tmp_path: Path,
) -> None:
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0)
    learning = MemoryLearningStore()
    vocab = vocabulary(learning)
    vocab.sentence_clips = recorder
    try:
        recorder.start("app", "Public fixture", ClipMode.SENTENCE)
        recorder.frame("app", 0, audio())
        recorder.mark("app", "c", 1, 2)
        kept = vocab.save_sentence(PARTS, "Public sample", "", captions=[("app", "c")])
        recorder.drain()
        assert read(store, kept.id)
        reopened = vocabulary(learning)
        reopened.sentence_clips = recorder
        reopened.unsave_sentence(kept.id)
        recorder.drain()
        assert store.recordings() == []
    finally:
        recorder.close()


def test_cap_keeps_existing_clips_when_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import polyglotic_desktop.platform.clip_store as storage

    monkeypatch.setattr(storage, "STORE_MIB", SimpleNamespace(value=1))
    store = ClipStore(tmp_path / "clips.sqlite")
    rec = Recording("one", "session", 1, ClipMode.SESSION, "public", 0)
    first = PUBLIC.read_bytes()
    store.append(rec, [(0, first)])
    with pytest.raises(sqlite3.OperationalError, match="full"):
        store.append(rec, [(RATE, first * 128)])
    assert store.path.stat().st_size <= 1024**2
    assert store.recordings()[0].size == len(first)
    assert STORE_MIB.default == 256


def test_speaker_prefers_saved_clip_and_uses_voice_after_deletion(
    tmp_path: Path,
) -> None:
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0)
    voices = Voices(length=0.05)
    outputs: list[Output] = []
    device = speaker_with(voices, outputs)
    player: ClipSpeaker = device
    try:
        recorder.start("app", "Public fixture", ClipMode.SENTENCE)
        recorder.frame("app", 0, audio())
        recorder.mark("app", "c", 1, 1.1)
        recorder.save_sentence("s", [("app", "c")])
        for recorded in (True, False):
            if not recorded:
                recorder.delete_sentence("s")
            done = threading.Event()
            heard: list[bool] = []

            def ended(ok: bool, results=heard, signal=done) -> None:
                results.append(ok)
                signal.set()

            player.play_clip(
                lambda: recorder.playback("s"),
                lambda *_: None,
                ended,
                ("public", HUIHUI),
            )
            assert done.wait(3) and heard == [True]
            assert bool(voices.made) != recorded
            if recorded:
                assert outputs[0].clip is not None
                assert outputs[0].clip.pcm == read(store, "s")
    finally:
        device.close()
        recorder.close()


def test_stopping_a_long_recording_releases_caption_capture_promptly() -> None:
    from polyglotic_desktop.platform.speaking import HUSH_AHEAD_SEC

    outputs: list[Output] = []
    player = speaker_with(Voices(), outputs)
    sounding = threading.Event()
    done = threading.Event()
    durations: list[float] = []

    def hush(at: float, seconds: float) -> None:
        durations.append(seconds)
        # Capture is already hushed when the output receives its first sample.
        if outputs[0].clip is None:
            sounding.set()

    try:
        player.play_clip(
            lambda: iter([(bytes(120 * RATE * 2), RATE)]), hush, lambda _: done.set()
        )
        assert sounding.wait(3)
        player.stop()
        assert done.wait(3)
        assert durations == [HUSH_AHEAD_SEC]
    finally:
        player.close()


def test_public_caption_sender_and_usage_match_with_recording_on_and_off(
    tmp_path: Path,
) -> None:
    samples = np.concatenate([audio(), np.zeros(RATE, dtype="float32")])
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: T0)

    def run(on: bool) -> tuple:
        ids = iter(map(str, range(100)))
        timing = CaptionTiming(None, lambda: CaptionId(next(ids)))
        sent: list[tuple[Decision, bytes | None]] = []
        dispatch: list[int] = []
        client = Rig()
        client.exchange.choose_consent(usage=True, crashes=False, exposures=False)
        summary = SessionSummary(None, started=T0)

        class Capture(FakeCapture):
            def start(self, callback):
                for i in range(0, len(samples), 160):
                    self.index = i
                    callback(T0 + i / RATE, samples[i : i + 160].tobytes())

        capture = Capture(samples)

        def send() -> None:
            for decision, wire in drain(pipe):
                dispatch.append(capture.index)
                if isinstance(decision, TranscriptionRequest):
                    summary.speech_sent(decision, T0 + capture.index / RATE)
                if wire:
                    assert wire.startswith(b"OggS") and b"fLaC" not in wire
                    wire = sf.read(io.BytesIO(wire), dtype="int16")[0].tobytes()
                sent.append((decision, wire))

        pipe = SpeechPipeline(LoudnessDetector, timing, on_ready=send, clips=recorder)
        if on:
            recorder.start(APP.id, "local-only source label", ClipMode.SESSION)
        try:
            pipe.add_source(APP, capture)
            client.exchange.usage(
                SESSION_ENDED,
                session_ended(summary.ended(T0 + len(samples) / RATE)),
                AT,
            )
            messages = client.open()
            assert [
                e["name"] for m in messages if m["type"] == "usage" for e in m["events"]
            ] == [SESSION_ENDED]
        finally:
            pipe.stop()
        return sent, dispatch, messages

    try:
        off, on = run(False), run(True)
        assert off[0] and any(wire for _, wire in off[0])
        assert on == off
        recorder.drain()
        assert store.recordings()
        print(
            f"Caption dispatch shift: {max(abs(a - b) for a, b in zip(off[1], on[1], strict=True))} samples"
        )
    finally:
        recorder.close()


@pytest.mark.timing
@pytest.mark.parametrize("mode", list(ClipMode))
def test_public_audio_holding_budgets(tmp_path: Path, mode: ClipMode) -> None:
    samples = audio()
    chunks = [samples[i : i + 160] for i in range(0, len(samples), 160)]
    duration = 16 * len(samples) / RATE
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0)

    def play() -> float:
        start = time.process_time()
        for n in range(16):
            for i, chunk in enumerate(chunks):
                recorder.frame("app", (n * len(samples) + i * 160) / RATE, chunk)
            # Accelerated file replay: give the worker a barrier each 4 s of audio.
            recorder.mark(
                "app", str(n), n * len(samples) / RATE + 1, n * len(samples) / RATE + 2
            )
            recorder.drain()
        return time.process_time() - start

    try:
        off = play()
        recorder.start("app", "public", mode)
        on = play()
        assert recorder.mode("app") == mode
        added = 100 * (on - off) / duration
        vocab = vocabulary(MemoryLearningStore())
        vocab.sentence_clips = recorder
        before = time.perf_counter()
        vocab.save_sentence(PARTS, "Public sample", "", captions=[("app", "15")])
        save_ms = (time.perf_counter() - before) * 1000
        recorder.drain()
        size = sum(clip.size for clip in store.recordings())
        print(
            f"Public audio {mode}: added CPU {added:.3f}% of one core, sentence save {save_ms:.3f} ms, FLAC {size} bytes"
        )
        if not budgets_not_judged():
            assert added < 1
            assert save_ms < 50
    finally:
        recorder.close()


def test_recent_audio_holding_peak_includes_the_ring(tmp_path: Path) -> None:
    samples = audio()
    recorder = ClipRecorder(ClipStore(tmp_path / "clips.sqlite"), clock=lambda: 0)
    tracemalloc.start()
    try:
        before_bytes = tracemalloc.get_traced_memory()[0]
        recorder.start("app", "public", ClipMode.RECENT)
        recorder.frame("app", 0, samples)
        recorder.drain()
        peak = tracemalloc.get_traced_memory()[1] - before_bytes
        assert 120 * RATE * 2 <= peak < 10_000_000
    finally:
        tracemalloc.stop()
        recorder.close()


def test_clipping_keeps_a_saved_sentence_with_or_without_record(
    tmp_path: Path,
) -> None:
    """Clipping on (#350): a live Save keeps that sentence's clip with no
    Record running, and still does while Record keeps the session (2875)."""
    samples = audio()
    margin = round(MARGIN.value * RATE)
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0.0, label_of=lambda _: "Fixture")
    recorder.set_clipping(True)
    try:
        recorder.frame("app", 0, samples)
        recorder.mark("app", "c", 1, 2)
        recorder.drain()
        assert store.recordings() == []  # Clipping stays in memory until Save.
        recorder.save_sentence("alone", [("app", "c")])
        recorder.drain()
        assert recorder.mode("app") is None  # Clipping is not Record
        assert read(store, "alone") == pcm(samples[RATE - margin : 2 * RATE + margin])
        [kept] = store.recordings()
        assert (kept.mode, kept.source) == (ClipMode.SENTENCE, "Fixture")

        later = len(samples) // RATE + 1  # whole seconds after the first take
        recorder.start("app", "Fixture", ClipMode.SESSION)
        recorder.frame("app", later, samples)
        recorder.mark("app", "d", later + 1, later + 2)
        recorder.save_sentence("recording", [("app", "d")])
        recorder.drain()
        assert recorder.mode("app") == ClipMode.SESSION
        assert read(store, "recording") == pcm(
            samples[RATE - margin : 2 * RATE + margin]
        )
    finally:
        recorder.close()


def test_clipping_off_keeps_no_clip_and_drops_what_it_held(tmp_path: Path) -> None:
    """Clipping off: no Save keeps audio, and turning it off forgets the
    speech held so far (2875)."""
    samples = audio()
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0.0)
    try:
        recorder.set_clipping(True)
        recorder.frame("app", 0, samples)
        recorder.mark("app", "c", 1, 2)
        recorder.drain()
        recorder.set_clipping(False)
        recorder.save_sentence("held", [("app", "c")])
        recorder.frame("app", 4, samples)
        recorder.mark("app", "d", 5, 6)
        recorder.save_sentence("off", [("app", "d")])
        recorder.drain()
        assert store.recordings() == []
        assert not recorder.has("held") and not recorder.has("off")
    finally:
        recorder.close()


@pytest.mark.timing
def test_clipping_holding_stays_bounded_and_within_budget(tmp_path: Path) -> None:
    """Clipping holds audio only in memory (bounded ring + history cap), stays
    under 1% CPU and 50 ms Save, and writes nothing to disk until Save (2875)."""
    samples = audio()
    chunks = [samples[i : i + 160] for i in range(0, len(samples), 160)]
    duration = 16 * len(samples) / RATE
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store, clock=lambda: 0.0, label_of=lambda _: "Fixture")

    def play() -> float:
        start = time.process_time()
        for n in range(16):
            for i, chunk in enumerate(chunks):
                recorder.frame("app", (n * len(samples) + i * 160) / RATE, chunk)
            recorder.mark(
                "app", str(n), n * len(samples) / RATE + 1, n * len(samples) / RATE + 2
            )
            recorder.drain()
        return time.process_time() - start

    try:
        off = play()
        recorder.set_clipping(True)
        on = play()
        assert recorder.mode("app") is None
        assert store.recordings() == []  # bounded in-memory capture only
        added = 100 * (on - off) / duration
        vocab = vocabulary(MemoryLearningStore())
        vocab.sentence_clips = recorder
        before = time.perf_counter()
        vocab.save_sentence(
            PARTS, "Public sample", "", "saved", captions=[("app", "15")]
        )
        save_ms = (time.perf_counter() - before) * 1000
        recorder.drain()
        size = sum(clip.size for clip in store.recordings())
        print(
            f"Clipping holding: added CPU {added:.3f}% of one core, sentence save {save_ms:.3f} ms, FLAC {size} bytes"
        )
        if not budgets_not_judged():
            assert added < 1
            assert save_ms < 50
        assert size > 0
    finally:
        recorder.close()


def test_clipping_holding_peak_includes_the_ring(tmp_path: Path) -> None:
    samples = audio()
    recorder = ClipRecorder(ClipStore(tmp_path / "clips.sqlite"), clock=lambda: 0)
    try:
        recorder.set_clipping(True)
        recorder.frame("app", 0, samples)
        recorder.drain()
        recorder.set_clipping(False)
        recorder.drain()
        tracemalloc.start()
        try:
            before_bytes = tracemalloc.get_traced_memory()[0]
            recorder.set_clipping(True)
            recorder.frame("app", 0, samples)
            recorder.drain()
            peak = tracemalloc.get_traced_memory()[1] - before_bytes
            print(f"Clipping peak including ring {peak} bytes")
            assert 120 * RATE * 2 <= peak < 10_000_000
        finally:
            tracemalloc.stop()
    finally:
        recorder.close()
