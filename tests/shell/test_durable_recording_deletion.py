"""Confirmed recording deletion survives an interrupted desktop process."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import pytest
from tests.shell import recorder
from tests.shell import test_delete_unkept_recordings as bulk
from tests.shell import test_opus_recovery_startup as archived
from tests.shell import test_recording_retention_quit as live
from tools.settings_corpus.reopen import (
    LAST_RELEASE_REF,
    PROVISION_COMMAND,
    ReleaseSourceUnavailable,
    load_release_src,
    release_writer_required,
)

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio

REPO = Path(__file__).resolve().parents[2]


def _start(work: Path, stage: str, action: str) -> None:
    real_delete = SessionAudio.delete
    real_open = SqliteHistory.__init__
    identity = work / "interrupted-session.txt"

    def delete(audio: SessionAudio, session: str) -> None:
        if stage == "interrupt":
            written = identity.with_suffix(".writing")
            written.write_text(session, encoding="utf-8")
            written.replace(identity)
            Event().wait(30)
            raise TimeoutError("test driver did not interrupt the recording cleanup")
        if stage == "blocked-recording" and session == identity.read_text(
            encoding="utf-8"
        ):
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
            patch.setattr(recorder, "seed_data_folder", lambda *_args, **_kwargs: None)
            result = recorder.run_scenario("normal_tray_quit", work)
            assert result["exit_code"] == 0 and not result["running_note_left"]


def _command(work: Path, stage: str, action: str) -> list[str]:
    return [
        sys.executable,
        "-m",
        "tests.shell.test_durable_recording_deletion",
        str(work),
        stage,
        action,
    ]


def _launch(work: Path, stage: str, action: str) -> None:
    result = subprocess.run(
        _command(work, stage, action),
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _interrupt_after_confirming(work: Path, action: str) -> str:
    identity = work / "interrupted-session.txt"
    with subprocess.Popen(
        _command(work, "interrupt", action),
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as app:
        deadline = time.monotonic() + 15
        while (
            not identity.is_file()
            and app.poll() is None
            and time.monotonic() < deadline
        ):
            time.sleep(0.01)
        if app.poll() is None:
            app.kill()
        stdout, stderr = app.communicate(timeout=5)
        assert identity.is_file(), stdout + stderr
        assert app.returncode not in (None, 0), stdout + stderr
    return identity.read_text(encoding="utf-8")


@pytest.mark.parametrize("action", ["audio", "discard", "bulk"])
@pytest.mark.row(118)
def test_confirmed_deletion_retries_after_process_exit(
    action: str, tmp_path: Path
) -> None:
    identity = _interrupt_after_confirming(tmp_path, action)
    data = tmp_path / "data"
    path = data / "history.db"
    folder = data / "session-recordings" / identity

    def verify_archive(*, pending: bool) -> None:
        archive = SqliteHistory(path, rules=Retention(), now=datetime.now(UTC))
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
        shutil.copytree(data, clone_data, ignore=shutil.ignore_patterns("history.db*"))
        settings_path = clone_data / "settings.json"
        settings = json.loads(settings_path.read_bytes())
        settings["history_keep_for"] = KeepFor.NEVER.value
        settings_path.write_text(json.dumps(settings), encoding="utf-8")
        clone_folder = clone_data / "session-recordings" / identity
        (sidecar,) = clone_folder.glob("*.json")
        interrupted = json.loads(sidecar.read_bytes())
        interrupted["end_ms"] = None
        sidecar.write_text(json.dumps(interrupted), encoding="utf-8")
        before = {p.name: p.read_bytes() for p in clone_folder.iterdir()}
        _launch(clone, "retry", action)
        assert {p.name: p.read_bytes() for p in clone_folder.iterdir()} == before
    verify_archive(pending=True)
    _launch(tmp_path, "blocked-archive", action)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == audio_files
    verify_archive(pending=True)
    _launch(tmp_path, "blocked-recording", action)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == audio_files
    verify_archive(pending=True)
    _launch(tmp_path, "retry", action)
    _launch(tmp_path, "retry", action)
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
    tmp_path: Path,
) -> None:
    try:
        source = load_release_src(
            LAST_RELEASE_REF, tmp_path / "previous", repo_root=REPO
        )
    except ReleaseSourceUnavailable as error:
        if release_writer_required():
            pytest.fail(f"{error} (provision with {PROVISION_COMMAND})")
        pytest.skip(str(error))
    database = tmp_path / "old.db"
    original = "The older writer kept this transcript."
    setup = """
import sys
from datetime import UTC, datetime
from pathlib import Path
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
        [sys.executable, "-c", setup, str(database), original],
        env=dict(os.environ, PYTHONPATH=str(source)),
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
    archive = SqliteHistory(database, rules=rules, now=datetime.now(UTC))
    try:
        assert archive.rules == rules
        assert not archive.request_audio_deletion("unowned")
        assert archive.request_audio_deletion("legacy")
        assert archive.request_audio_deletion("legacy")
    finally:
        archive.close()
    archive = SqliteHistory(database, rules=rules, now=datetime.now(UTC))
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
