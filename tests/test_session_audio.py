"""Whole-session Opus stretches; the speech is the repository's public fixture."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import numpy as np
import pytest
import soundfile as sf

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import (
    CaptionArchiveSubscription,
    SessionRecorder,
    begin_history_listening,
    recover_interrupted_recording,
)
from polyglotic_desktop.core.history.retention import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    SpeechTimes,
    WordTime,
)
from polyglotic_desktop.core.listening.clip_limits import (
    MIN_FREE_GIB,
    SESSION_GAP_FILL_SECONDS,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE as RATE
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

PUBLIC = Path(__file__).parent / "audio" / "fleurs-en-10098964113747380446.flac"


def _audio() -> np.ndarray:
    samples, rate = sf.read(PUBLIC, dtype="float32")
    assert rate == RATE
    return samples


def test_a_whole_session_stretch_is_one_growing_opus_file_with_its_sidecar(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pcm16_rounding = Mock(wraps=np.rint)
    monkeypatch.setattr(np, "rint", pcm16_rounding)
    audio = SessionAudio(tmp_path / "session-recordings")
    recorder = ClipRecorder(
        ClipStore(tmp_path / "audio-clips.sqlite"),
        session_audio=audio,
        clock=lambda: 10.0,
        session_origin=9.0,
    )
    try:
        recorder.start("app", "Public fixture", ClipMode.SESSION, session_id="history")
        recorder.frame("app", 10, _audio()[:RATE])
        recorder.drain()
        [opus] = (audio.root / "history").glob("*.opus")
        first_size = opus.stat().st_size
        recorder.frame("app", 11, _audio()[RATE : 2 * RATE])
        recorder.stop("app")
        recorder.drain()
        assert opus.stat().st_size > first_size
        assert sf.info(opus).frames == 2 * RATE
        pcm16_rounding.assert_not_called()
        metadata = json.loads(opus.with_suffix(".json").read_text(encoding="utf-8"))
        assert metadata == {
            "bitrate_kbps": 48,
            "channels": 1,
            "end_ms": 3000,
            "label": "Public fixture",
            "sample_rate": RATE,
            "source": "app",
            "start_ms": 1000,
        }
        # Check the encoded signal as well as the sidecar's requested bitrate.
        reference = _audio()[: 2 * RATE]
        legacy = tmp_path / "24kbps.opus"
        sf.write(
            legacy,
            reference,
            RATE,
            format="OGG",
            subtype="OPUS",
            compression_level=1 - 24 / 256,
        )
        old, _ = sf.read(legacy)
        kept, _ = sf.read(opus)
        assert np.mean((kept - reference) ** 2) < np.mean((old - reference) ** 2)
    finally:
        recorder.close()


def test_stopping_and_starting_recording_makes_a_second_stretch_and_no_padding(
    tmp_path: Path,
) -> None:
    audio = SessionAudio(tmp_path / "recordings")
    now = 0.0
    recorder = ClipRecorder(
        ClipStore(tmp_path / "clips.sqlite"), session_audio=audio, clock=lambda: now
    )
    try:
        for at in (0.0, 10.0):
            now = at
            recorder.start("app", "Public", ClipMode.SESSION, session_id="same")
            recorder.frame("app", at, _audio()[:RATE])
            recorder.stop("app")
        recorder.drain()
        files = sorted((audio.root / "same").glob("*.opus"))
        assert len(files) == 2
        assert [sf.info(item).frames for item in files] == [RATE, RATE]
        sidecars = [json.loads(item.with_suffix(".json").read_text()) for item in files]
        assert [item["start_ms"] for item in sidecars] == [0, 10_000]
        recorded = audio.recorded_session("same")
        assert recorded is not None
        assert recorded.encoded_bytes == sum(file.stat().st_size for file in files)
    finally:
        recorder.close()


def _stretches(folder: Path) -> list[tuple[int, int, int]]:
    """(start_ms, end_ms, frames) of each stretch, in time order."""
    result = []
    for sidecar in folder.glob("*.json"):
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
        frames = sf.info(sidecar.with_suffix(".opus")).frames
        result.append((metadata["start_ms"], metadata["end_ms"], frames))
    return sorted(result)


def _record(tmp_path: Path, packets: list[tuple[float, int]]) -> Path:
    """Record one session from `at`-stamped packets of `n` samples each."""
    audio = SessionAudio(tmp_path / "recordings")
    recorder = ClipRecorder(
        ClipStore(tmp_path / "clips.sqlite"), session_audio=audio, clock=lambda: 0.0
    )
    try:
        recorder.start("app", "Public", ClipMode.SESSION, session_id="history")
        for at, n in packets:
            recorder.frame("app", at, _audio()[:n])
        recorder.stop("app")
        recorder.drain()
    finally:
        recorder.close()
    return audio.root / "history"


def test_a_capture_outage_starts_a_new_stretch_at_its_history_time(
    tmp_path: Path,
) -> None:
    folder = _record(tmp_path, [(0.0, RATE), (10.0, RATE)])
    assert _stretches(folder) == [(0, 1_000, RATE), (10_000, 11_000, RATE)]


def test_a_short_gap_is_silence_and_an_overlap_is_dropped_in_one_stretch(
    tmp_path: Path,
) -> None:
    # 1 s, then 0.5 s of silence before 1 s at 1.5 s; the packet at 2.25 s
    # repeats 0.25 s already written, so only its last 0.75 s is new.
    folder = _record(tmp_path, [(0.0, RATE), (1.5, RATE), (2.25, RATE)])
    assert _stretches(folder) == [(0, 3_250, 3 * RATE + RATE // 4)]


def test_a_writer_killed_mid_stretch_leaves_a_playable_file_kept_at_next_start(
    tmp_path: Path,
) -> None:
    root = tmp_path / "recordings"
    code = """
