"""Qualify recovered Opus and legacy FLAC through Windows History playback."""

from __future__ import annotations

import json
import sqlite3
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from tests.shell import recorder
from tests.shell.probe import run_probe
from tests.shell.test_recording_retention_quit import PCM, _wait_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

RECOVERED = "2b184049-b7ab-4598-885f-5537e68fb11c"
LEGACY = "47b0e665-d9ef-4775-bbb0-c0da9d66c79b"
DAMAGED = "e51c7add-7547-4213-898e-c2d46f836a29"
EMPTY = "04b34426-84a5-48f5-85ed-e4defadcf723"
ORPHAN_KEY = "legacy-without-history"
KEEP_FOR = {
    "auto": KeepFor.FOREVER,
    "ask": KeepFor.ASK,
    "never": KeepFor.NEVER,
    "never-rejected": KeepFor.NEVER,
    "disabled": KeepFor.FOREVER,
    "unavailable": KeepFor.NEVER,
    "future-schema": KeepFor.NEVER,
    "excluded": KeepFor.FOREVER,
    "delete-audio": KeepFor.FOREVER,
}


def seed_legacy_clips(path: Path) -> None:
    clips = ClipStore(path)
    block = flac(PCM)
    for key, session, mode in [
        ("legacy-flac", LEGACY, ClipMode.SESSION),
        ("saved", RECOVERED, ClipMode.SENTENCE),
    ]:
        clips.append(Recording(key, session, 0, mode, "Legacy", 0), [(0, block)])


@pytest.fixture(scope="module")
def legacy_clips(
    tmp_path_factory: pytest.TempPathFactory, empty_clip_store: bytes
) -> bytes:
    path = tmp_path_factory.mktemp("legacy-clips") / "audio-clips.sqlite"
    path.write_bytes(empty_clip_store)
    seed_legacy_clips(path)
    return path.read_bytes()


