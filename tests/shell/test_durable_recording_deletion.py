"""Confirmed recording deletion survives an interrupted desktop process."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

import pytest
from tests.shell import recorder
from tests.shell import test_delete_unkept_recordings as bulk
from tests.shell import test_opus_recovery_startup as archived
from tests.shell import test_recording_retention_quit as live
from tests.shell.probe import read_result, run_probe, send_result
from tools.settings_corpus.reopen import (
    RELEASE_WRITERS,
    release_command,
)

from polyglotic_desktop.adapters.run_health import hard_exit
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio

OLD_WRITER_REF = RELEASE_WRITERS["0.1.17"].commit  # the last writer before 0.2.0

INTERRUPTED_DELETE = 86


def _start(work: Path, stage: str, action: str) -> None:
    real_delete = SessionAudio.delete
    real_open = SqliteHistory.__init__
    identity = sys.stdin.read() if stage != "interrupt" else None

    def delete(audio: SessionAudio, session: str) -> None:
        if stage == "interrupt":
            # Exit at the deletion boundary without running shutdown handlers.
            # Only this exit code proves we reached it, even on a slow startup.
            send_result({"session": session})
            hard_exit(INTERRUPTED_DELETE)
        if stage == "blocked-recording" and session == identity:
            raise PermissionError("synthetic temporarily unavailable recording")
        real_delete(audio, session)

    def open_history(self, path: Path, **kwargs) -> None:
        if stage == "blocked-archive":
            raise sqlite3.OperationalError("synthetic temporarily unavailable archive")
        real_open(self, path, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SessionAudio, "delete", delete)
        patch.setattr(SqliteHistory, "__init__", open_history)
        if stage == "interrupt":
            if action == "audio":
                archived.probe(work, "delete-audio")
            elif action == "bulk":
                bulk.probe(work, fail_audio=False, reopening=False, late_caption=False)
            else:
                live.probe(work, "ask-discard", stop_first=False)
        else:
            recorder.recording_outputs(patch, persist_settings=False)
            patch.setattr(recorder, "seed_data_folder", lambda *_args, **_kwargs: None)
            result = recorder.run_scenario("normal_tray_quit", work, record_quit=False)
            assert result["exit_code"] == 0 and not result["running_note_left"]


@pytest.mark.parametrize("action", ["audio", "discard", "bulk"])
@pytest.mark.row(118)
def test_confirmed_deletion_retries_after_process_exit(
    action: str,
    tmp_path: Path,
    recording_seed: Path,
    saved_dictionaries: Callable[[Path], None],
) -> None:
    saved_dictionaries(tmp_path)
    data = tmp_path / "data"
    path = data / "history.db"
    # Bulk writes its own populated archive. The other probes start with
    # a private closed schema and commit the deletion in the real shell.
    if action != "bulk":
        data.mkdir()
        shutil.copyfile(recording_seed / path.name, path)
    if action == "audio":
        archived.seed_legacy_clips(data / "audio-clips.sqlite")
    interrupted_run = run_probe(__file__, tmp_path, "interrupt", action)
    assert interrupted_run.returncode == INTERRUPTED_DELETE, (
        interrupted_run.stdout + interrupted_run.stderr
    )
    identity = read_result(interrupted_run.stdout)["session"]
    assert isinstance(identity, str) and identity
    folder = data / "session-recordings" / identity

    def recover(work: Path, stage: str) -> None:
        result = run_probe(__file__, work, stage, action, stdin=identity)
        assert result.returncode == 0, result.stdout + result.stderr

    def verify_archive(*, pending: bool) -> None:
        archive = SqliteHistory(path, rules=Retention())
        try:
            assert archive.pending_audio_deletions() == ((identity,) if pending else ())
            assert (archive.get_session(identity) is not None) == (action == "audio")
            if action == "bulk":
                assert identity == bulk.UNKEPT
                assert archive.get_session(bulk.KEPT) is not None
            if action == "audio":
                (line,) = archive.lines_after(identity, None, limit=2)
                assert (
                    line.original == "A synthetic caption that survives audio deletion."
                )
        finally:
            archive.close()

    saved = "saved" if action == "audio" else "saved-copy"
    samples = live.SAVED_PCM if action == "discard" else live.PCM
    audio_files = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert len(audio_files) == 2 and any(name.endswith(".opus") for name in audio_files)
    if action == "discard":
        # A replacement profile lacks the owning archive and its deletion intent.
        clone = tmp_path / "missing-archive"
        clone_data = clone / "data"
        clone_folder = clone_data / "session-recordings" / identity
        clone_folder.mkdir(parents=True)
        saved_dictionaries(clone)
        # Keep the interrupted run and its saved sentence without copying logs
        # or writing the original settings and sidecar just to overwrite them.
        for name in ("running.json", "audio-clips.sqlite"):
            shutil.copyfile(data / name, clone_data / name)
        settings = json.loads((data / "settings.json").read_bytes())
        settings["history_keep_for"] = KeepFor.NEVER.value
        (clone_data / "settings.json").write_text(
            json.dumps(settings), encoding="utf-8"
        )
        before = audio_files.copy()
        (sidecar,) = (name for name in before if name.endswith(".json"))
        interrupted = json.loads(before[sidecar])
        interrupted["end_ms"] = None
        before[sidecar] = json.dumps(interrupted).encode()
        for name, contents in before.items():
            (clone_folder / name).write_bytes(contents)
        recover(clone, "retry")
        assert {p.name: p.read_bytes() for p in clone_folder.iterdir()} == before
        clone_store = ClipStore(clone_data / "audio-clips.sqlite")
        assert list(clone_store.playback(saved)) == [
            (samples.tobytes(), VAD_SAMPLE_RATE)
        ]
    verify_archive(pending=True)
    recover(tmp_path, "blocked-archive")
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == audio_files
    verify_archive(pending=True)
    recover(tmp_path, "blocked-recording")
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == audio_files
    verify_archive(pending=True)
    recover(tmp_path, "retry")
    recover(tmp_path, "retry")
    verify_archive(pending=False)
    assert not folder.exists()
    store = ClipStore(data / "audio-clips.sqlite")
    assert list(store.playback(saved)) == [(samples.tobytes(), VAD_SAMPLE_RATE)]
    if action == "audio":
        assert store.session_audio(archived.LEGACY) is not None
    elif action == "bulk":
        assert store.has("kept-legacy") and not store.has("unkept-legacy")
        assert (folder.parent / bulk.KEPT).is_dir()


def test_pending_deletion_table_upgrades_the_actual_old_writer_database(
    tmp_path: Path, release_source: Callable[[str], Path]
) -> None:
    source = release_source(OLD_WRITER_REF)
    database = tmp_path / "old.db"
    original = "The older writer kept this transcript."
    setup = """