import sys, time
import numpy as np
from pathlib import Path
from polyglotic_desktop.platform.session_audio import SessionAudio
w = SessionAudio(Path(sys.argv[1])).open('history', 'app', 'Public', int(sys.argv[2]))
while True:
    w.write(np.zeros(16000, dtype='float32'))
    print('written', flush=True)
    time.sleep(.05)
"""
    folder = root / "history"
    protected: dict[Path, bytes] = {}
    for start in (0, 60_000):
        process = subprocess.Popen(
            [sys.executable, "-c", code, str(root), str(start)],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            assert process.stdout is not None
            for _ in range(55):
                assert process.stdout.readline() == "written\n"
        finally:
            process.kill()
            process.wait(timeout=3)
        SessionAudio(root)
        (opus,) = set(folder.glob("*.opus")) - protected.keys()
        sidecar = opus.with_suffix(".json")
        assert sf.info(opus).frames >= RATE
        assert json.loads(sidecar.read_text(encoding="utf-8"))["end_ms"] >= start + 1000
        assert {path: path.read_bytes() for path in protected} == protected
        protected.update((path, path.read_bytes()) for path in (opus, sidecar))


@pytest.mark.parametrize("choice", ["never-locked", "never-rejected", "ask"])
def test_interrupted_history_recording_respects_its_durable_disposition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, choice: str
) -> None:
    root = tmp_path / "recordings"
    history_file = tmp_path / "history.db"
    now = datetime.now(UTC)
    stamp = now.isoformat()
    target, neighbour = str(uuid4()), str(uuid4())
    synthetic = np.full(4000, 0.1, dtype=np.float32)
    saved = (synthetic * 32768).astype(np.int16)
    clips = ClipStore(tmp_path / "clips.sqlite")
    clips.append(
        Recording("saved", target, 0, ClipMode.SENTENCE, "Synthetic", 0),
        [(0, flac(saved))],
    )
    delete = SessionAudio.delete

    def locked(store: SessionAudio, session: str) -> None:
        if session == target:
            raise PermissionError("synthetic locked recording")
        delete(store, session)

    with closing(SqliteHistory(history_file, rules=Retention(), now=now)) as archive:
        audio = SessionAudio(root)
        for identity, ended in ((target, None), (neighbour, stamp)):
            header = SessionHeader(
                identity, stamp, ended, "browser", "fixture", "en", "", "", False
            )
            archive.add_lines(
                header, [SessionLine(identity, 1, stamp, "Synthetic lesson", "")]
            )
            writer = audio.open(identity, "fixture", "Synthetic", 0)
            writer.write(synthetic)
            writer.file.close()

        keep = KeepFor.ASK if choice == "ask" else KeepFor.NEVER
        archive.set_retention(Retention(keep), now)
        if choice == "never-rejected":
            archive._db.execute(
                "CREATE TRIGGER synthetic_reject BEFORE DELETE ON sessions "
                f"WHEN OLD.id = '{target}' BEGIN SELECT RAISE(ABORT, 'rejected'); END;"
            )
        with monkeypatch.context() as patches:
            if choice == "never-locked":
                patches.setattr(SessionAudio, "delete", locked)
            audio = SessionAudio(
                root,
                choose_recovery=lambda item: recover_interrupted_recording(
                    archive, item
                ),
            )
        assert audio.recorded_session(neighbour) is not None
        assert archive.get_session(neighbour) is not None
        assert (root / target).exists()
        if choice == "ask":
            assert archive.get_session(target) is not None
            assert audio.recorded_session(target) is not None
            assert not archive.pending_audio_deletions()
        elif choice == "never-rejected":
            assert archive.get_session(target) is not None
            assert audio.recorded_session(target) is None
            assert not archive.pending_audio_deletions()
        else:
            assert archive.get_session(target) is None
            assert archive.pending_audio_deletions() == (target,)

    if choice == "never-locked":
        with closing(
            SqliteHistory(history_file, rules=Retention(), now=now)
        ) as archive:
            pending = archive.pending_audio_deletions()
            audio = SessionAudio(
                root,
                choose_recovery=lambda item: recover_interrupted_recording(
                    archive, item
                ),
                pending_deletions=pending,
            )
            assert audio.recorded_session(target) is None
            assert archive.get_session(target) is None
            for session in archive.pending_audio_deletions():
                clips.discard_session(session)
                audio.delete(session)
                archive.complete_audio_deletion(session)
            assert not (root / target).exists()
            assert audio.recorded_session(neighbour) is not None
            assert archive.get_session(neighbour) is not None
    assert list(clips.playback("saved")) == [(saved.tobytes(), RATE)]


def test_history_row_undo_retains_owned_recording_and_prior_delete_intent(
    tmp_path: Path,
) -> None:
    root = tmp_path / "recordings"
    history_file = tmp_path / "history.db"
    now = datetime.now(UTC)
    stamp = now.isoformat()
    target, neighbour = str(uuid4()), str(uuid4())
    audio = SessionAudio(root)
    clips = ClipStore(tmp_path / "clips.sqlite")
    synthetic = np.full(4000, 0.1, dtype=np.float32)
    saved = (synthetic * 32768).astype(np.int16)
    clips.append(
        Recording("saved", target, 0, ClipMode.SENTENCE, "Synthetic", 0),
        [(0, flac(saved))],
    )
    with closing(SqliteHistory(history_file, rules=Retention(), now=now)) as archive:
        for identity in (target, neighbour):
            header = SessionHeader(
                identity, stamp, stamp, "browser", "fixture", "en", "", "", False
            )
            archive.add_lines(
                header, [SessionLine(identity, 1, stamp, "Synthetic lesson", "")]
            )
            writer = audio.open(identity, "fixture", "Synthetic", 0)
            writer.write(synthetic)
            writer.close()

        deleted = archive.delete_session_for_undo(target)
        assert deleted is not None and archive.pending_audio_deletions() == (target,)
        assert archive.get_session(target) is None
        assert audio.recorded_session(target) is not None
        assert not archive.request_audio_deletion(target)
        assert not archive.add_lines(
            deleted.header,
            [SessionLine(target, 2, stamp, "Queued before the delete", "")],
        )
        archive.add_session(deleted.header)
        assert archive.get_session(target) is None

        archive.restore_session(deleted)
        assert archive.pending_audio_deletions() == ()
        assert archive.open_at(target, 1)[0].original == "Synthetic lesson"
        assert audio.recorded_session(target) is not None

        assert archive.request_audio_deletion(target)
        deleted = archive.delete_session_for_undo(target)
        assert deleted is not None
        archive.restore_session(deleted)
        assert archive.pending_audio_deletions() == (target,)
        assert archive.open_at(target, 1)[0].original == "Synthetic lesson"
        # The next open should also finish a row deletion if its Undo window ended at Quit.
        assert archive.delete_session_for_undo(target) is not None

    with closing(SqliteHistory(history_file, rules=Retention(), now=now)) as archive:
        assert archive.pending_audio_deletions() == (target,)
        audio = SessionAudio(root, pending_deletions=archive.pending_audio_deletions())
        assert audio.recorded_session(target) is None
        clips.discard_session(target)
        audio.delete(target)
        archive.complete_audio_deletion(target)
        assert not (root / target).exists()
        assert archive.get_session(target) is None
        assert audio.recorded_session(neighbour) is not None
        assert archive.get_session(neighbour) is not None
    assert list(clips.playback("saved")) == [(saved.tobytes(), RATE)]


def test_recordings_are_keyed_to_the_history_session_id(tmp_path: Path) -> None:
    audio = SessionAudio(tmp_path / "recordings")
    recorder = ClipRecorder(ClipStore(tmp_path / "clips.sqlite"), session_audio=audio)
    try:
        recorder.start("app", "Public", ClipMode.SESSION, session_id="header-id")
        # One packet, on this recorder's own (monotonic) clock: a stretch with
        # no audio leaves no folder (2058).
        recorder.frame("app", time.monotonic(), _audio()[:RATE])
        recorder.stop("app")
        recorder.drain()
        assert (audio.root / "header-id").is_dir()
        assert list((audio.root / "header-id").glob("*.opus"))
    finally:
        recorder.close()


def test_record_button_uses_history_relative_recording_offsets(tmp_path: Path) -> None:
    """The production button's History identity and epoch contracts compose."""
    now = 50_000.0
    history = CaptionArchiveSubscription(
        Mock(),
        lambda: datetime(2026, 12, 2, tzinfo=UTC),
        Retention(KeepFor.FOREVER, frozenset()),
    )
    audio = SessionAudio(tmp_path / "recordings")
    recorder = ClipRecorder(
        ClipStore(tmp_path / "clips.sqlite"), session_audio=audio, clock=lambda: now
    )
    try:
        history.begin_listening(now)
        now += 1.25
        first_id = history.session_id_for("app")
        recorder.start(
            "app",
            "Public",
            ClipMode.SESSION,
            session_id=first_id,
            session_origin=history.session_origin,
        )
        recorder.frame("app", now, np.zeros(RATE, dtype=np.float32))
        recorder.stop("app")
        now += 3
        recorder.start(
            "app",
            "Public",
            ClipMode.SESSION,
            session_id=history.session_id_for("app"),
            session_origin=history.session_origin,
        )
        recorder.frame("app", now, np.zeros(RATE, dtype=np.float32))
        recorder.stop("app")
        recorder.drain()

        sidecars = sorted((audio.root / first_id).glob("*.json"))
        metadata = [json.loads(path.read_text(encoding="utf-8")) for path in sidecars]
        assert [(item["start_ms"], item["end_ms"]) for item in metadata] == [
            (1_250, 2_250),
            (4_250, 5_250),
        ]

        history.finish_session()
        now = 60_000
        history.begin_listening(now)
        next_id = history.session_id_for("app")
        assert next_id != first_id
        assert history.session_origin == 60_000
    finally:
        recorder.close()


