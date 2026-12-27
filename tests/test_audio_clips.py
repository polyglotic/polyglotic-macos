"""Public FLEURS speech through the local recorder, caption sender and speaker port."""

import io
import sqlite3
import threading
import time
import tracemalloc
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from functools import cache
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pytest
import soundfile as sf
from tests import legacy_clips
from tests.learning.fakes import MemoryLearningStore
from tests.learning.test_sentences import PARTS, vocabulary
from tests.sqlite_files import MemoryDatabase
from tests.test_exchange import AT, Rig
from tests.test_speaking import HUIHUI, Output, Voices, speaker_with
from tests.test_speech_pipeline import APP, T0, FakeCapture, LoudnessDetector, drain
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.connection.listening import SESSION_ENDED, session_ended
from polyglotic_desktop.core.listening.clip_limits import (
    MARGIN,
    OPUS_BITRATE_KBPS,
    STORE_MIB,
)
from polyglotic_desktop.core.listening.summary import SessionSummary
from polyglotic_desktop.core.listening.timing import (
    CaptionId,
    CaptionTiming,
    Decision,
    TranscriptionRequest,
)
from polyglotic_desktop.platform import clip_store
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.opus import opus_compression_level
from polyglotic_desktop.platform.session_audio import SessionAudio, SessionAudioWriter
from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.speaker import ClipSpeaker

PUBLIC = Path(__file__).parent / "audio/fleurs-en-10098964113747380446.flac"
RATE = 16000
# Standalone Opus session recording CPU regression budget (% of one core).
# Measured baselines: ~0.73%–0.76% on an idle Windows Ryzen 5 5600X timing
# worker and 1.502%–2.218% on a shared Linux runner. 4.0% leaves headroom
# above noisy Linux readings while catching encoder or writer regressions
# cleanly, separate from the < 1% incremental Clipping budget.
OPUS_ALONE_CPU_PERCENT_BUDGET = 4.0


@cache
def public_flac() -> bytes:
    return PUBLIC.read_bytes()


@cache
def audio() -> np.ndarray:
    samples, rate = sf.read(io.BytesIO(public_flac()), dtype="float32")
    assert rate == RATE
    samples.flags.writeable = False
    return samples


def pcm(samples: np.ndarray) -> bytes:
    return np.rint(samples * 32768).astype("int16").tobytes()


def read(store: ClipStore, key: str) -> bytes:
    return b"".join(block for block, rate in store.playback(key) if rate == RATE)


@contextmanager
def memory_clip_store(database: MemoryDatabase) -> Iterator[ClipStore]:
    """Route both ClipStore and the legacy clock writer to the same SQLite database."""
    path = Mock(spec_set=["exists"])
    path.exists.return_value = True
    sqlite = database.sqlite_for(path)
    with (
        patch.object(clip_store, "sqlite3", sqlite),
        patch.object(legacy_clips, "sqlite3", sqlite),
    ):
        yield ClipStore(path)


@contextmanager
def seed_clip_file(path: Path) -> Iterator[ClipStore]:
    """Prepare existing clips in memory before a real reopen, deletion or recovery."""
    assert not path.exists()
    database = MemoryDatabase()
    with closing(database.connect()) as db, memory_clip_store(database) as seed:
        yield seed
        path.write_bytes(db.serialize())


@cache
def _clip_schema() -> bytes:
    with closing(ClipStore(Path(":memory:"))._open()) as db:
        return db.serialize()


class MemoryClips(ClipStore):
    """Keep single-caption FLAC in memory. Multi-block playback uses SQLite."""

    def __init__(self) -> None:
        self.blocks: dict[Recording, bytes] = {}

    def append(self, recording: Recording, blocks: Sequence[tuple[int, bytes]]) -> None:
        [(_, encoded)] = blocks
        self.blocks[recording] = encoded

    def recordings(self) -> list[Recording]:
        return list(self.blocks)

    def has(self, key: str) -> bool:
        return any(clip.key == key for clip in self.blocks)

    def playback(self, key: str) -> Iterator[tuple[bytes, int]]:
        for clip, encoded in self.blocks.items():
            if clip.key == key:
                samples, rate = sf.read(io.BytesIO(encoded), dtype="int16")
                yield samples.tobytes(), rate

    def delete(
        self, *, sentence: str | None = None, session: str | None = None
    ) -> None:
        for clip in self.recordings():
            matches = (
                clip.key == sentence
                if sentence is not None
                else session in (None, clip.session)
            )
            if matches:
                del self.blocks[clip]


