"""Unit tests for the packaged History journey orchestrator and disk verifier."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from tools.package import history_evidence

from tools import packaged_history


def _expected(tmp_path: Path) -> history_evidence.ExpectedArtifact:
    folder = tmp_path / "Polyglotic"
    stamp_file = folder / "_internal" / "polyglotic_desktop" / "release.json"
    stamp_file.parent.mkdir(parents=True, exist_ok=True)
    stamp_file.write_text(
        json.dumps({"version": "0.2.2", "channel": "win-x64-alpha"}),
        encoding="utf-8",
    )
    (folder / "Polyglotic.exe").write_bytes(b"frozen-exe")
    return history_evidence.expected_artifact(
        folder,
        code_dir="_internal",
        executable="Polyglotic.exe",
        layout="windows",
        platform="win32",
        version="0.2.2",
        channel="win-x64-alpha",
        flavour="release",
        challenge=history_evidence.new_challenge(),
    )


def _write_closed_profile(
    profile_dir: Path,
    *,
    source_id: str,
    token_a: str,
    token_b: str,
    ended_at: str | None = "2026-12-22T00:00:10Z",
    session_id: str = "sess-1",
    lines: list[tuple[int, str, int, int]] | None = None,
    recording_sidecar: dict[str, object] | None = None,
    opus_bytes: bytes = b"OggSOpus-synthetic-payload",
    write_recording: bool = True,
) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    db_path = profile_dir / "history.db"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE sessions (
                id TEXT PRIMARY KEY,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                source_id TEXT NOT NULL
            );
            CREATE TABLE lines (
                session_id TEXT NOT NULL,
                number INTEGER NOT NULL,
                original TEXT NOT NULL,
                source_id TEXT NOT NULL,
                start_ms INTEGER,
                end_ms INTEGER,
                PRIMARY KEY(session_id, number)
            );
            """
        )
        conn.execute(
            "INSERT INTO sessions (id, started_at, ended_at, source_id) VALUES (?, ?, ?, ?)",
            (session_id, "2026-12-22T00:00:00Z", ended_at, source_id),
        )
        rows = (
            lines
            if lines is not None
            else [
                (1, f"gap {token_a}", 100, 900),
                (2, f"recorded {token_b}", 1500, 3200),
            ]
        )
        for num, text, start_ms, end_ms in rows:
            conn.execute(
                "INSERT INTO lines (session_id, number, original, source_id, start_ms, end_ms)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, num, text, source_id, start_ms, end_ms),
            )
        conn.commit()
    finally:
        conn.close()

    if write_recording:
        rec_dir = profile_dir / "session-recordings" / session_id
        rec_dir.mkdir(parents=True, exist_ok=True)
        meta = (
            recording_sidecar
            if recording_sidecar is not None
            else {"source": source_id, "start_ms": 1400, "end_ms": 3500}
        )
        (rec_dir / "stretch-001.json").write_text(json.dumps(meta), encoding="utf-8")
        if opus_bytes:
            (rec_dir / "stretch-001.opus").write_bytes(opus_bytes)