def test_history_and_recording_share_the_epoch_set_when_listening_begins(
    tmp_path: Path,
) -> None:
    """Built at 40 s, listening from 100 s: speech at 101 s is 1,000 ms in both."""
    wall = [datetime(2026, 12, 5, tzinfo=UTC)]
    writes: list[tuple[SessionHeader, list[SessionLine]]] = []
    history_writer = SessionRecorder(
        lambda header, lines: writes.append((header, lines)), enabled=True
    )
    history = CaptionArchiveSubscription(
        history_writer,
        lambda: wall[0],
        Retention(KeepFor.FOREVER, frozenset()),
        perf_clock=lambda: 40.0,
    )
    audio = SessionAudio(tmp_path / "recordings")
    recorder = ClipRecorder(
        ClipStore(tmp_path / "clips.sqlite"), session_audio=audio, clock=lambda: 101.0
    )
    try:
        wall[0] += timedelta(seconds=60)
        begin_history_listening(history, clock=lambda: 100.0)
        session_id = history.session_id_for("app")
        recorder.start(
            "app",
            "Public",
            ClipMode.SESSION,
            session_id=session_id,
            session_origin=history.session_origin,
        )
        recorder.frame("app", 101.0, np.zeros(RATE, dtype=np.float32))
        recorder.stop("app")
        recorder.drain()
        history(
            CaptionUpdate(
                CaptionId("heard"),
                SourceId("app"),
                CaptionKind.FINISHED,
                (Clause("invented", words=(WordTime((0, 8), 101.0, 101.5),)),),
                Language("en"),
                times=SpeechTimes(101.0, 102.0, 102.1, 102.2),
            )
        )
        assert history_writer.flush()
    finally:
        history_writer.close()
        recorder.close()

    [sidecar] = (audio.root / session_id).glob("*.json")
    recording = json.loads(sidecar.read_text(encoding="utf-8"))
    saved_header, [saved] = writes[0]
    assert saved_header.id == session_id
    assert (saved.start_ms, recording["start_ms"]) == (1_000, 1_000)
    assert json.loads(saved.words_json)[0]["start_ms"] == 1_000
    assert saved_header.clock_origin_at == "2026-12-05T00:01:00+00:00"


