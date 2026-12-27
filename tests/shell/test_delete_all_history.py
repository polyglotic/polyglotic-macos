"""Qualify Settings' confirmed History wipe through normal desktop launches."""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from PySide6.QtCore import QLocale, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.shell import recorder
from tests.shell.deletion import (
    ReadOnlyClips,
    compact_history_archive,
    history_settings,
    seed_audio,
    seed_sessions,
)
from tests.shell.probe import run_probe
from tests.shell.test_recording_retention_quit import PCM, _wait_for
from tests.sqlite_files import compact_learning_store
from tests.ui_next.history_delete import delete_row
from tests.ui_next.history_seed import save_history

from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ports.history import SessionMark
from polyglotic_desktop.ports.learning import (
    StoredSavedWord,
    StoredSentence,
    StoredSentencePart,
)
from polyglotic_desktop.ui_next.kit.toast import current_toast
from polyglotic_desktop.ui_next.settings_page import SettingsPage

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
            settings=history_settings(settings),
            **{**kwargs, "with_consent": False},
        )
        file = path / "history.db"
        with compact_history_archive() as archive:
            seed_sessions(archive, at, ORIGINAL, UNMARKED, KEPT, UNDO, kept=KEPT)
            archive.edit_line(KEPT, 1, EDITED, EDITED, at)
            archive.add_mark(SessionMark(KEPT, 1, "sentence", "saved", 0, 6))
            archive.add_heard(KEPT, [("saved-word", 1)])
            archive.index_search_chunk()
            save_history(archive, file)
        contents = file.read_bytes()
        assert ORIGINAL.encode() in contents
        assert EDITED.encode() in contents

        with closing(compact_learning_store()) as learning:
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
            with (path / "learning.sqlite").open("xb") as target:
                target.write(learning._db.serialize())

        seed_audio(
            path,
            PCM,
            clips=(
                ("legacy-kept", KEPT, ClipMode.SESSION),
                ("undo-audio", UNDO, ClipMode.SESSION),
                ("saved", KEPT, ClipMode.SENTENCE),
                ("unrelated-legacy", "ambiguous-legacy", ClipMode.SESSION),
            ),
            recordings=(UNMARKED,),
        )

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
                assert archive._db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
                interface.hub.show(picker=False)
                interface.hub.window.go_to("history")
                delete_row(history, UNDO)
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
        recorder.recording_outputs(patch, persist_settings=False)
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(SessionAudio, "delete", delete_recording)
        receipt = recorder.run_scenario(
            "normal_tray_quit", work, persist=("learning",), record_quit=False
        )
    if failures:
        print(f"Delete History fixture: {failures[0]}", file=sys.stderr)
        raise failures[0]
    assert receipt["exit_code"] == 0
    with closing(
        sqlite3.connect(
            (data / "learning.sqlite").absolute().as_uri() + "?mode=ro", uri=True
        )
    ) as db:
        assert db.execute("SELECT original FROM saved_sentences").fetchall() == [
            (SAVED,)
        ]
        assert db.execute("SELECT entry_id FROM saved_words").fetchall() == [
            ("saved-word",)
        ]
    clips = ReadOnlyClips(data / "audio-clips.sqlite")
    assert clips.playback("saved") == [(PCM.tobytes(), VAD_SAMPLE_RATE)]
    assert clips.has("unrelated-legacy")
    assert not clips.has("legacy-kept") and not clips.has("undo-audio")
    assert (data / "session-recordings" / UNMARKED).exists() == (
        fail_audio and not reopening
    )


@pytest.mark.row(50)
@pytest.mark.parametrize("fail_audio", [False, True], ids=["success", "retry"])
def test_delete_all_history_removes_archive_and_preserves_saved_data(
    tmp_path: Path, fail_audio: bool
) -> None:
    for stage in ("first", "reopen"):
        result = run_probe(__file__, tmp_path, str(int(fail_audio)), stage)
        assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(
        Path(sys.argv[1]),
        fail_audio=sys.argv[2] == "1",
        reopening=sys.argv[3] == "reopen",
    )