class _StubAdapter:
    def __init__(
        self,
        *,
        first_pid: int = 1001,
        second_pid: int = 1002,
        hello_version: str = "0.2.2",
        hello_channel: str = "win-x64-alpha",
        history_available: bool = True,
        write_recording: bool = True,
        opus_bytes: bytes = b"OggSOpus-synthetic-payload",
        decoded_b_frames: int = 120,
        b_audio_matched: bool = True,
        a_audio_absent: bool = True,
        replayed_b_frames: int = 120,
        playback_matched: bool = True,
        visible_tokens_matched: bool = True,
        held_preserved: bool = True,
        never_no_new_recording: bool = True,
        ended_at: str | None = "2026-12-22T00:00:10Z",
    ) -> None:
        self.first_pid = first_pid
        self.second_pid = second_pid
        self.hello_version = hello_version
        self.hello_channel = hello_channel
        self.history_available = history_available
        self.write_recording = write_recording
        self.opus_bytes = opus_bytes
        self.decoded_b_frames = decoded_b_frames
        self.b_audio_matched = b_audio_matched
        self.a_audio_absent = a_audio_absent
        self.replayed_b_frames = replayed_b_frames
        self.playback_matched = playback_matched
        self.visible_tokens_matched = visible_tokens_matched
        self.held_preserved = held_preserved
        self.never_no_new_recording = never_no_new_recording
        self.ended_at = ended_at

    def run_normal_journey(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_dir: Path,
        *,
        source_id: str,
        token_a: str,
        token_b: str,
    ) -> tuple[
        packaged_history.ProcessRun,
        packaged_history.LiveObservations,
        packaged_history.AudioCheckResult,
    ]:
        if self.history_available:
            _write_closed_profile(
                profile_dir,
                source_id=source_id,
                token_a=token_a,
                token_b=token_b,
                ended_at=self.ended_at,
                write_recording=self.write_recording,
                opus_bytes=self.opus_bytes,
            )
        return (
            packaged_history.ProcessRun(
                pid=self.first_pid,
                exit_code=0,
                hello_version=self.hello_version,
                hello_channel=self.hello_channel,
                clean_shutdown=True,
            ),
            packaged_history.LiveObservations(
                history_available=self.history_available,
                stop_before_gap=self.history_available,
                record_before_b=self.history_available,
                token_a_seen_live=True,
                token_b_seen_live=True,
                gap_a_end_ms=900,
                b_start_ms=1500,
                b_end_ms=3200,
            ),
            packaged_history.AudioCheckResult(
                decoded_b_frames=self.decoded_b_frames,
                b_audio_matched=self.b_audio_matched,
                a_audio_absent=self.a_audio_absent,
            ),
        )

    def run_reopen_and_playback(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_dir: Path,
        *,
        token_a: str,
        token_b: str,
    ) -> tuple[packaged_history.ProcessRun, packaged_history.PlaybackCheckResult]:
        return (
            packaged_history.ProcessRun(
                pid=self.second_pid,
                exit_code=0,
                hello_version=self.hello_version,
                hello_channel=self.hello_channel,
                clean_shutdown=True,
            ),
            packaged_history.PlaybackCheckResult(
                replayed_b_frames=self.replayed_b_frames,
                playback_matched=self.playback_matched,
                visible_tokens_matched=self.visible_tokens_matched,
            ),
        )

    def run_held_control(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_copy_dir: Path,
        *,
        source_id: str,
        token: str,
    ) -> tuple[packaged_history.ProcessRun, packaged_history.ProtectedControlResult]:
        return (
            packaged_history.ProcessRun(
                pid=2001,
                exit_code=0,
                hello_version=self.hello_version,
                hello_channel=self.hello_channel,
                clean_shutdown=True,
            ),
            packaged_history.ProtectedControlResult(
                live_input_ok=True,
                prior_data_preserved=self.held_preserved,
            ),
        )

    def run_never_control(
        self,
        expected: history_evidence.ExpectedArtifact,
        profile_copy_dir: Path,
        *,
        source_id: str,
        token: str,
    ) -> tuple[packaged_history.ProcessRun, packaged_history.ProtectedControlResult]:
        return (
            packaged_history.ProcessRun(
                pid=2002,
                exit_code=0,
                hello_version=self.hello_version,
                hello_channel=self.hello_channel,
                clean_shutdown=True,
            ),
            packaged_history.ProtectedControlResult(
                live_input_ok=True,
                prior_data_preserved=True,
                no_new_recording=self.never_no_new_recording,
            ),
        )


def test_normal_journey_emits_receipt_accepted_by_history_evidence(
    tmp_path: Path,
) -> None:
    expected = _expected(tmp_path)
    out = tmp_path / "out" / "receipt.json"
    report = packaged_history.run_journey(
        _StubAdapter(),
        expected,
        tmp_path / "ws",
        output_path=out,
    )
    assert report.ok
    assert report.failure_stage is None
    assert report.receipt_path == out
    validated = history_evidence.validate_receipt_file(
        out,
        expected,
        child_exit=0,
        tree_sha256_after=expected.tree_sha256,
    )
    assert validated.ok

    with pytest.raises(FileExistsError):
        packaged_history.run_journey(
            _StubAdapter(),
            expected,
            tmp_path / "ws-overwrite",
            output_path=out,
        )


def test_release_suppression_fault_fails_distinctly(tmp_path: Path) -> None:
    expected = _expected(tmp_path)
    out = tmp_path / "out" / "receipt.json"
    report = packaged_history.run_journey(
        _StubAdapter(history_available=False),
        expected,
        tmp_path / "ws",
        output_path=out,
    )
    assert not report.ok
    assert report.failure_stage == "history_unavailable"
    assert not out.exists()


def test_disconnected_clips_fault_fails_distinctly(tmp_path: Path) -> None:
    expected = _expected(tmp_path)
    out = tmp_path / "out" / "receipt.json"
    report = packaged_history.run_journey(
        _StubAdapter(write_recording=False, decoded_b_frames=0, b_audio_matched=False),
        expected,
        tmp_path / "ws",
        output_path=out,
    )
    assert not report.ok
    assert report.failure_stage == "recording_disconnected"
    assert not out.exists()