def test_listening_begun_after_a_caption_keeps_the_open_session_s_epoch() -> None:
    history = CaptionArchiveSubscription(
        Mock(),
        lambda: datetime(2026, 12, 5, tzinfo=UTC),
        Retention(KeepFor.FOREVER, frozenset()),
        perf_clock=lambda: 40.0,
    )
    history(
        CaptionUpdate(
            CaptionId("early"),
            SourceId("app"),
            CaptionKind.FINISHED,
            (Clause("invented"),),
            Language("en"),
        )
    )
    begin_history_listening(history, clock=lambda: 100.0)
    assert history.session_origin == history.clock_origin.monotonic_s == 40.0


def test_recording_stops_with_the_notice_below_the_free_disk_floor(
    tmp_path: Path,
) -> None:
    audio = SessionAudio(tmp_path / "recordings")
    available: float | None = MIN_FREE_GIB.value - 0.1
    now = 0.0
    checks: list[float] = []

    def free_gib() -> float:
        checks.append(now)
        if available is None:
            raise PermissionError("Synthetic recording directory unavailable")
        return available

    audio.free_gib = free_gib  # type: ignore[method-assign]
    failed: list[str] = []
    space_failed: list[str] = []
    recorder = ClipRecorder(
        ClipStore(tmp_path / "clips.sqlite"),
        failed.append,
        session_audio=audio,
        clock=lambda: now,
        space_failed=space_failed.append,
    )
    try:
        recorder.start("app", "Public", ClipMode.SESSION, session_id="history")
        recorder.drain()
        assert space_failed == ["app"] and not failed and checks == [0.0]
        assert recorder.mode("app") is None
        assert not (audio.root / "history").exists()

        available = MIN_FREE_GIB.value
        recorder.start("app", "Public", ClipMode.SESSION, session_id="history")
        recorder.frame("app", 0, _audio()[:160])
        recorder.drain()
        assert checks == [0, 0]
        checks.clear()

        available -= 0.1
        now = 59.99
        recorder.frame("app", 0.01, _audio()[160:320])
        recorder.drain()
        assert checks == []
        assert recorder.mode("app") == ClipMode.SESSION

        now = 60
        recorder.frame("app", 0.02, _audio()[320:480])
        recorder.drain()
        assert checks == [60] and space_failed == ["app", "app"] and not failed
        assert recorder.mode("app") is None
        prior = {path: path.read_bytes() for path in (audio.root / "history").iterdir()}
        preserved = audio.recorded_session("history")
        assert preserved is not None and preserved.duration_ms == 20
        assert (
            sum(
                len(pcm)
                for pcm, _ in preserved.playback(0, threading.Event(), lambda _: None)
            )
            == 640
        )

        available = MIN_FREE_GIB.value
        recorder.start("app", "Public", ClipMode.SESSION, session_id="history")
        recorder.frame("app", 60, _audio()[:160])
        recorder.stop("app")
        recorder.drain()
        assert len(list((audio.root / "history").glob("*.opus"))) == 2
        assert {path: path.read_bytes() for path in prior} == prior

        available = None
        recorder.start("unreadable", "Public", ClipMode.SESSION, session_id="other")
        recorder.drain()
        assert failed == ["unreadable"] and space_failed == ["app", "app"]
    finally:
        recorder.close()