@pytest.mark.real_fs(
    reason="verifies SQLite clips file stays absent until the trailing margin arrives"
)
def test_sentence_uses_both_margins_and_an_early_save_waits_off_thread(
    tmp_path: Path,
) -> None:
    samples = audio()
    # An early save must leave the file absent until the trailing margin arrives.
    store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(store)
    recorder.set_clipping(True)
    assert isinstance(store.path, Path)
    try:
        recorder.frame("app", 0, samples[: 2 * RATE])
        recorder.mark("app", "c", 1, 2)
        assert not store.path.exists()
        recorder.save_sentence("s", [("app", "c")])
        recorder.drain()
        assert not store.path.exists()
        assert recorder.has("s")  # still being saved: Listen plays it first
        assert not recorder.has("never-saved")
        recorder.frame("app", 2, samples[2 * RATE :])
        recorder.drain()
        assert store.path.is_file()
        margin = round(MARGIN.value * RATE)
        assert read(store, "s") == pcm(samples[RATE - margin : 2 * RATE + margin])
        assert recorder.has("s") and store.has("s")
        recorder.delete_sentence("s")
        recorder.drain()
        assert not store.recordings()
        assert not recorder.has("s")  # gone: Listen uses the PC's voice
        recorder.set_clipping(False)
        recorder.save_sentence("off", [("app", "c")])
        recorder.drain()
        assert not store.recordings()
    finally:
        recorder.close()