def probe(work: Path, case: str) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    played = []
    rejected = []
    interrupted = []
    archive_before = []
    recording_before = []
    empty_before: dict[Path, bytes] = {}
    opened: list[sqlite3.Connection] = []
    connect = sqlite3.connect
    history_path = work / "data" / "history.db"
    corrupt = b'{"start_ms":'
    corrupt_archive = b"synthetic unavailable archive"
    kept_text = "A synthetic caption that survives audio deletion."

    def seed_recovery(data, *, settings=None, **kwargs) -> None:
        seed(
            data,
            settings={
                **(settings or {}),
                "history_enabled": case != "disabled",
                "history_keep_for": KEEP_FOR[case].value,
                "kept_session_notice_shown": True,
                "history_never_keep_from": ["Synthetic"] if case == "excluded" else [],
            },
            **kwargs,
        )
        now = datetime.now(UTC)
        archive = SqliteHistory(data / "history.db", rules=Retention())
        archive.add_session(
            SessionHeader(
                LEGACY,
                now.isoformat(),
                now.isoformat(),
                "other",
                "Legacy",
                "",
                "",
                "",
                True,
            )
        )
        if case in {"delete-audio", "never", "never-rejected"}:
            started = now.isoformat()
            header = SessionHeader(
                RECOVERED, started, None, "other", "Synthetic", "en", "", "", False
            )
            archive.add_lines(
                header, [SessionLine(RECOVERED, 1, started, kept_text, "")]
            )
        if case == "never-rejected":
            archive._db.execute(
                "CREATE TRIGGER synthetic_reject BEFORE DELETE ON sessions "
                f"WHEN OLD.id = '{RECOVERED}' BEGIN SELECT RAISE(ABORT, 'rejected'); END;"
            )
        archive.close()
        if case == "unavailable":
            history_path.write_bytes(corrupt_archive)
        if case == "future-schema":
            with closing(connect(history_path)) as future, future:
                future.execute("CREATE TABLE future_history_labels (display_name TEXT)")
                future.execute("INSERT INTO future_history_labels VALUES ('Synthetic')")
                future.execute("PRAGMA user_version=6")
            archive_before.append(history_path.read_bytes())
        if case == "disabled":
            ClipStore(data / "audio-clips.sqlite").append(
                Recording(
                    ORPHAN_KEY, "unindexed", 0, ClipMode.SESSION, "Legacy orphan", 0
                ),
                [(0, flac(PCM))],
            )
        audio = SessionAudio(data / "session-recordings")
        writer = audio.open(RECOVERED, "Synthetic", "Synthetic", 1250)
        writer.write(PCM.astype(np.float32) / 32768)
        writer.file.close()  # Valid audio exists, while its final sidecar was never committed.
        interrupted.append(writer.sidecar)
        empty = audio.open(EMPTY, "Synthetic", "Synthetic", 3000)
        empty.file.close()
        empty_before.update(
            (path, path.read_bytes()) for path in (empty.path, empty.sidecar)
        )
        if case == "future-schema":
            recording_before.append(writer.path.read_bytes())
            opened.clear()
        damaged = audio.root / DAMAGED
        damaged.mkdir()
        (damaged / "bad.json").write_bytes(corrupt)

    def observe_connection(database, *args, **kwargs) -> sqlite3.Connection:
        connection = connect(database, *args, **kwargs)
        if Path(database) == history_path:
            opened.append(connection)
        return connection

    def play_clip(self, chunks, _hush, finished, _fallback=None) -> None:
        played.append(list(chunks()))
        finished(True)

    def install_probe(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def start(app) -> None:
            try:
                interface = state["interface"]
                settings = state["desktop"].settings.value
                assert settings.history_enabled == (case != "disabled")
                assert settings.history_keep_for == KEEP_FOR[case].value
                assert settings.history_never_keep_from == (
                    ("Synthetic",) if case == "excluded" else ()
                )
                page = interface.history_page
                if case in {"disabled", "unavailable", "future-schema"}:
                    assert page is None
                    if case == "disabled":
                        state["desktop"].show_window()
                        interface.hub.window.go_to("settings")
                        settings_page = interface.hub.settings
                        settings_page.show_section("recording_mode")
                        clips = settings_page.audio_clips
                        assert clips.manage.isVisible()
                        clips.menu.popup(
                            clips.manage.mapToGlobal(clips.manage.rect().bottomLeft())
                        )
                        app.processEvents()
                        group = next(
                            group
                            for action in clips.menu.actions()
                            if (group := action.menu()) is not None
                            and any(
                                "Legacy orphan" in item.text()
                                for item in group.actions()
                            )
                        )
                        next(
                            item
                            for item in group.actions()
                            if "Legacy orphan" in item.text()
                        ).trigger()
                        assert played == [[(PCM.tobytes(), VAD_SAMPLE_RATE)]]
                        clips.menu.hide()

                        def confirm() -> None:
                            box = QApplication.activeModalWidget()
                            assert isinstance(box, QMessageBox)
                            assert box.text() == "Delete this session's audio?"
                            yes = box.button(QMessageBox.StandardButton.Yes)
                            assert yes is not None
                            QTest.mouseClick(yes, Qt.MouseButton.LeftButton)

                        QTimer.singleShot(0, confirm)
                        next(
                            item
                            for item in group.actions()
                            if item.text() == "Delete session audio"
                        ).trigger()
                        store = ClipStore(work / "data" / "audio-clips.sqlite")
                        _wait_for(
                            lambda: not store.has(ORPHAN_KEY),
                            "legacy clip was not deleted",
                        )
                        assert list(store.playback("legacy-flac")) == [
                            (PCM.tobytes(), VAD_SAMPLE_RATE)
                        ]
                    if case == "future-schema":
                        (connection,) = opened
                        try:
                            connection.execute("PRAGMA user_version")
                        except sqlite3.ProgrammingError as error:
                            assert "closed database" in str(error)
                        else:
                            raise AssertionError(
                                "The future archive's connection was left open"
                            )
                        renamed = history_path.with_suffix(".temporarily-renamed")
                        history_path.replace(renamed)
                        renamed.replace(history_path)
                    return
                assert page is not None
                state["desktop"].show_window()
                interface.hub.window.go_to("history")
                rows = {
                    item.data(Qt.ItemDataRole.UserRole): item
                    for index in range(page.list.count())
                    if (item := page.list.item(index)) is not None
                }

                def play(session: str) -> bytes:
                    page.list.setCurrentItem(rows[session])
                    QTest.keyClick(page.list, Qt.Key.Key_Return)
                    assert (
                        page.session is not None and page.session.playback is not None
                    )
                    QTest.mouseClick(
                        page.session.playback.play, Qt.MouseButton.LeftButton
                    )
                    (chunks,) = played
                    played.clear()
                    assert {rate for _, rate in chunks} == {VAD_SAMPLE_RATE}
                    return b"".join(pcm for pcm, _ in chunks)

                assert play(LEGACY) == PCM.tobytes()
                assert EMPTY not in rows
                if case in {"never", "excluded"}:
                    assert RECOVERED not in rows
                    assert not interface.history_archive.pending_audio_deletions()
                elif case == "never-rejected":
                    archive = interface.history_archive
                    assert RECOVERED in rows and not archive.pending_audio_deletions()
                    (line,) = archive.open_at(RECOVERED, 1)
                    assert line.original == kept_text
                    page.list.setCurrentItem(rows[RECOVERED])
                    QTest.keyClick(page.list, Qt.Key.Key_Return)
                    assert page.session is not None and page.session.playback is None
                else:
                    pcm = np.frombuffer(play(RECOVERED), dtype="<i2")
                    assert len(pcm) == len(PCM)
                    assert np.argmax(abs(np.fft.rfft(pcm))) == 110
                if case == "delete-audio":
                    assert (
                        page.session is not None and page.session.playback is not None
                    )
                    footer = page.session.playback
                    menu = page.session.more_menu()
                    delete_action = next(
                        (
                            action
                            for action in menu.actions()
                            if action.objectName() == "history.delete_audio"
                        ),
                        None,
                    )
                    assert delete_action is not None
                    responses = []

                    def respond(delete: bool) -> None:
                        box = QApplication.activeModalWidget()
                        assert isinstance(box, QMessageBox)
                        assert box.objectName() == "history.confirm_delete_audio"
                        choice = (
                            next(
                                item
                                for item in box.buttons()
                                if box.buttonRole(item)
                                is QMessageBox.ButtonRole.DestructiveRole
                            )
                            if delete
                            else box.button(QMessageBox.StandardButton.Cancel)
                        )
                        assert choice is not None
                        responses.append(delete)
                        QTest.mouseClick(choice, Qt.MouseButton.LeftButton)

                    QTimer.singleShot(0, lambda: respond(False))
                    delete_action.trigger()
                    assert responses == [False] and footer.isVisible()
                    assert interrupted[0].is_file()

                    QTimer.singleShot(0, lambda: respond(True))
                    delete_action.trigger()
                    _wait_for(footer.isHidden, "playback stayed visible after deletion")
                    assert responses == [False, True]
                    assert play(LEGACY) == PCM.tobytes()
            except (AssertionError, KeyError, RuntimeError) as error:
                rejected.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=start, **kwargs)

    with pytest.MonkeyPatch.context() as patches:
        recorder.recording_outputs(patches, persist_settings=False)
        patches.setattr(recorder, "seed_data_folder", seed_recovery)
        patches.setattr(recorder, "_install_main_wrappers", install_probe)
        patches.setattr(recorder._FakeSpeaker, "play_clip", play_clip, raising=False)
        if case == "future-schema":
            patches.setattr(sqlite3, "connect", observe_connection)
        receipt = recorder.run_scenario("normal_tray_quit", work, record_quit=False)

    if rejected:
        raise rejected[0]
    assert receipt["exit_code"] == 0
    (sidecar,) = interrupted
    if case in {"never", "excluded", "delete-audio"}:
        assert not sidecar.parent.exists()
    else:
        metadata = json.loads(sidecar.read_bytes())
        assert metadata["end_ms"] == (
            None
            if case in {"disabled", "unavailable", "future-schema", "never-rejected"}
            else 1500
        )
    if case == "unavailable":
        assert history_path.read_bytes() == corrupt_archive
    if case == "future-schema":
        assert archive_before == [history_path.read_bytes()]
        assert recording_before == [sidecar.with_suffix(".opus").read_bytes()]
        with closing(connect(history_path)) as future:
            assert future.execute("PRAGMA user_version").fetchone() == (6,)
            assert future.execute("SELECT * FROM future_history_labels").fetchall() == [
                ("Synthetic",)
            ]
    if case in {"disabled", "unavailable", "future-schema"}:
        assert {path: path.read_bytes() for path in empty_before} == empty_before
    else:
        assert not (sidecar.parent.parent / EMPTY).exists()
    damaged = sidecar.parent.parent / DAMAGED / "bad.json"
    assert damaged.read_bytes() == corrupt
    clips = ClipStore(work / "data" / "audio-clips.sqlite")
    assert list(clips.playback("saved")) == [(PCM.tobytes(), VAD_SAMPLE_RATE)]
    if case == "delete-audio":
        archive = SqliteHistory(work / "data" / "history.db", rules=Retention())
        try:
            (line,) = archive.lines_after(RECOVERED, None, limit=2)
            assert line.original == kept_text
        finally:
            archive.close()


@pytest.mark.parametrize(
    "case",
    [
        "auto",
        "ask",
        "never",
        "never-rejected",
        "excluded",
        "disabled",
        "unavailable",
        "future-schema",
        "delete-audio",
    ],
)
@pytest.mark.row(120)
def test_interrupted_audio_follows_retention_at_real_startup(
    recording_work: Path, legacy_clips: bytes, case: str
) -> None:
    (recording_work / "data" / "audio-clips.sqlite").write_bytes(legacy_clips)
    result = run_probe(__file__, recording_work, case)
    assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    probe(Path(sys.argv[1]), sys.argv[2])