def test_old_sqlite_recordings_still_play(tmp_path: Path) -> None:
    store = ClipStore(tmp_path / "audio-clips.sqlite")
    store.append(
        Recording("old", "session", 1, ClipMode.SENTENCE, "app", 0),
        [(0, PUBLIC.read_bytes())],
    )
    assert sum(len(pcm) for pcm, _rate in store.playback("old")) > 0


def test_deleting_session_audio_waits_for_an_open_reader(tmp_path: Path) -> None:
    audio = SessionAudio(tmp_path / "recordings")
    writer = audio.open("history", "app", "Public", 0)
    writer.write(_audio()[:RATE])
    writer.close()
    name = writer.path.name
    deleted = threading.Event()

    def delete() -> None:
        audio.delete("history")
        deleted.set()

    with audio.read("history", name) as path:
        thread = threading.Thread(target=delete)
        thread.start()
        time.sleep(0.05)
        assert path.exists() and not deleted.is_set()
    thread.join(timeout=2)
    assert deleted.is_set() and not (audio.root / "history").exists()


def test_starting_and_stopping_with_no_audio_leaves_no_file_or_folder(
    tmp_path: Path,
) -> None:
    """2058 (DECISIONS #299): a stretch that never got a sample leaves no
    empty Opus, no sidecar and no empty session folder."""
    audio = SessionAudio(tmp_path / "recordings")
    recorder = ClipRecorder(
        ClipStore(tmp_path / "clips.sqlite"), session_audio=audio, clock=lambda: 0.0
    )
    try:
        recorder.start("app", "Public", ClipMode.SESSION, session_id="history")
        recorder.stop("app")
        recorder.drain()
        assert not (audio.root / "history").exists()
    finally:
        recorder.close()


