"""Qualify History's "Delete them" on switching to Don't keep through real desktop launches."""

from __future__ import annotations

import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import PCM, _wait_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

UNKEPT = "7e41c7c1-8d0f-45d2-8a74-5e49d7bb9f11"
KEPT = "4d059086-9fb2-48fd-b73e-9a4e1320cf22"
ORIGINAL = "Synthetic unkept session transcript line."


def probe(
    work: Path, *, fail_audio: bool, reopening: bool, late_caption: bool = True
) -> None:
    now = datetime.now(UTC)
    at = now.isoformat()
    data = work / "data"
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    remove_recording = SessionAudio.delete
    failures: list[Exception] = []

    def seed_profile(path: Path, *, settings=None, **kwargs) -> None:
        if reopening:
            return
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
            for session_id, keep in ((UNKEPT, False), (KEPT, True)):
                header = SessionHeader(
                    session_id, at, at, "video", "test", "en", "", "", keep
                )
                archive.add_lines(
                    header, [SessionLine(session_id, 1, at, ORIGINAL, ORIGINAL)]
                )
        finally:
            archive.close()

        clips = ClipStore(path / "audio-clips.sqlite")
        for identifier, session_id, mode in (
            ("unkept-legacy", UNKEPT, ClipMode.SESSION),
            ("kept-legacy", KEPT, ClipMode.SESSION),
            ("saved-copy", UNKEPT, ClipMode.SENTENCE),
        ):
            clips.append(
                Recording(identifier, session_id, 0, mode, "test", 0), [(0, flac(PCM))]
            )

        audio = SessionAudio(path / "session-recordings")
        for session_id in (UNKEPT, KEPT):
            recording = audio.open(session_id, "fixture", "Fixture", 0)
            recording.write(PCM.astype(np.float32) / 32768)
            recording.close()

    def delete_recording(self: SessionAudio, session_id: str) -> None:
        if fail_audio and not reopening and session_id == UNKEPT:
            raise PermissionError("Synthetic temporary sharing violation")
        remove_recording(self, session_id)

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def exercise(app) -> None:
            try:
                interface = state["interface"]
                page = interface.history_page
                assert page is not None
                archive = interface.history_archive
                assert archive is not None
                if reopening:
                    assert (
                        state["desktop"].settings.value.history_keep_for
                        == KeepFor.NEVER.value
                    )
                    assert archive.get_session(UNKEPT) is None
                    assert archive.get_session(KEPT) is not None
                    assert archive.pending_audio_deletions() == ()
                    return
                assert archive.session_count() == 2
                history = interface.history
                language = Language("en")

                def caption(key: str):
                    return history(
                        CaptionUpdate(
                            CaptionId(key),
                            SourceId("video"),
                            CaptionKind.FINISHED,
                            (Clause(ORIGINAL, {}),),
                            language,
                            (language,),
                        )
                    )

                if late_caption and not fail_audio:
                    active = caption("first")
                    assert active is not None
                    assert history.recorder.flush()
                    assert archive.get_session(active.session_id) is not None
                interface.hub.show(picker=False)
                interface.hub.window.go_to("history")
                page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
                assert page.keep_question.isVisible()
                assert page.delete_existing.isVisible()
                QTest.mouseClick(page.delete_existing, Qt.MouseButton.LeftButton)
                if late_caption and not fail_audio:
                    caption("late")
                    assert history.recorder.flush()
                _wait_for(
                    lambda: (
                        page.keep_for.isEnabled()
                        and archive.get_session(UNKEPT) is None
                    ),
                    "Delete them did not finish deleting unkept sessions",
                )
                assert archive.get_session(KEPT) is not None
                if late_caption and not fail_audio:
                    assert archive.get_session(active.session_id) is None, (
                        "late caption recreated deleted session"
                    )
                assert (
                    state["desktop"].settings.value.history_keep_for
                    == KeepFor.NEVER.value
                ), "Never must take effect once row deletion commits"
                if fail_audio:
                    assert archive.pending_audio_deletions() == (UNKEPT,)
                else:
                    assert archive.pending_audio_deletions() == ()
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
        print(f"Delete unkept fixture: {failures[0]}", file=sys.stderr)
        raise failures[0]
    assert receipt["exit_code"] == 0
    clips = ClipStore(data / "audio-clips.sqlite")
    assert list(clips.playback("saved-copy")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]
    assert clips.has("kept-legacy")
    assert not clips.has("unkept-legacy")
    assert (data / "session-recordings" / KEPT).is_dir()
    assert (data / "session-recordings" / UNKEPT).exists() == (
        fail_audio and not reopening
    )


@pytest.mark.parametrize(
    "fail_audio", [False, True], ids=["immediate", "durable-restart"]
)
def test_delete_them_removes_unkept_recordings_and_retries_after_restart(
    tmp_path: Path, fail_audio: bool
) -> None:
    stages = ("first", "reopen") if fail_audio else ("first",)
    for stage in stages:
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.shell.test_delete_unkept_recordings",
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