import sys
from datetime import UTC, datetime
from pathlib import Path
from polyglotic_desktop.adapters.run_health import hard_exit
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

now = datetime.now(UTC)
at = now.isoformat()
archive = SqliteHistory(Path(sys.argv[1]), rules=Retention(), now=now)
header = SessionHeader("legacy", at, at, "other", "lesson", "en", "", "", True)
archive.add_lines(header, [SessionLine("legacy", 1, at, sys.argv[2], "")])
archive.close()
"""
    result = subprocess.run(
        release_command(source, setup, str(database), original),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() in {(4,), (5,)}

    rules = Retention(KeepFor.DAYS_7)
    archive = SqliteHistory(database, rules=rules)
    try:
        assert archive.rules == rules
        assert not archive.request_audio_deletion("unowned")
        assert archive.request_audio_deletion("legacy")
        assert archive.request_audio_deletion("legacy")
    finally:
        archive.close()
    archive = SqliteHistory(database, rules=rules)
    try:
        assert archive.pending_audio_deletions() == ("legacy",)
        (line,) = archive.lines_after("legacy", None, limit=2)
        assert line.original == original
    finally:
        archive.close()
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (5,)


if __name__ == "__main__":
    _start(Path(sys.argv[1]), sys.argv[2], sys.argv[3])