def test_a_late_first_packet_leaves_only_the_stretch_with_audio(
    tmp_path: Path,
) -> None:
    """The first packet more than the gap fill after the start opens a new
    stretch; the empty one before it leaves nothing behind (2058)."""
    late = SESSION_GAP_FILL_SECONDS.value + 1.0
    folder = _record(tmp_path, [(late, RATE)])
    assert sorted(path.suffix for path in folder.iterdir()) == [".json", ".opus"]
    start_ms = round(late * 1000)
    assert _stretches(folder) == [(start_ms, start_ms + 1_000, RATE)]
    [opus] = folder.glob("*.opus")
    played, rate = sf.read(opus, dtype="float32")
    assert rate == RATE
    delivered = _audio()[:RATE]
    assert len(played) == len(delivered)
    assert np.corrcoef(played, delivered)[0, 1] > 0.9


def test_an_empty_stretch_from_a_crash_is_removed_at_next_start(
    tmp_path: Path,
) -> None:
    """A stretch opened but never written to or closed - its file handle
    gone, as when the app is ended before the first packet - goes at the
    next start with its sidecar; a neighbouring stretch with audio stays and
    still plays (2058)."""
    root = tmp_path / "recordings"
    audio = SessionAudio(root)
    kept = audio.open("history", "app", "Public", 0)
    kept.write(_audio()[:RATE])
    kept.close()
    crashed = audio.open("history", "app", "Public", 5_000)
    crashed.file.close()  # the handle the ended process held; no close()
    assert json.loads(crashed.sidecar.read_text())["end_ms"] is None

    SessionAudio(root)

    assert not crashed.path.exists() and not crashed.sidecar.exists()
    assert sorted(path.name for path in (root / "history").iterdir()) == sorted(
        [kept.path.name, kept.sidecar.name]
    )
    assert sf.info(kept.path).frames == RATE
    assert json.loads(kept.sidecar.read_text())["end_ms"] == 1_000


