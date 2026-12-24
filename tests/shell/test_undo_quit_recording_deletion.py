"""Orderly Quit finishes History row-delete audio cleanup held open for Undo."""

from __future__ import annotations

import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.shell import recorder
from tests.shell.deletion import history_settings, seed_audio, seed_sessions
from tests.shell.probe import run_probe
from tests.shell.test_recording_retention_quit import PCM
from tests.ui_next.history_delete import delete_row
from tests.ui_next.history_seed import history_archive, save_history

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ports.clips import ClipMode
from polyglotic_desktop.ui_next.kit.toast import current_toast

TARGET = "c4b1e832-7c9f-4e11-b50a-3a61e2f90d41"
NEIGHBOUR = "91e07a64-2b4d-48e0-8c35-5f2049e7ab12"
ORIGINAL = "Synthetic session deleted before orderly quit."


def probe(work: Path) -> None:
    at = datetime.now(UTC).isoformat()
    data = work / "data"
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    failures: list[Exception] = []

    def seed_profile(path: Path, *, settings=None, **kwargs) -> None:
        seed(path, settings=history_settings(settings), **kwargs)
        with closing(history_archive()) as archive:
            seed_sessions(archive, at, ORIGINAL, TARGET, NEIGHBOUR)
            save_history(archive, path / "history.db")

        seed_audio(
            path,
            PCM,
            clips=(
                ("target-legacy", TARGET, ClipMode.SESSION),
                ("neighbour-legacy", NEIGHBOUR, ClipMode.SESSION),
                ("saved-copy", TARGET, ClipMode.SENTENCE),
            ),
            recordings=(TARGET, NEIGHBOUR),
        )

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
                delete_row(page, TARGET)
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
        recorder.recording_outputs(patch, persist_settings=False)
        patch.setattr(recorder, "seed_data_folder", seed_profile)
        patch.setattr(recorder, "_install_main_wrappers", install)
        receipt = recorder.run_scenario("normal_tray_quit", work, record_quit=False)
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
    archive = SqliteHistory(data / "history.db", rules=Retention())
    try:
        assert archive.get_session(TARGET) is None
        assert archive.get_session(NEIGHBOUR) is not None
        assert archive.pending_audio_deletions() == ()
    finally:
        archive.close()


def test_orderly_quit_finishes_undo_held_audio_deletion(tmp_path: Path) -> None:
    result = run_probe(__file__, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]))