@pytest.fixture(scope="module")
def legacy_store_bytes() -> bytes:
    """A 0.1.14 store (no `removed_at`) holding one public recording, 'keep'."""
    with closing(sqlite3.connect(":memory:")) as legacy:
        legacy.execute("""CREATE TABLE recordings (
            id TEXT PRIMARY KEY, session TEXT NOT NULL, created REAL NOT NULL,
            mode TEXT NOT NULL, source TEXT NOT NULL)""")
        legacy.execute("""CREATE TABLE blocks (
            recording TEXT REFERENCES recordings(id) ON DELETE CASCADE,
            position INTEGER, audio BLOB NOT NULL, PRIMARY KEY(recording, position))""")
        legacy.execute(
            "INSERT INTO recordings VALUES ('keep','sess',1.0,'sentence','Public')"
        )
        samples = np.frombuffer(pcm(audio()[: RATE // 4]), dtype="<i2")
        legacy.execute("INSERT INTO blocks VALUES ('keep',0,?)", (flac(samples),))
        legacy.commit()
        return legacy.serialize()


@pytest.fixture
def legacy_db(
    memory_database: MemoryDatabase, legacy_store_bytes: bytes
) -> MemoryDatabase:
    # Each upgrade, retry and purge runs against its own pre-migration memdb.
    memory_database.seed(legacy_store_bytes)
    return memory_database


@pytest.mark.real_fs(
    reason="verifies on-disk clip store bytes do not change on no-op reopen/discard"
)
def test_clip_store_enables_full_auto_vacuum_without_rewriting_it(
    tmp_path: Path,
) -> None:
    path = tmp_path / "clips.sqlite"
    ClipStore(path).append(
        Recording("clip", "history", 1.0, ClipMode.SESSION, "Public", 0),
        [(0, flac(np.ones(160, dtype=np.int16)))],
    )
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA auto_vacuum").fetchone() == (1,)

    # A redundant header write changes the file even when no rows match.
    before = path.read_bytes()
    reopened = ClipStore(path)
    assert path.read_bytes() == before
    reopened.discard_session("missing")
    assert path.read_bytes() == before

    # The mode belongs to the file and can change between connections.
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        assert db.execute("PRAGMA auto_vacuum").fetchone() == (2,)
    reopened.discard_session("history")
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA auto_vacuum").fetchone() == (1,)
        assert db.execute("SELECT 1 FROM recordings").fetchone() is None
        assert db.execute("SELECT 1 FROM blocks").fetchone() is None


def test_reopened_session_uses_history_time_after_a_late_recording_start(
    memory_database: MemoryDatabase,
) -> None:
    first = np.full(RATE, 8192, dtype=np.int16)
    second = -first
    store = ClipStore(memory_database.uri)
    for key, offset, samples in (
        ("first", 102.25, first),
        ("second", 112.25, second),
    ):
        legacy_clips.seed_legacy_session(
            store,
            Recording(key, "history", offset, ClipMode.SESSION, "Public", 0),
            [(round(offset * RATE), flac(samples))],
            origin=100 * RATE,
        )

    reopened = ClipStore(memory_database.uri).session_audio("history")
    assert reopened is not None
    assert list(reopened.recorded_ranges()) == [(2250, 3250), (12250, 13250)]
    assert reopened.has_history_timing
    assert reopened.duration_ms == 13250

    positions: list[int] = []
    playing = reopened.playback(0, threading.Event(), positions.append)
    frames, rate = next(playing)
    assert positions == [2250]
    assert frames == first.tobytes()[: len(frames)] and rate == RATE
    playing.close()

    positions.clear()
    playing = reopened.playback(7000, threading.Event(), positions.append)
    frames, rate = next(playing)
    assert positions == [12250]
    assert frames == second.tobytes()[: len(frames)] and rate == RATE
    playing.close()


def test_sentence_writes_leave_no_legacy_clock(memory_database: MemoryDatabase) -> None:
    with memory_clip_store(memory_database) as store:
        samples = np.ones(RATE, dtype=np.int16)
        legacy_clips.seed_legacy_session(
            store,
            Recording("old", "history", 1, ClipMode.SESSION, "Public", 0),
            [(RATE, flac(-samples))],
            origin=RATE,
        )
        store.mark_removed("old")
        for key, write in (("new", store.append), ("old", store.replace_recording)):
            clip = Recording(key, "saved", 2, ClipMode.SENTENCE, "Public", 0)
            write(clip, [(0, flac(samples))])
            assert read(store, key) == samples.tobytes()
    with closing(memory_database.connect()) as db:
        clocks = dict(db.execute("SELECT id, history_origin_frame FROM recordings"))
        assert clocks == {"new": None, "old": None}


def test_legacy_session_and_older_writer_stay_playable_after_clock_upgrade(
    memory_database: MemoryDatabase,
    legacy_store_bytes: bytes,
) -> None:
    samples = np.full(RATE, 0.25, dtype=np.float32)
    encoded = flac(np.frombuffer(pcm(samples), dtype="<i2"))
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(legacy_store_bytes)
        db.execute(
            "INSERT INTO recordings VALUES ('old','history',1.0,'session','Public')"
        )
        db.execute("INSERT INTO blocks VALUES ('old',?,?)", (90 * RATE, encoded))
        db.commit()
        memory_database.seed(db.serialize())

    upgraded = ClipStore(memory_database.uri)
    with closing(memory_database.connect()) as db, db:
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
    legacy_db: MemoryDatabase,
) -> None:
    # Legacy schema without removed_at upgrades cleanly on open (add-only step).
    store = ClipStore(legacy_db.uri)
    with closing(legacy_db.connect()) as db:
        cols = {row[1] for row in db.execute("PRAGMA table_info(recordings)")}
    assert "removed_at" in cols

    gone_rec = Recording("gone", "sess", 2.0, ClipMode.SENTENCE, "Public", 0)
    gone = np.full(RATE, 8192, dtype=np.int16)
    store.append(gone_rec, [(0, flac(gone))])
    assert [r.key for r in store.recordings()] == ["gone", "keep"]
    assert store.has("gone") and read(store, "gone") == gone.tobytes()

    # Marking hides from Settings list, has() and playback, while Undo unmarks it.
    store.mark_removed("gone")
    assert [r.key for r in store.recordings()] == ["keep"]
    assert not store.has("gone") and store.has("keep")
    assert read(store, "gone") == b"" and read(store, "keep")

    store.unmark_removed("gone")
    assert [r.key for r in store.recordings()] == ["gone", "keep"]
    assert store.has("gone") and read(store, "gone") == gone.tobytes()

    # A marked clip still present after a crash/kill is purged on next open (start).
    store.mark_removed("gone")
    reopened = ClipStore(legacy_db.uri)
    assert [r.key for r in reopened.recordings()] == ["keep"]
    assert not reopened.has("gone")
    with closing(legacy_db.connect()) as db:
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
    legacy_db: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(self: ClipStore) -> int:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(ClipStore, "purge_removed", locked)
        store = ClipStore(legacy_db.uri)
    with closing(legacy_db.connect()) as db:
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
        locked_store = ClipStore(legacy_db.uri)
    assert not locked_store.has("keep") and read(locked_store, "keep") == b""
    assert ClipStore(legacy_db.uri).recordings() == []


def test_clip_recorder_marks_restores_and_purges_removed_sentence_clip(
    memory_database: MemoryDatabase,
) -> None:
    store = ClipStore(memory_database.uri)
    recorder = ClipRecorder(store)
    try:
        recorder.set_clipping(True)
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

    reopened = ClipStore(memory_database.uri)
    assert reopened.recordings() == []
    assert not reopened.has("s")


def test_sentence_history_evicts_oldest_and_keeps_recording(
    monkeypatch: pytest.MonkeyPatch,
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
    store = MemoryClips()
    recorder = ClipRecorder(store)
    try:
        recorder.set_clipping(True)
        recorder.frame("app", 0, samples)
        for key in ("oldest", "middle", "newest"):
            recorder.mark("app", key, 1, 2)
            recorder.drain()

        held = recorder._clipping["app"]
        assert held.history_bytes <= limit
        assert len(held.captions) == 2

        recorder.save_sentence("evicted", [("app", "oldest")])
        recorder.save_sentence("saved", [("app", "newest")])
        recorder.drain()
        assert read(store, "evicted") == b""
        assert read(store, "saved") == pcm(samples[RATE - margin : 2 * RATE + margin])
    finally:
        recorder.close()


@pytest.fixture(scope="module")
def long_capture() -> np.ndarray:
    """Keep speech across the 120-second wrap, with a compressible PCM ramp
    elsewhere so even a one-sample shift is visible in the playback check."""
    speech = audio()
    ramp = np.arange(32 * len(speech), dtype=np.int32)
    # A plain int16 ramp hides repeats of 65,536 samples. Vary the phase
    # jump each second so nearby shifts can't line up successive ramps either.
    ramp += (ramp // RATE) ** 2
    samples = ramp.astype(np.int16).astype(np.float32) / 32768
    start = 120 * RATE - len(speech) // 2
    samples[start : start + len(speech)] = speech
    samples.flags.writeable = False
    return samples.reshape(32, -1)


@pytest.mark.real_fs(
    reason="verifies SessionAudio removes the live session directory on delete"
)
def test_legacy_session_and_recent_clip_keep_exact_samples_and_delete(
    tmp_path: Path,
    memory_database: MemoryDatabase,
    long_capture: np.ndarray,
) -> None:
    samples = audio()
    recent_pcm = pcm(long_capture.ravel()[-120 * RATE :])
    store = ClipStore(memory_database.uri)
    store.append(
        Recording("old", "previous", 1.0, "recent", "Public fixture", 0),
        [(0, flac(np.frombuffer(recent_pcm, dtype="<i2")))],
    )
    store.append(
        Recording("whole", "history", 2.0, ClipMode.SESSION, "Public fixture", 0),
        [(0, public_flac())],
    )
    sessions = SessionAudio(tmp_path / "sessions", recover_on_open=False)
    recorder = ClipRecorder(store, session_audio=sessions, clock=lambda: 0.125)
    try:
        whole, recent = store.recordings()
        assert read(store, whole.key) == pcm(samples)
        assert whole.size < len(pcm(samples))
        assert recent.mode == ClipMode.RECENT
        assert read(store, recent.key) == recent_pcm
        assert whole.session != recent.session
        recorder.delete(recent.session)
        recorder.drain()
        assert store.recordings() == [whole]
        assert not read(store, recent.key)
        recorder.start("app", "Public fixture", session_id="live", session_origin=0)
        recorder.frame("app", 0, samples)
        recorder.frame("other", 0, samples)
        recorder.drain()
        assert recorder.mode("app") == ClipMode.SESSION
        recorder.delete()
        recorder.drain()
        assert store.recordings() == []
        assert recorder.mode("app") is None
        assert not (sessions.root / "live").exists()
    finally:
        recorder.close()


@pytest.fixture
def window_store(memory_database: MemoryDatabase) -> Iterator[tuple[ClipStore, Mock]]:
    # Observe the worker after schema setup. Even a transient open while holding
    # a window must fail the test, and Save still uses real SQLite connections.
    with (
        memory_clip_store(memory_database) as store,
        patch.object(
            clip_store.sqlite3, "connect", wraps=clip_store.sqlite3.connect
        ) as connect,
    ):
        yield store, connect


def test_clipping_keeps_exact_samples_across_a_ring_wrap(
    window_store: tuple[ClipStore, Mock], long_capture: np.ndarray
) -> None:
    store, connect = window_store
    with closing(ClipRecorder(store)) as recorder:
        recorder.set_clipping(True)
        for index, samples in enumerate(long_capture):
            recorder.frame("app", index * len(samples) / RATE, samples)
            recorder.drain()
        connect.assert_not_called()
        end = long_capture.size / RATE
        recorder.mark("app", "window", 0, end - MARGIN.value)
        recorder.save_sentence("kept", [("app", "window")])
        recorder.drain()
        connect.assert_called()
        assert read(store, "kept") == pcm(long_capture.ravel()[-120 * RATE :])


def test_clipping_expires_old_samples_and_fills_a_quiet_gap(
    window_store: tuple[ClipStore, Mock],
) -> None:
    store, connect = window_store
    samples = audio()
    with closing(ClipRecorder(store)) as recorder:
        recorder.set_clipping(True)
        recorder.frame("app", 0, samples)
        # The first packet after a long gap must clear all earlier speech.
        recorder.frame("app", 125, samples[:RATE])
        recorder.mark("app", "expired", 0, 1)
        recorder.mark("app", "quiet", 6, 125 - MARGIN.value)
        recorder.drain()
        connect.assert_not_called()
        recorder.save_sentence("old", [("app", "expired")])
        recorder.save_sentence("kept", [("app", "quiet")])
        recorder.drain()
        connect.assert_called()
        assert not recorder.has("old")
        assert read(store, "kept") == bytes(119 * RATE * 2)


def test_session_deletion_also_removes_attached_sentences(
    memory_database: MemoryDatabase,
) -> None:
    # Playback must read both stored blocks in order after overlapping margins are cut.
    with (
        memory_clip_store(memory_database) as store,
        closing(ClipRecorder(store)) as recorder,
    ):
        recorder.set_clipping(True)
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


def test_removing_a_category_after_restart_deletes_its_sentence_audio(
    memory_database: MemoryDatabase,
) -> None:
    store = ClipStore(memory_database.uri)
    recorder = ClipRecorder(store)
    learning = MemoryLearningStore()
    vocab = vocabulary(learning)
    vocab.sentence_clips = recorder
    try:
        recorder.set_clipping(True)
        recorder.frame("app", 0, audio())
        recorder.mark("app", "c", 1, 2)
        kept = vocab.save_sentence(PARTS, "Public sample", "", captions=[("app", "c")])
        recorder.drain()
        assert read(store, kept.id)
        reopened = vocabulary(learning)
        reopened.sentence_clips = recorder
        reopened.unsave_sentence(kept.id)
        recorder.drain()
    finally:
        recorder.close()

    # The recorder can mask stale audio and opening ClipStore purges marked rows.
    # Inspect both tables before startup cleanup can hide an incomplete deletion.
    with closing(memory_database.connect()) as db:
        assert db.execute("SELECT 1 FROM recordings").fetchone() is None
        assert db.execute("SELECT 1 FROM blocks").fetchone() is None
    assert ClipStore(memory_database.uri).recordings() == []


@pytest.mark.real_fs(
    reason="verifies SQLite max_page_count enforces the on-disk file size cap"
)
def test_cap_keeps_existing_clips_when_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import polyglotic_desktop.platform.clip_store as storage

    monkeypatch.setattr(storage, "STORE_MIB", SimpleNamespace(value=1))
    store = ClipStore(tmp_path / "clips.sqlite")
    rec = Recording("one", "session", 1, ClipMode.SESSION, "public", 0)
    first = public_flac()
    store.append(rec, [(0, first)])
    with pytest.raises(sqlite3.OperationalError, match="full"):
        store.append(rec, [(RATE, first * 128)])
    assert isinstance(store.path, Path)
    assert store.path.stat().st_size <= 1024**2
    assert store.recordings()[0].size == len(first)
    assert STORE_MIB.default == 256


def test_speaker_prefers_saved_clip_and_uses_voice_after_deletion() -> None:
    store = MemoryClips()
    recorder = ClipRecorder(store)
    voices = Voices(length=0.05)
    outputs: list[Output] = []
    device = speaker_with(voices, outputs)
    player: ClipSpeaker = device
    try:
        recorder.set_clipping(True)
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
        assert not store.recordings()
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


class MemoryOpusWriter(SessionAudioWriter):
    """Encode every capture packet on the worker. File recovery has separate tests."""

    def __init__(self, stream: io.BytesIO) -> None:
        self.frames = 0
        self.file = sf.SoundFile(
            stream,
            "w",
            samplerate=RATE,
            channels=1,
            format="OGG",
            subtype="OPUS",
            compression_level=opus_compression_level(OPUS_BITRATE_KBPS.value * 1000),
        )

    def write(self, samples: np.ndarray) -> None:
        # Explicit flush on a virtual stream calls fsync(-1) for every packet.
        self.file.write(samples)
        self.frames += len(samples)

    def close(self) -> None:
        self.seal()


class MemorySessions(SessionAudio):
    def __init__(self) -> None:
        self.streams: list[tuple[str, io.BytesIO]] = []

    def open(
        self, session: str, source: str, label: str, start_ms: int
    ) -> SessionAudioWriter:
        stream = io.BytesIO()
        self.streams.append((session, stream))
        return MemoryOpusWriter(stream)


def test_public_caption_sender_and_usage_match_with_recording_on_and_off() -> None:
    samples = np.concatenate([audio(), np.zeros(RATE, dtype="float32")])
    store = MemoryClips()
    sessions = MemorySessions()
    recorder = ClipRecorder(store, session_audio=sessions, clock=lambda: T0)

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
            recorder.start(
                APP.id,
                "local-only source label",
                session_id="history",
                session_origin=T0,
            )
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
        off = run(False)
        assert not sessions.streams
        on = run(True)
        assert off[0] and any(wire for _, wire in off[0])
        assert on == off
        recorder.drain()
        [(session, stream)] = sessions.streams
        assert session == "history"
        stream.seek(0)
        with sf.SoundFile(stream) as recorded:
            assert recorded.subtype == "OPUS" and recorded.samplerate == RATE
            assert len(recorded.read(dtype="float32")) == len(samples)
        assert not store.recordings()
        print(
            f"Caption dispatch shift: {max(abs(a - b) for a, b in zip(off[1], on[1], strict=True))} samples"
        )
    finally:
        recorder.close()


@pytest.mark.real_fs(
    reason="timing budget measures real ClipStore SQLite and SessionAudio Opus files"
)
@pytest.mark.timing
@pytest.mark.parametrize("recording", [False, True])
def test_public_audio_holding_budgets(tmp_path: Path, recording: bool) -> None:
    samples = audio()
    chunks = [samples[i : i + 160] for i in range(0, len(samples), 160)]
    duration = 16 * len(samples) / RATE
    # Both recording modes check the stored FLAC size through a separate connection.
    store = ClipStore(tmp_path / "clips.sqlite")
    sessions = SessionAudio(tmp_path / "sessions", recover_on_open=False)
    recorder = ClipRecorder(store, clock=lambda: 0, session_audio=sessions)

    def play(session: str) -> float:
        # The 1% budget covers holding FLAC sentence clips. Measure that
        # increment over Opus alone during Record. Each pass needs its own
        # session because the writer trims overlapping capture timestamps.
        if recording:
            recorder.start("app", "public", session_id=session, session_origin=0)
            recorder.drain()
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
        off = play("baseline")
        recorder.stop("app")
        recorder.set_clipping(True)
        on = play("clipping")
        assert not store.recordings()
        added = 100 * (on - off) / duration
        vocab = vocabulary(MemoryLearningStore())
        vocab.sentence_clips = recorder
        before = time.perf_counter()
        vocab.save_sentence(PARTS, "Public sample", "", captions=[("app", "15")])
        save_ms = (time.perf_counter() - before) * 1000
        recorder.drain()
        opus_cpu_percent: float | None = None
        if recording:
            recorder.stop("app")
            recorder.drain()
            opus_cpu_percent = 100 * off / duration
            print(f"Opus alone: {opus_cpu_percent:.3f}% of one core")
            for session in ("baseline", "clipping"):
                [opus] = (sessions.root / session).glob("*.opus")
                assert sf.info(opus).frames == 16 * len(samples)
        size = sum(clip.size for clip in store.recordings())
        print(
            f"Public audio {recording=}: added CPU {added:.3f}% of one core, sentence save {save_ms:.3f} ms, FLAC {size} bytes"
        )
        if not budgets_not_judged():
            if opus_cpu_percent is not None:
                assert opus_cpu_percent < OPUS_ALONE_CPU_PERCENT_BUDGET
            assert added < 1
            assert save_ms < 50
        assert size > 0
    finally:
        recorder.close()


@pytest.mark.real_fs(
    reason="verifies SessionAudio writes and trims an Opus file on disk when recording=True"
)
@pytest.mark.parametrize(
    "recording,clipping", [(False, True), (True, False), (True, True)]
)
def test_only_clipping_allocates_a_ring(
    request: pytest.FixtureRequest, recording: bool, clipping: bool
) -> None:
    samples = audio()
    # Only Record writes a trimmed Opus stretch whose final frame count we check.
    sessions = (
        SessionAudio(
            request.getfixturevalue("tmp_path") / "sessions", recover_on_open=False
        )
        if recording
        else None
    )
    recorder = ClipRecorder(
        MemoryClips(),
        session_audio=sessions,
        clock=lambda: 0.125,
    )
    try:
        if clipping:
            recorder.set_clipping(True)
            recorder.frame("app", 0, samples)
            recorder.drain()
            recorder.set_clipping(False)
            recorder.drain()
        tracemalloc.start()
        before_bytes = tracemalloc.get_traced_memory()[0]
        recorder.set_clipping(clipping)
        if recording:
            recorder.start("app", "public", session_id="history", session_origin=0)
        recorder.frame("app", 0, samples)
        recorder.drain()
        peak = tracemalloc.get_traced_memory()[1] - before_bytes
        ring = 120 * RATE * 2
        if clipping:
            assert ring <= peak < 2 * ring
        else:
            assert peak < ring
        if recording:
            recorder.stop("app")
            recorder.drain()
            assert sessions is not None
            [opus] = (sessions.root / "history").glob("*.opus")
            assert sf.info(opus).frames == len(samples) - RATE // 8
    finally:
        tracemalloc.stop()
        recorder.close()


@pytest.mark.real_fs(
    reason="verifies finalized SessionAudio Opus recording alongside saved sentence clip"
)
def test_clipping_keeps_a_saved_sentence_with_or_without_record(
    disposable_store_dir: Path, memory_database: MemoryDatabase
) -> None:
    """Clipping on: a live Save keeps that sentence's clip with no
    Record running, and still does while Record keeps the session."""
    samples = audio()
    margin = round(MARGIN.value * RATE)
    # Reopen saved FLAC alongside the live session's finalized Opus recording.
    store = ClipStore(memory_database.uri)
    sessions = SessionAudio(disposable_store_dir / "sessions", recover_on_open=False)
    recorder = ClipRecorder(
        store, session_audio=sessions, clock=lambda: 0.0, label_of=lambda _: "Fixture"
    )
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
        recorder.start("app", "Fixture", session_id="live", session_origin=0)
        recorder.frame("app", later, samples)
        recorder.mark("app", "d", later + 1, later + 2)
        recorder.save_sentence("recording", [("app", "d")])
        recorder.drain()
        assert recorder.mode("app") == ClipMode.SESSION
        recorder.stop("app")
        recorder.drain()
        assert sessions.recorded_session("live") is not None
        assert {(r.key, r.session) for r in store.recordings()} == {
            ("alone", kept.session),
            ("recording", "live"),
        }
        assert read(store, "recording") == pcm(
            samples[RATE - margin : 2 * RATE + margin]
        )
    finally:
        recorder.close()


def test_clipping_off_keeps_no_clip_and_drops_what_it_held() -> None:
    """Clipping off: no Save keeps audio, and turning it off forgets the
    speech held so far."""
    samples = audio()
    store = MemoryClips()
    recorder = ClipRecorder(store)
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