def test_closing_an_empty_stretch_waits_for_an_open_reader_of_its_session(
    tmp_path: Path,
) -> None:
    """Closing an empty stretch while another stretch of its session is read
    removes only its own files: the read one and its folder stay (2058)."""
    audio = SessionAudio(tmp_path / "recordings")
    other = audio.open("history", "app", "Public", 0)
    other.write(_audio()[:RATE])
    other.close()
    with audio.read("history", other.path.name) as path:
        empty = audio.open("history", "app", "Public", 5_000)
        empty.close()
        assert path.exists() and other.sidecar.exists()
        assert not empty.path.exists() and not empty.sidecar.exists()
        assert sf.info(path).frames == RATE
    assert (audio.root / "history").exists()


def test_a_stretch_that_cannot_be_opened_at_start_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An interrupted stretch with audio that can't be opened at start - held
    open by another program, as on Windows - is kept with its sidecar, and
    completed at a later start (2058, desk FIX at 5f42300a94b1)."""
    root = tmp_path / "recordings"
    audio = SessionAudio(root)
    crashed = audio.open("history", "app", "Public", 0)
    crashed.write(_audio()[:RATE])
    crashed.file.close()  # the handle the ended process held; no close()
    real_info = sf.info
    calls: list[Path] = []

    def held_open(path: Path) -> Any:
        calls.append(Path(path))
        raise PermissionError(13, "The process cannot access the file", str(path))

    monkeypatch.setattr(sf, "info", held_open)
    SessionAudio(root)
    assert calls == [crashed.path]
    assert crashed.path.exists() and crashed.sidecar.exists()

    monkeypatch.setattr(sf, "info", real_info)
    SessionAudio(root)
    assert json.loads(crashed.sidecar.read_text())["end_ms"] == 1_000


def test_an_unreadable_stretch_that_holds_bytes_is_kept_at_start(
    tmp_path: Path,
) -> None:
    """An interrupted stretch whose file libsndfile can't parse but which is
    larger than the Opus headers alone is kept with its sidecar: it isn't
    known to be empty (2058, desk FIX at 5f42300a94b1)."""
    root = tmp_path / "recordings"
    audio = SessionAudio(root)
    crashed = audio.open("history", "app", "Public", 0)
    crashed.file.close()
    crashed.path.write_bytes(bytes(range(256)) * 195 + bytes(80))  # 50,000 bytes
    assert crashed.path.stat().st_size == 50_000

    SessionAudio(root)

    assert crashed.path.exists() and crashed.sidecar.exists()
    assert crashed.path.stat().st_size == 50_000


def test_an_empty_stretch_that_cannot_be_removed_does_not_stop_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An empty interrupted stretch whose file is held open elsewhere, so it
    can't be removed, is left for a later start; the start itself goes on
    (2058, desk FIX at 5f42300a94b1)."""
    root = tmp_path / "recordings"
    crashed = SessionAudio(root).open("history", "app", "Public", 0)
    crashed.file.close()
    real_unlink = Path.unlink

    def held_open(path: Path, missing_ok: bool = False) -> None:
        if path == crashed.path:
            raise PermissionError(13, "The process cannot access the file", str(path))
        real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", held_open)
    started = SessionAudio(root)
    assert started.root == root and crashed.path.exists()

    monkeypatch.setattr(Path, "unlink", real_unlink)
    SessionAudio(root)
    assert not crashed.path.exists() and not crashed.sidecar.exists()