def test_protected_control_and_lifecycle_failures_are_classified(
    tmp_path: Path,
) -> None:
    expected = _expected(tmp_path)
    held_fail = packaged_history.run_journey(
        _StubAdapter(held_preserved=False), expected, tmp_path / "ws-held"
    )
    assert not held_fail.ok
    assert held_fail.failure_stage == "held_control_failed"

    never_fail = packaged_history.run_journey(
        _StubAdapter(never_no_new_recording=False), expected, tmp_path / "ws-never"
    )
    assert not never_fail.ok
    assert never_fail.failure_stage == "never_control_failed"

    same_pid = packaged_history.run_journey(
        _StubAdapter(first_pid=1001, second_pid=1001), expected, tmp_path / "ws-pid"
    )
    assert not same_pid.ok
    assert "history_check_failed:distinct_process_starts" in same_pid.problems
    assert same_pid.failure_stage == "process_lifecycle_failed"


def test_closed_db_and_recording_checks_reject_corrupt_or_incomplete_state(
    tmp_path: Path,
) -> None:
    open_session = tmp_path / "open"
    _write_closed_profile(
        open_session,
        source_id="src",
        token_a="tok-a",
        token_b="tok-b",
        ended_at=None,
    )
    res_open = packaged_history.inspect_closed_history_db(
        open_session, source_id="src", token_a="tok-a", token_b="tok-b"
    )
    assert not res_open.ok
    assert "history_session_not_ended" in res_open.problems

    reversed_tokens = tmp_path / "reversed"
    _write_closed_profile(
        reversed_tokens,
        source_id="src",
        token_a="tok-a",
        token_b="tok-b",
        lines=[(1, "tok-b", 100, 200), (2, "tok-a", 300, 400)],
    )
    res_rev = packaged_history.inspect_closed_history_db(
        reversed_tokens, source_id="src", token_a="tok-a", token_b="tok-b"
    )
    assert not res_rev.ok
    assert "history_tokens_out_of_order" in res_rev.problems

    open_rec = tmp_path / "open-rec"
    _write_closed_profile(
        open_rec,
        source_id="src",
        token_a="tok-a",
        token_b="tok-b",
        recording_sidecar={"source": "src", "start_ms": 1400, "end_ms": None},
    )
    res_rec = packaged_history.inspect_closed_history_db(
        open_rec, source_id="src", token_a="tok-a", token_b="tok-b"
    )
    assert not res_rec.ok
    assert "recording_stretch_open" in res_rec.problems

    missed_b = tmp_path / "missed-b"
    _write_closed_profile(
        missed_b,
        source_id="src",
        token_a="tok-a",
        token_b="tok-b",
        recording_sidecar={"source": "src", "start_ms": 100, "end_ms": 500},
    )
    res_miss = packaged_history.inspect_closed_history_db(
        missed_b,
        source_id="src",
        token_a="tok-a",
        token_b="tok-b",
        b_start_ms=1500,
        b_end_ms=3200,
    )
    assert not res_miss.ok
    assert "recording_misses_utterance_b" in res_miss.problems

    empty_opus = tmp_path / "empty-opus"
    _write_closed_profile(
        empty_opus,
        source_id="src",
        token_a="tok-a",
        token_b="tok-b",
        opus_bytes=b"",
    )
    res_empty = packaged_history.inspect_closed_history_db(
        empty_opus, source_id="src", token_a="tok-a", token_b="tok-b"
    )
    assert not res_empty.ok
    assert "recording_opus_missing" in res_empty.problems

    bad_root = tmp_path / "hashes"
    bad_root.mkdir()
    target = bad_root / "a.bin"
    target.write_bytes(b"one")
    first = packaged_history.snapshot_tree_hashes(bad_root)
    target.write_bytes(b"two")
    assert packaged_history.snapshot_tree_hashes(bad_root) != first
    assert packaged_history.snapshot_tree_hashes(tmp_path / "absent") == {}


def test_packaged_history_reads_no_qt() -> None:
    check = (
        "import sys; import tools.packaged_history;"
        " assert not any(n.startswith('PySide6') for n in sys.modules), 'Qt'"
    )
    done = subprocess.run(
        [sys.executable, "-B", "-c", check],
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(packaged_history.__file__).parents[1],
    )
    assert done.returncode == 0, done.stderr
