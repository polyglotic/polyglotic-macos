"""Orderly Quit finishes History row-delete audio cleanup held open for Undo."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import PCM

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.toast import current_toast

TARGET = "c4b1e832-7c9f-4e11-b50a-3a61e2f90d41"
NEIGHBOUR = "91e07a64-2b4d-48e0-8c35-5f2049e7ab12"
ORIGINAL = "Synthetic session deleted before orderly quit."


def probe(work: Path) -> None:
    now = datetime.now(UTC)
    at = now.isoformat()
    data = work / "data"
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    failures: list[Exception] = []

    def seed_profile(path: Path, *, settings=None, **kwargs) -> None:
        seed(
            path,
            settings={
                **(settings or {}),
                "history_enabled": True,
                "history_keep_for": KeepFor.FOREVER.value,
                "kept_session_notice_shown": True,
                "learning": "zh",
            },
            **kwargs,
        )
        archive = SqliteHistory(path / "history.db", rules=Retention(), now=now)
        try:
            for session_id in (TARGET, NEIGHBOUR):
                header = SessionHeader(
                    session_id, at, at, "video", "test", "en", "", "", False
                )
                archive.add_lines(
                    header, [SessionLine(session_id, 1, at, ORIGINAL, ORIGINAL)]
                )
        finally:
            archive.close()

        clips = ClipStore(path / "audio-clips.sqlite")
        for identifier, session_id, mode in (
            ("target-legacy", TARGET, ClipMode.SESSION),
            ("neighbour-legacy", NEIGHBOUR, ClipMode.SESSION),
            ("saved-copy", TARGET, ClipMode.SENTENCE),
        ):
            clips.append(
                Recording(identifier, session_id, 0, mode, "test", 0), [(0, flac(PCM))]
            )

        audio = SessionAudio(path / "session-recordings")
        for session_id in (TARGET, NEIGHBOUR):
            recording = audio.open(session_id, "fixture", "Fixture", 0)
            recording.write(PCM.astype(np.float32) / 32768)
            recording.close()

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def exercise(app) -> None:
            try:
                interface = state["interface"]
                page = interface.history_page
                assert page is not None
                archive = interface.history_archive
                assert archive is not None
                interface.hub.show(picker=False)
                interface.hub.window.go_to("history")
                for index in range(page.list.count()):
                    item = page.list.item(index)
                    if item.data(Qt.ItemDataRole.UserRole) == TARGET:
                        page.list.setCurrentRow(index)
                        break
                assert page.tile_actions.delete_button.isVisible()

                def confirm_delete() -> None:
                    dialog = QApplication.activeModalWidget()
                    if isinstance(dialog, QMessageBox):
                        delete = next(
                            (
                                btn
                                for btn in dialog.buttons()
                                if dialog.buttonRole(btn)
                                == QMessageBox.ButtonRole.DestructiveRole
                            ),
                            None,
                        )
                        assert delete is not None
                        delete.click()

                QTimer.singleShot(0, confirm_delete)
                QTest.mouseClick(
                    page.tile_actions.delete_button, Qt.MouseButton.LeftButton
                )
                toast = current_toast()
                assert toast is not None and toast.isVisible()
                assert archive.get_session(TARGET) is None
                # Audio is still held on disk while Undo is open.
                assert (data / "session-recordings" / TARGET).is_dir()
            except Exception as error:  # noqa: BLE001 - report after Qt quits normally
                failures.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if failures:
        print(f"Undo quit fixture: {failures[0]}", file=sys.stderr)
        raise failures[0]
    assert receipt["exit_code"] == 0
    assert not (data / "session-recordings" / TARGET).exists()
    assert (data / "session-recordings" / NEIGHBOUR).is_dir()
    clips = ClipStore(data / "audio-clips.sqlite")
    assert not clips.has("target-legacy")
    assert clips.has("neighbour-legacy")
    assert list(clips.playback("saved-copy")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]
    archive = SqliteHistory(data / "history.db", rules=Retention(), now=now)
    try:
        assert archive.get_session(TARGET) is None
        assert archive.get_session(NEIGHBOUR) is not None
        assert archive.pending_audio_deletions() == ()
    finally:
        archive.close()


def test_orderly_quit_finishes_undo_held_audio_deletion(tmp_path: Path) -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.shell.test_undo_quit_recording_deletion",
            str(tmp_path),
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]))
