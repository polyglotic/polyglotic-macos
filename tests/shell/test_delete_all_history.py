"""Qualify Settings' confirmed History wipe through normal desktop launches."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import QLocale, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import PCM, _wait_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ports.learning import (
    StoredSavedWord,
    StoredSentence,
    StoredSentencePart,
)
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.toast import current_toast

UNMARKED = "1f9520ef-1b61-4b3e-8826-63aea6ed926b"
KEPT = "cf36d550-3fbb-4edf-be41-9310eeab171d"
UNDO = "1b2ab7d2-e202-4c14-9d09-4f2c796cd51e"
ORIGINAL = "Synthetic transcript erasure marker 174581."
EDITED = "Synthetic corrected transcript erasure marker 467392."
SAVED = "Synthetic independent learning copy."


def probe(work: Path, *, fail_audio: bool, reopening: bool) -> None:
    now = datetime.now(UTC)
    at = now.isoformat()
    data = work / "data"
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    remove_recording = SessionAudio.delete
    failures: list[Exception] = []

    def seed_profile(path, *, settings=None, **kwargs) -> None:
        if reopening:
            return
        seed(
            path,
            settings={
                **(settings or {}),
                "history_enabled": True,
                "history_keep_for": -1,
                "kept_session_notice_shown": True,
                "learning": "zh",
            },
            **kwargs,
        )
        file = path / "history.db"
        archive = SqliteHistory(file, rules=Retention(), now=now)
        try:
            for session_id in (UNMARKED, KEPT, UNDO):
                header = SessionHeader(
                    session_id,
                    at,
                    at,
                    "video",
                    "test",
                    "en",
                    "",
                    "",
                    session_id == KEPT,
                )
                archive.add_lines(
                    header, [SessionLine(session_id, 1, at, ORIGINAL, ORIGINAL)]
                )
            archive.edit_line(KEPT, 1, EDITED, EDITED, at)
            archive.add_mark(SessionMark(KEPT, 1, "sentence", "saved", 0, 6))
            archive.mark_heard("saved-word", KEPT, 1, at)
            archive.index_search_chunk()
        finally:
            archive.close()
        with closing(sqlite3.connect(file)) as db:
            assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        assert ORIGINAL.encode() in file.read_bytes()
        assert EDITED.encode() in file.read_bytes()

        learning = SqliteLearningStore(path / "learning.sqlite")
        try:
            learning.save_word(
                StoredSavedWord(
                    "saved-word", "學", "學", "xué", "learn", SAVED, "", now
                )
            )
            learning.save_sentence(
                StoredSentence(
                    "saved",
                    SAVED,
                    "",
                    (StoredSentencePart(SAVED, "", (), ""),),
                    "en",
                    now,
                    KEPT,
                    1,
                )
            )
        finally:
            learning.close()

        clips = ClipStore(path / "audio-clips.sqlite")
        for identifier, session_id, mode in (
            ("legacy-kept", KEPT, ClipMode.SESSION),
            ("undo-audio", UNDO, ClipMode.SESSION),
            ("saved", KEPT, ClipMode.SENTENCE),
            ("unrelated-legacy", "ambiguous-legacy", ClipMode.SESSION),
        ):
            clips.append(
                Recording(identifier, session_id, 0, mode, "test", 0), [(0, flac(PCM))]
            )
        audio = SessionAudio(path / "session-recordings")
        recording = audio.open(UNMARKED, "fixture", "Fixture", 0)
        recording.write(PCM.astype(np.float32) / 32768)
        recording.close()

    def delete_recording(self: SessionAudio, session_id: str) -> None:
        if fail_audio and not reopening and session_id == UNMARKED:
            raise PermissionError("Synthetic temporary sharing violation")
        remove_recording(self, session_id)

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def exercise(app) -> None:
            try:
                interface = state["interface"]
                history = interface.history_page
                assert history is not None
                archive = interface.history_archive
                assert archive is not None
                settings: SettingsPage = interface.hub.settings
                if reopening:
                    assert archive.session_count() == 0
                    assert archive.pending_audio_deletions() == ()
                    return
                assert archive.session_count() == 3
                interface.hub.show(picker=False)
                interface.hub.window.go_to("history")
                for index in range(history.list.count()):
                    item = history.list.item(index)
                    if item.data(Qt.ItemDataRole.UserRole) == UNDO:
                        history.list.setCurrentRow(index)
                        break
                assert history.tile_actions.delete_button.isVisible()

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
                    history.tile_actions.delete_button, Qt.MouseButton.LeftButton
                )
                QApplication.processEvents()
                old_undo = current_toast()
                assert old_undo is not None and old_undo.isVisible()
                assert archive.get_session(UNDO) is None
                interface.hub.window.go_to("settings")
                settings.show_section("keep_sessions")
                assert settings.delete_history.isVisible()
                size = QLocale().formattedDataSize((data / "history.db").stat().st_size)
                assert settings.history_usage.text() == (
                    f"2 kept sessions · {size} in the transcript database"
                )
                QTest.mouseClick(settings.delete_history, Qt.MouseButton.LeftButton)
                assert settings.history_delete_question.isVisible()
                assert QApplication.focusWidget() is settings.history_delete_cancel
                assert "2 kept sessions" in settings.history_delete_text.text()
                QTest.mouseClick(
                    settings.history_delete_cancel, Qt.MouseButton.LeftButton
                )
                assert archive.session_count() == 2
                assert not settings.history_delete_question.isVisible()

                outcomes: list[bool] = []
                settings.history_delete_finished.connect(outcomes.append)
                QTest.mouseClick(settings.delete_history, Qt.MouseButton.LeftButton)
                QTest.mouseClick(
                    settings.history_delete_accept, Qt.MouseButton.LeftButton
                )
                _wait_for(lambda: bool(outcomes), "Delete all History did not finish")
                assert outcomes == [not fail_audio]
                assert archive.session_count() == 0
                assert not old_undo.isVisible()
                assert archive.marks(KEPT) == []
                assert archive.heard_in("saved-word") == []
                assert archive.search_lines(ORIGINAL) == []
                for suffix in ("", "-wal", "-journal"):
                    path = data / ("history.db" + suffix)
                    contents = path.read_bytes() if path.is_file() else b""
                    assert ORIGINAL.encode() not in contents
                    assert EDITED.encode() not in contents
                if fail_audio:
                    assert set(archive.pending_audio_deletions()) == {
                        UNMARKED,
                        KEPT,
                        UNDO,
                    }
                    assert settings.delete_history.isEnabled()
                else:
                    assert archive.pending_audio_deletions() == ()
                    assert settings.history_usage.text() == "Nothing kept"
            except Exception as error:  # noqa: BLE001 - report after Qt quits normally
                failures.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(SessionAudio, "delete", delete_recording)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if failures:
        print(f"Delete History fixture: {failures[0]}", file=sys.stderr)
        raise failures[0]
    assert receipt["exit_code"] == 0
    learning = SqliteLearningStore(data / "learning.sqlite")
    try:
        assert learning.saved_sentences()[0].original == SAVED
        assert learning.load().saved_words[0].entry_id == "saved-word"
    finally:
        learning.close()
    clips = ClipStore(data / "audio-clips.sqlite")
    assert list(clips.playback("saved")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]
    assert clips.has("unrelated-legacy")
    assert not clips.has("legacy-kept") and not clips.has("undo-audio")
    assert (data / "session-recordings" / UNMARKED).exists() == (
        fail_audio and not reopening
    )


@pytest.mark.parametrize("fail_audio", [False, True], ids=["success", "retry"])
def test_delete_all_history_removes_archive_and_preserves_saved_data(
    tmp_path: Path, fail_audio: bool
) -> None:
    for stage in ("first", "reopen"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.shell.test_delete_all_history",
                str(tmp_path),
                str(int(fail_audio)),
                stage,
            ],
            env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
            capture_output=True,
            text=True,
            timeout=70,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(
        Path(sys.argv[1]),
        fail_audio=sys.argv[2] == "1",
        reopening=sys.argv[3] == "reopen",
    )
