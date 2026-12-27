import re
import shutil
import sqlite3
import sys
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import Future
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event
from types import MappingProxyType
from unittest.mock import patch

import numpy as np
import pytest
from PySide6.QtCore import (
    QByteArray,
    QLocale,
    QPoint,
    Qt,
    QTime,
    QTimer,
    QTimeZone,
)
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QWidget,
)
from tests import legacy_clips
from tests.lexicon.sample import english_sample
from tests.shell import conftest as shell_fixtures
from tests.sqlite_files import MemoryDatabase
from tests.ui.fakes import MemorySettingsStore, make_app
from tests.ui_next.capture import assert_png_capture
from tests.ui_next.history_delete import confirm_delete
from tests.ui_next.history_seed import history_archive
from tests.ui_next.recorded_audio import recorded_audio

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.sources import MIC, WHOLE_SYSTEM
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.main import new_interface
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.platform import clip_store as clip_store_module
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.history_page import _AUDIO_ROLE, HistoryPage
from polyglotic_desktop.ui_next.kit.line_actions import LineActionKey
from polyglotic_desktop.ui_next.kit.toast import current_toast, hide_toast, toast_text
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.surfaces.transcript_controls import (
    TranscriptLineActions,
)
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.views.list_selection import UNDO_TOAST_SEC

empty_clip_store = shell_fixtures.empty_clip_store
shell_templates = shell_fixtures.shell_templates
shell_environment = shell_fixtures.shell_environment


def _history_shell(work, case):
    """Run the real shell offscreen with the recorder's synthetic devices."""
    from tests.shell import recorder
    from tests.shell.test_recording_retention_quit import PCM, SOURCE, _wait_for
    from tests.ui_next.test_history_live_and_recovery import _finished, _session_rows

    from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM

    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    errors = []
    reads = []
    reopen = case in ("delete", "revoke", "blocked", "retried")

    def play_clip(_speaker, read, sounding, done, fallback=None):
        # Hold the real decoder at the output device until the test consumes it.
        reads.append((read, done))

    def profile(data, *, settings=None, **kwargs):
        if reopen:
            return  # Reopen the very same synthetic profile in a new process.
        seed(
            data,
            settings={
                **(settings or {}),
                "source_chosen": True,
                "whole_system": True,
                "history_enabled": True,
                "history_keep_for": KeepFor.FOREVER.value,
                "kept_session_notice_shown": True,
                "audio_clip_notice_seen": True,
            },
            **kwargs,
        )
        if case in ("audio", "rename"):
            with closing(_archive(data)) as archive:
                archive.add_session(replace(_header(), title=""))

    def install(main_mod, log, state, *, on_exec, **kwargs):
        def exercise(app):
            try:
                built = state["interface"]
                page = built.history_page
                history = built.history
                clips = history.recording
                state["desktop"].show_window()
                hub = built.hub.window
                app.processEvents()
                assert_png_capture(hub)
                if reopen:
                    # Back reads only visible rows. Keep the control and all
                    # targets in that same read even with taller system fonts.
                    hub.resize(1100, 1050)
                hub.go_to("history")
                assert page.isVisible()
                if reopen:
                    _check_audio_deletion(page, case, reads)
                    return
                window = built.windows.windows[SOURCE]
                button = window.record_button
                if case == "audio":
                    # Keep Forever starts recording when capture starts. Stop it
                    # before the first caption, even if the window appeared first.
                    _wait_for(button.isChecked, "automatic recording did not start")
                    button.click()
                    assert not button.isChecked()
                built.transcripts.apply(_finished(WHOLE_SYSTEM, "first", "hola", "es"))
                assert history.recorder.flush()
                session = history.line_for("first").session_id

                def row():
                    return dict(_session_rows(page)).get(session, "")

                _wait_for(
                    lambda: "Live now" in row(),
                    "first caption missing from open History",
                )
                if case == "audio":
                    assert not button.isChecked()
                    assert "Recording" not in row() and "Recorded audio" not in row()
                    button.click()
                    clips.frame(SOURCE, clips.clock(), PCM.astype(np.float32) / 32768)
                    clips.drain()
                    _wait_for(lambda: "Recording" in row(), "no active recording label")
                    assert "Recorded audio" not in row()
                    _assert_audio_mark(page, session, "Recording")
                    silent = dict(_session_rows(page))["one"]
                    assert "Recording" not in silent and "Recorded audio" not in silent
                    assert_png_capture(hub)
                    button.click()
                    clips.drain()
                    _wait_for(
                        lambda: "Recorded audio" in row(), "no recorded audio label"
                    )
                    assert "Recording" not in row()
                    _assert_audio_mark(page, session, "Recorded audio")
                    assert dict(_session_rows(page))["one"] == silent
                    assert_png_capture(hub)
                elif case == "rename":
                    assert "Untitled" in dict(_session_rows(page))["one"]
                    page.rename_session(session)
                    editor = page.list.findChild(QLineEdit)
                    editor.setText("Evening practice")
                    QTest.keyClick(editor, Qt.Key.Key_Return)
                    _wait_for(lambda: "Evening practice" in row(), "rename missing")
                    built.transcripts.apply(
                        _finished(WHOLE_SYSTEM, "second", "dos", "es")
                    )
                else:
                    assert len(_session_rows(page)) == 1
                window.controls["stop"].trigger()
                _wait_for(
                    lambda: not history.has_open_session(session),
                    "window did not end session",
                )
                assert history.recorder.flush()
                _wait_for(
                    lambda: bool(row()) and "Live now" not in row(),
                    "ended row missing or still live",
                )
                assert page.isVisible() or (
                    page.session is not None and page.session.isVisible()
                )
                if case == "live":
                    assert len(_session_rows(page)) == 1
                if case == "audio":
                    assert "Recorded audio" in row() and "Recording" not in row()
                    assert_png_capture(hub)
            except Exception as error:  # noqa: BLE001 - propagate out of the Qt callback
                errors.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patches:
        # Stopping the audio session deselects whole-system capture. Persist that
        # choice so reopening History does not start a new recording on each retry.
        recorder.recording_outputs(patches, persist_settings=case == "audio")
        patches.setattr(recorder, "seed_data_folder", profile)
        patches.setattr(recorder, "_install_main_wrappers", install)
        if case in ("live", "rename"):
            # These journeys only consume the transcript.
            recorder.memory_capture(patches)
        if reopen:
            patches.setattr(
                recorder._FakeSpeaker, "play_clip", play_clip, raising=False
            )
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if errors:
        import traceback

        traceback.print_exception(errors[0])
        raise errors[0]
    assert receipt["exit_code"] == 0


def _run_history_shell(tmp_path, case, environment, *, schema=None):
    import os
    import subprocess
    import sys

    # The shell opens a real writer and reader. Seed only fresh profiles so
    # every restart sees exactly what the previous process left on disk.
    if schema is not None:
        data = tmp_path / "data"
        data.mkdir()
        (data / "history.db").write_bytes(schema)
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            (
                "from pathlib import Path\n"
                "from tests.ui_next.test_history_page import _history_shell\n"
                f"_history_shell(Path({str(tmp_path)!r}), {case!r})"
            ),
        ],
        env=dict(os.environ, **environment, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=70,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_live_history_first_line_and_close(
    tmp_path, _history_schema, shell_environment
):
    _run_history_shell(tmp_path, "live", shell_environment, schema=_history_schema)


@pytest.fixture(scope="module")
def recorded_history(
    tmp_path_factory: pytest.TempPathFactory,
    _history_schema: bytes,
    shell_environment: dict[str, str],
) -> Path:
    # The shell checks the live marks while recording. Wait for a clean exit
    # before sharing the resulting Opus files and their matching History IDs.
    work = tmp_path_factory.mktemp("recorded-history")
    _run_history_shell(work, "audio", shell_environment, schema=_history_schema)
    return work


def test_history_audio_marks(recorded_history):
    assert list((recorded_history / "data" / "session-recordings").glob("*/*.opus"))


def _assert_audio_mark(page, sid, expected):
    from tests.ui_next.test_archive_presentation import _history_item

    item = _history_item(page.list, sid)
    visible = item.data(_AUDIO_ROLE) or ""
    assert visible == expected, (sid, visible, expected)
    for label in ("Recording", "Recorded audio"):
        assert (label in item.text()) == (label == expected)


def _delete_audio(session):
    def confirm():
        box = QApplication.activeModalWidget()
        assert isinstance(box, QMessageBox)
        assert box.objectName() == "history.confirm_delete_audio"
        next(
            button
            for button in box.buttons()
            if box.buttonRole(button) == QMessageBox.ButtonRole.DestructiveRole
        ).click()

    def choose():
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        menu.close()
        action = next(a for a in menu.actions() if "Delete audio" in a.text())
        QTimer.singleShot(0, confirm)
        action.trigger()

    QTimer.singleShot(0, choose)
    session.more_button.click()


def _consume_audio(reads):
    total = 0
    while reads:
        read, done = reads.pop(0)
        total += sum(len(block) for block, _ in read())
        done(True)
    QApplication.processEvents()
    return total


def _revoke_open_audio(page, session, sid, reads):
    from tests.shell.test_recording_retention_quit import _wait_for
    from tests.ui_next.test_words import settle

    player = session.playback
    hide_toast()
    if sid == "control":
        # A refused request must leave the original recording usable.
        page.archive._db.execute(
            "CREATE TEMP TRIGGER refuse BEFORE INSERT ON pending_audio_deletions "
            "WHEN NEW.session_id='control' BEGIN SELECT RAISE(ABORT, 'refused'); END"
        )
        _delete_audio(session)
        _wait_for(
            lambda: player.isEnabled() and "Could not delete the audio" in toast_text(),
            "no refusal feedback",
        )
        assert not page.archive.audio_deletion_pending(sid)
        assert session.playback is player
        _assert_audio_mark(page, sid, "Recorded audio")
        player.play.click()
        assert _consume_audio(reads) > 0
        return

    if sid != "legacy":
        player.play.click()
        assert _consume_audio(reads) > 0
        player.play.click()
        assert len(reads) == 1  # Output device has another read outstanding.
    _delete_audio(session)
    assert page.archive.audio_deletion_pending(sid)
    detached = session.playback is None
    if detached:
        _assert_audio_mark(page, sid, "")
    _wait_for(lambda: "Could not delete the audio" in toast_text(), "no retry feedback")
    player.play.click()
    assert _consume_audio(reads) == 0, sid
    settle()
    assert detached and session.playback is None
    assert not player.isVisible() and not player.play.isEnabled()
    _assert_audio_mark(page, sid, "")


def _back_with_pending_read(page, session):
    """Delay delivery of the recorder's real answer to the refresh on Back."""
    from tests.shell.test_recording_retention_quit import _wait_for

    read = page.read_audio
    reply = Future()
    assert reply.set_running_or_notify_cancel()
    submitted = []

    def hold(ids):
        submitted.append(read(ids))
        return reply

    with patch.object(page, "read_audio", hold):
        QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)
        _wait_for(lambda: submitted, "no read on Back")
    return reply, submitted[-1].result(timeout=5)


def _check_audio_deletion(page, case, reads):
    from tests.shell.test_recording_retention_quit import _wait_for
    from tests.ui_next.test_archive_presentation import _history_item, _open_history_row
    from tests.ui_next.test_words import settle

    archive = page.archive
    ids = {h.id for h in archive.list_sessions()}
    (opus,) = ids - {"one", "legacy", "cached", "control"}
    # The control is in the same viewport read, so an absent mark cannot
    # pass just because the recorder has not answered yet.
    _wait_for(
        lambda: "Recorded audio" in _history_item(page.list, "control").text(),
        "missing playable control",
    )
    assert all(
        page.list.viewport()
        .rect()
        .contains(page.list.visualItemRect(_history_item(page.list, sid)).center())
        for sid in ids
    )
    assert archive.audio_deletion_pending("legacy") == (case == "blocked")
    targets = ["legacy", "cached", opus] if "cached" in ids else [opus, "legacy"]
    pending = None
    for sid in ["control", *targets]:
        text = "hola" if sid == opus else sid
        playable = sid == "control" or case in ("delete", "revoke")
        _assert_audio_mark(page, sid, "Recorded audio" if playable else "")
        session, _, _ = _open_history_row(page, sid)
        assert (session.playback is not None) == playable
        assert text in session.transcript.item(0).text()
        if case == "revoke":
            _revoke_open_audio(page, session, sid, reads)
            if sid != "control":
                assert pending is not None
                reply, result = pending
                assert sid in result[1]
                reply.set_result(result)
                settle()
                assert session.playback is None and not reads
                _assert_audio_mark(page, sid, "")
                _assert_audio_mark(page, "control", "Recorded audio")
        elif sid == "control":
            session.playback.play.click()
            assert _consume_audio(reads) > 0
        elif case == "delete":
            _delete_audio(session)
            _wait_for(
                lambda session=session: session.playback is None,
                "audio deletion did not finish",
            )
            assert archive.audio_deletion_pending(sid)
        if case == "revoke" and sid != targets[-1]:
            pending = _back_with_pending_read(page, session)
        else:
            QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)
        assert page.session is None
        if case in ("delete", "revoke") and sid != "control":
            _wait_for(
                lambda sid=sid: (
                    "Recorded audio" not in _history_item(page.list, sid).text()
                ),
                "deleted audio mark still shown",
            )
            _assert_audio_mark(page, sid, "")
    if case == "revoke":
        session, _, _ = _open_history_row(page, "control")
        session.playback.play.click()
        assert _consume_audio(reads) > 0
        QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)


def _add_legacy_audio(
    archive: SqliteHistory, store: ClipStore, sid: str, offset: int, block: bytes
) -> None:
    stamp = (
        datetime(2026, 11, 29, 12, tzinfo=UTC) + timedelta(hours=offset)
    ).isoformat()
    header = replace(_header(), id=sid, started_at=stamp, ended_at=stamp, title=sid)
    archive.add_lines(header, [SessionLine(sid, 1, stamp, sid, "")])
    store.append(Recording(sid, sid, 1, ClipMode.SESSION, "Legacy", 0), [(0, block)])


@contextmanager
def _seed_clips(path: Path, empty: bytes) -> Iterator[ClipStore]:
    # ClipStore opens a connection per operation. Build the fixture in a shared
    # in-memory database, then reopen its complete image through ordinary SQLite.
    database = MemoryDatabase()
    with closing(database.connect()) as db, pytest.MonkeyPatch.context() as patch:
        database.seed(empty)
        sqlite = database.sqlite_for(path)
        patch.setattr(clip_store_module, "sqlite3", sqlite)
        patch.setattr(legacy_clips, "sqlite3", sqlite)
        yield ClipStore(path)
        path.write_bytes(db.serialize())


def test_history_audio_pending_deletion(
    tmp_path, recorded_history, empty_clip_store, shell_environment
):
    _audio_deletion_journey(
        tmp_path, recorded_history, empty_clip_store, "delete", shell_environment
    )


def test_history_pending_delete_revokes_open_player(
    tmp_path, recorded_history, empty_clip_store, shell_environment
):
    _audio_deletion_journey(
        tmp_path, recorded_history, empty_clip_store, "revoke", shell_environment
    )


def _audio_deletion_journey(
    tmp_path: Path,
    recorded_history: Path,
    empty_clip_store: bytes,
    case: str,
    environment: dict[str, str],
) -> None:
    from tests.shell.test_recording_retention_quit import PCM

    # Each journey needs the original recording and its stopped capture settings.
    # Only the private copy undergoes deletion, a blocked restart and recovery.
    data = tmp_path / "data"
    shutil.copytree(
        recorded_history / "data", data, ignore=shutil.ignore_patterns("logs")
    )
    path = data / "audio-clips.sqlite"
    block = flac(PCM)
    with (
        closing(_archive(data)) as archive,
        _seed_clips(path, empty_clip_store) as seed,
    ):
        (opus,) = [h.id for h in archive.list_sessions() if h.id != "one"]
        _add_legacy_audio(archive, seed, "legacy", 1, block)
        _add_legacy_audio(archive, seed, "control", 2, block)
        if case == "revoke":
            seed.append(
                Recording("fallback", opus, 1, ClipMode.SESSION, "Legacy", 0),
                [(0, block)],
            )
            _add_legacy_audio(archive, seed, "cached", 3, block)
        with closing(seed._open()) as db, db:
            db.execute(
                "CREATE TRIGGER deny_delete BEFORE DELETE ON recordings WHEN OLD.session!='control' "
                "BEGIN SELECT RAISE(ABORT, 'blocked write'); END"
            )
    store = ClipStore(path)
    folder = data / "session-recordings" / opus
    assert list(folder.glob("*.opus"))
    _run_history_shell(tmp_path, case, environment)
    assert bool(list(folder.glob("*.opus"))) == (case == "revoke")
    _run_history_shell(tmp_path, "blocked", environment)
    blocked = {"legacy", "cached", opus} if case == "revoke" else {"legacy"}
    with closing(_archive(data)) as archive:
        assert set(archive.pending_audio_deletions()) == blocked
    assert all(store.session_audio(sid) is not None for sid in blocked)
    assert bool(list(folder.glob("*.opus"))) == (case == "revoke")
    with closing(sqlite3.connect(store.path)) as db:
        db.execute("DROP TRIGGER deny_delete")
        db.commit()
    _run_history_shell(tmp_path, "retried", environment)
    with closing(_archive(data)) as archive:
        assert not archive.pending_audio_deletions()
    assert not list(folder.glob("*.opus"))
    assert all(store.session_audio(sid) is None for sid in blocked)
    assert store.session_audio("control") is not None


def test_history_rename_survives_close(tmp_path, _history_schema, shell_environment):
    _run_history_shell(tmp_path, "rename", shell_environment, schema=_history_schema)
    with closing(_archive(tmp_path / "data")) as archive:
        assert archive.get_session("one").title == ""
        assert [h.title for h in archive.list_sessions() if h.id != "one"] == [
            "Evening practice"
        ]


@contextmanager
def _live_history(target: Path | str, *, two_apps=False):
    from tests.ui.test_main_wiring import ChangingAppList, FakePipeline
    from tests.ui.test_sample import sources_with_sample

    from polyglotic_desktop.main import wire_history
    from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.settings import AppSettings

    store = MemorySettingsStore(
        {"history_enabled": True, "kept_session_notice_shown": True}
    )
    apps = (
        ChangingAppList(
            PlayingApp(40, "player.exe", True, SourceCategory.VIDEO),
            PlayingApp(41, "Discord.exe", True, SourceCategory.CALL, "Discord"),
        )
        if two_apps
        else ChangingAppList()
    )
    with (
        closing(DesktopApp(store, None, apps)) as desktop,
        closing(
            new_interface(
                desktop,
                store,
                None,
                per_app=True,
                archive_path=target
                if isinstance(target, str)
                else target / "history.db",
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        sources = sources_with_sample(FakePipeline(), apps)
        if two_apps:
            sources.follow(
                AppSettings(whole_system=False, apps=("player.exe", "Discord.exe"))
            )
        else:
            sources.follow(AppSettings(whole_system=True, caption_mic=True))
        assert built.history is not None and built.history_archive is not None
        wire_history(built.history, sources, desktop)
        built.hub.window.go_to("history")
        built.hub.show(picker=False)
        yield (built, sources) if two_apps else built


@contextmanager
def _numbered_history(tmp_path):
    from tests.shell.test_recording_retention_quit import _wait_for
    from tests.ui_next.test_history_live_and_recovery import _finished, _session_rows

    with _live_history(tmp_path, two_apps=True) as (built, sources):
        page = built.history_page
        archive = built.history_archive
        primary = sources.app_id("player.exe")
        secondary = sources.app_id("Discord.exe")

        def listen(key, *inputs, wait_live=False):
            mapped = [primary if s == WHOLE_SYSTEM else secondary for s in inputs]
            for source in mapped:
                built.transcripts.apply(
                    _finished(source, key + str(source), "hola", "es")
                )
            if wait_live:
                _wait_for(
                    lambda: any("Live now" in row for _, row in _session_rows(page)),
                    "live save missing while reading an older session",
                )
            if len(mapped) > 1:
                # Let both sources overlap in real time before closing the group.
                _wait_for(
                    lambda: any(
                        "Live now" in row and "Discord" in row
                        for _, row in _session_rows(page)
                    ),
                    "live second source missing from History",
                )
            ended = built.history.finish_session()
            ended.complete.result(timeout=5)
            headers = [archive.get_session(sid) for sid in ended.session_ids]
            _wait_for(
                lambda: any(
                    sid in ended.session_ids and "Live now" not in row
                    for sid, row in _session_rows(page)
                ),
                "new group missing from History",
            )
            return headers

        yield page, archive, listen


@pytest.mark.parametrize("committed", [0, 1, 2], ids=["before", "between", "after"])
def test_history_group_end_after_first_commit(
    qapp, memory_database: MemoryDatabase, committed
):
    from tests.ui_next.test_archive_presentation import _open_history_row
    from tests.ui_next.test_history_live_and_recovery import _finished, _session_rows
    from tests.ui_next.test_words import settle

    def check_group(page):
        ((sid, text),) = _session_rows(page)
        assert "Live now" not in text
        session, _, _ = _open_history_row(page, sid)
        transcript = session.transcript
        assert transcript.count() == 2
        assert "primero" in transcript.item(0).text()
        assert "segundo" in transcript.item(1).text()
        QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)

    # Pause only the writer at the SQLite boundary. The same two queued
    # first-line signals reach the real History slot on all three schedules.
    paused, resume = Event(), Event()
    end = SqliteHistory.end_session
    commits: list[str] = []

    def gated_end(store, session_id, ended_at):
        if len(commits) == committed:
            paused.set()
            assert resume.wait(10)
        end(store, session_id, ended_at)
        commits.append(session_id)

    with _live_history(memory_database.uri, two_apps=True) as (built, sources):
        settle()
        history = built.history
        first_src = sources.app_id("player.exe")
        second_src = sources.app_id("Discord.exe")
        for source, word in ((first_src, "primero"), (second_src, "segundo")):
            built.transcripts.apply(_finished(source, word, word, "es"))
            assert history.recorder.flush()
            # Give even a coarse wall clock distinct, overlapping intervals
            # without delivering Qt events. The Events below order the commits.
            time.sleep(0.04)
        with patch.object(SqliteHistory, "end_session", gated_end):
            ended = history.finish_session()
            try:
                if committed < 2:
                    assert paused.wait(5)
                else:
                    ended.complete.result(5)
                    assert history.recorder.flush()
                settle()
                disk = built.history_archive.list_sessions()
                assert len(disk) == 2
                assert sum(h.ended_at is not None for h in disk) == committed
                assert _session_rows(built.history_page)
            finally:
                resume.set()
            ended.complete.result(5)
            assert history.recorder.flush()
        assert tuple(commits) == ended.session_ids
        settle()
        check_group(built.history_page)
    with _live_history(memory_database.uri) as restarted:
        settle()
        check_group(restarted.history_page)


_BACK_SIZES = (37, 1000, 1010)


@pytest.fixture(scope="module")
def _back_archives() -> Mapping[int, bytes]:
    # Both event orders start at the same pagination boundaries. Snapshot
    # each prefix in memory so no setup connection writes a journal.
    images = {}
    start = datetime(2026, 11, 20, tzinfo=UTC)
    with closing(history_archive()) as archive:
        for i in range(max(_BACK_SIZES)):
            at = (start + timedelta(minutes=i)).isoformat()
            sid = f"row-{i}"
            header = replace(_header(), id=sid, title=sid, started_at=at, ended_at=at)
            archive.add_lines(header, [SessionLine(sid, 1, at, f"lesson {i}", "")])
            if i + 1 in _BACK_SIZES:
                # The recorder also indexes idle backlog. Finish the old lessons
                # here so indexing them cannot delay the live save under test.
                while archive.index_search_chunk():
                    pass
                images[i + 1] = archive._db.serialize()
    return MappingProxyType(images)


@pytest.fixture
def back_history_dir(
    memory_database: MemoryDatabase, size: int, _back_archives: Mapping[int, bytes]
) -> str:
    # Each live writer and the subsequent restart share only this case's memdb.
    memory_database.seed(_back_archives[size])
    return memory_database.uri


@pytest.mark.parametrize("size", _BACK_SIZES)
def test_history_back_after_live_save(qapp, back_history_dir, size):
    # At exactly one batch the new insert displaces its last member.
    _back_after_save(back_history_dir, size, 0 if size == 1000 else 2, wait_live=True)


@pytest.mark.parametrize("size", _BACK_SIZES)
def test_history_back_preserves_offset_after_layout(qapp, back_history_dir, size):
    # Queue the end before processing the first save, then drain list layout on Back.
    _back_after_save(back_history_dir, size, 2, wait_live=False)


def _back_after_save(tmp_path, size, target, *, wait_live):
    from tests.ui_next.test_archive_presentation import _history_item, _open_history_row
    from tests.ui_next.test_history_live_and_recovery import _session_rows
    from tests.ui_next.test_words import settle

    sid = f"row-{target}"
    with _numbered_history(tmp_path) as (page, archive, listen):
        settle()
        listing = page.list
        bar = listing.verticalScrollBar()
        assert len(_session_rows(page)) == min(size, 1000)
        if size > 1000:
            bar.setValue(bar.maximum())
            settle()
            assert len(_session_rows(page)) == size
        bar.setValue(bar.maximum())
        settle()
        session, _, offset = _open_history_row(page, sid)
        assert offset == bar.maximum() > 0
        (new,) = listen("new", WHOLE_SYSTEM, wait_live=wait_live)
        settle()
        QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)
        settle()
        if not wait_live:
            listing.doItemsLayout()
            QApplication.sendPostedEvents()
            QApplication.processEvents()
        assert page.session is None and archive.get_session(sid) is not None
        assert listing.currentItem().data(Qt.ItemDataRole.UserRole) == sid
        current = _history_item(listing, sid)
        assert listing.currentItem() is current and current.isSelected()
        assert page.window().focusWidget() is listing
        rect = listing.visualItemRect(current)
        assert listing.viewport().rect().contains(rect.center())
        if target == 0:
            # The displaced last row must stay at the bottom as the range grows.
            assert bar.value() == bar.maximum() > offset
        else:
            assert bar.value() == offset
        assert "Live now" not in _history_item(listing, new.id).text()
        QTest.keyClick(listing, Qt.Key.Key_Return)
        settle()
        assert page.session.header.id == sid
        assert f"lesson {target}" in page.session.transcript.item(0).text()
        QTest.mouseClick(page.session.back, Qt.MouseButton.LeftButton)

    with _numbered_history(tmp_path) as (page, _, _):
        assert len(_session_rows(page)) == min(size + 1, 1000)
        session, _, _ = _open_history_row(page, new.id)
        assert "hola" in session.transcript.item(0).text()
        QTest.mouseClick(session.back, Qt.MouseButton.LeftButton)


def _rename_history_row(page, session, title):
    page.rename_session(session.id)
    editor = page.list.findChild(QLineEdit)
    assert editor is not None
    editor.setText(title)
    QTest.keyClick(editor, Qt.Key.Key_Return)
    QTest.qWait(1)
    assert page.archive.get_session(session.id).title == title


def _delete_history_row(page, *sessions, undo=False, expire=False):
    confirm_delete()
    ids = {s.id for s in sessions}
    row = next(
        i
        for i in range(page.list.count())
        if page.list.item(i).data(Qt.ItemDataRole.UserRole) in ids
    )
    page.list.setCurrentRow(row)
    page.delete_current()
    assert all(page.archive.get_session(sid) is None for sid in ids)
    toast = current_toast()
    assert toast is not None
    if undo:
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert all(page.archive.get_session(sid) is not None for sid in ids)
    elif expire:
        cutoff = time.monotonic() + UNDO_TOAST_SEC.value + 3.0
        while current_toast() is not None:
            assert time.monotonic() < cutoff, "Undo did not expire"
            QTest.qWait(10)
    else:
        toast.dismiss()


_SYSTEM = pc_or_mac("Everything the PC plays", "Everything the Mac plays")


@pytest.fixture
def history_dir(tmp_path: Path, _history_schema: bytes) -> Path:
    # The writer, competing connections and restarts need the same real file.
    # Each case starts with its own copy of the closed, empty schema.
    (tmp_path / "history.db").write_bytes(_history_schema)
    return tmp_path


def test_history_source_number_after_delete(qapp, memory_database: MemoryDatabase):
    with _numbered_history(memory_database.uri) as (page, archive, listen):
        (first,) = listen("first", WHOLE_SYSTEM)
        (other,) = listen("other", MIC)
        (highest,) = listen("last", WHOLE_SYSTEM)
        assert [first.title, other.title, highest.title] == [
            "player 1",
            "Discord 1",
            "player 2",
        ]
        _delete_history_row(page, highest)
        _rename_history_row(page, first, "Practice")
        _delete_history_row(page, first, undo=True)
        assert archive.get_session(first.id).title == "Practice"

    with _numbered_history(memory_database.uri) as (_, archive, listen):
        assert archive.get_session(first.id).title == "Practice"
        group = listen("both", WHOLE_SYSTEM, MIC)
        assert [h.title for h in group] == ["player 2", "player 2"]
        (next_other,) = listen("mic", MIC)
        assert next_other.title == "Discord 2"


def test_history_surviving_numbers(qapp, memory_database: MemoryDatabase):
    with _numbered_history(memory_database.uri) as (page, _, listen):
        (other,) = listen("other", MIC)
        (first,) = listen("first", WHOLE_SYSTEM)
        (second,) = listen("second", WHOLE_SYSTEM)
        (third,) = listen("third", WHOLE_SYSTEM)
        assert [first.title, second.title, third.title] == [
            "player 1",
            "player 2",
            "player 3",
        ]
        _delete_history_row(page, second)

    with _numbered_history(memory_database.uri) as (page, _, listen):
        (fourth,) = listen("fourth", WHOLE_SYSTEM)
        assert fourth.title == "player 4"
        _delete_history_row(page, first)
        _delete_history_row(page, third)
        _delete_history_row(page, fourth, expire=True)

    with closing(memory_database.connect()) as db:
        assert db.execute("SELECT id FROM sessions").fetchall() == [(other.id,)]
        assert db.execute("SELECT * FROM session_title_numbers").fetchall() == [
            (other.id, 1)
        ]

    with _numbered_history(memory_database.uri) as (_, _, listen):
        (reset,) = listen("reset", WHOLE_SYSTEM)
        (next_other,) = listen("mic", MIC)
        assert [reset.title, next_other.title] == ["player 1", "Discord 2"]


def test_history_renamed_highest_group_survives_undo(
    qapp, memory_database: MemoryDatabase
):
    with _numbered_history(memory_database.uri) as (page, _, listen):
        (first,) = listen("one", WHOLE_SYSTEM)
        assert first.title == "player 1"
        group = listen("both", WHOLE_SYSTEM, MIC)
        assert [h.title for h in group] == ["player 2", "player 2"]
        _rename_history_row(page, group[0], "Lesson 94")
        assert all(page.archive.get_session(h.id).title == "Lesson 94" for h in group)
        _delete_history_row(page, *group, undo=True)

    with _numbered_history(memory_database.uri) as (_, archive, listen):
        assert [archive.get_session(h.id).title for h in group] == [
            "Lesson 94",
            "Lesson 94",
        ]
        (third,) = listen("third", WHOLE_SYSTEM)
        (other,) = listen("mic", MIC)
        assert [third.title, other.title] == ["player 3", "Discord 1"]


@pytest.fixture
def archive():
    """Page interactions need one connection. Reopen and size tests use files."""
    with closing(history_archive()) as history:
        yield history


def _archive(tmp_path):
    return history_archive(tmp_path / "history.db")


def _header(*, keep=True):
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    return SessionHeader(
        "one",
        start.isoformat(),
        (start + timedelta(minutes=4)).isoformat(),
        "video",
        "player",
        "es,en",
        "Lesson",
        "a useful note",
        keep,
        "greeting",
    )


def test_unedited_search_hit_is_not_labelled_as_heard(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola", "hello")]
    )
    page = HistoryPage(archive)
    page.search.setText("hola")
    assert not page.search_match.isVisibleTo(page)


def test_not_kept_session_has_no_transcript(qapp, archive):
    header = _header(keep=False)
    archive.add_session(header)
    page = SessionPage(archive, header)
    assert page.transcript.count() == 0
    assert page.status.text() == "This session wasn't kept"


def test_history_gate_controls_sidebar_and_page(qapp, archive):
    off = MainWindow(QAction("Quit"))
    off.add_history_page(HistoryPage(archive), history_kept=False)
    assert "history" not in off.pages and "history" not in off.nav_buttons
    on = MainWindow(QAction("Quit"))
    on.add_history_page(HistoryPage(archive), history_kept=True)
    assert "history" in on.pages and "history" not in on.nav_buttons


@pytest.mark.row(114, 116)
@pytest.mark.parametrize("aligned", [False, True], ids=["legacy", "late-start"])
def test_reopened_session_plays_and_seeks_across_a_gap(
    qapp, empty_clip_store, history_file, monkeypatch, aligned
):
    """Reopen both files to check the saved History clock against legacy FLAC."""
    from collections.abc import Callable

    from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice

    class Speaker:
        load: LocalPlayback
        ended: Ended

        def play_clip(
            self,
            load: LocalPlayback,
            sounding: Sounding,
            ended: Ended,
            fallback: tuple[str, Voice] | None = None,
        ) -> None:
            self.load, self.ended = load, ended

    rate = VAD_SAMPLE_RATE
    path = history_file.with_name("clips.sqlite")
    with _seed_clips(path, empty_clip_store) as clip_store:
        legacy_clips.seed_legacy_session(
            clip_store,
            Recording("legacy", "one", 1, ClipMode.SESSION, "Video", 0),
            [
                (100 * rate, flac(np.full(rate, 8192, dtype=np.int16))),
                (110 * rate, flac(np.full(rate, -8192, dtype=np.int16))),
            ],
            origin=98 * rate if aligned else None,
        )
        clip_store.append(
            Recording("saved", "text", 1, ClipMode.SENTENCE, "Video", 0),
            [(100 * rate, flac(np.ones(rate, dtype=np.int16)))],
        )

    archive = history_archive(history_file)
    header = _header()
    text_only = replace(
        header, id="text", title="Text only", started_at=header.ended_at, ended_at=None
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "one", 1, header.started_at, "hola", "hello", start_ms=2000, end_ms=3000
            ),
            SessionLine(
                "one",
                2,
                header.started_at,
                "sin audio",
                "no audio",
                start_ms=5000,
                end_ms=6000,
            ),
            SessionLine(
                "one",
                3,
                header.started_at,
                "adiós",
                "goodbye",
                start_ms=12000,
                end_ms=13000,
            ),
        ],
    )
    archive.add_lines(
        text_only, [SessionLine("text", 1, header.started_at, "hola", "hello")]
    )
    archive.close()

    archive = history_archive(history_file)
    store = ClipStore(path)
    speaker = Speaker()
    page = HistoryPage(archive)
    hush: Callable[[float, float], None] = lambda start, duration: None

    def playback_for(session_id: str) -> SessionPlayback | None:
        audio = store.session_audio(session_id)
        return SessionPlayback(audio, speaker, hush) if audio else None

    page.playback_for = playback_for
    # Put the second recorded line beyond the first viewport without a large fixture.
    monkeypatch.setattr(SessionPage, "WINDOW_LINES", 2)
    offset = 2000 if aligned else 0
    playing_role = Qt.ItemDataRole.UserRole + 2
    try:
        assert page.open_session("one")
        session = page.session
        assert session is not None
        player = session.playback
        assert player is not None
        assert player.timeline.maximum() == 11_000 + offset
        assert [player.elapsed.text(), player.duration_label.text()] == [
            "0:00",
            "0:13" if aligned else "0:11",
        ]
        assert player.space_hint.text() == "Space"
        assert player.timeline.has_gaps
        if not aligned:
            # Even an overlapping interval cannot identify a sentence without a shared clock.
            assert not player.seek_line(0, 1000)
        player.play.click()
        first = speaker.load()
        old_ended = speaker.ended
        pcm, sample_rate = next(first)
        assert sample_rate == rate
        assert np.all(np.frombuffer(pcm, dtype="<i2") == 8192)
        assert bool(session.transcript.item(0).data(playing_role)) == aligned

        player.timeline.setValue(5000 + offset)
        old_ended(False)
        assert player.play.text() == "Pause"
        assert next(first, None) is None
        second = speaker.load()
        pcm, _ = next(second)
        assert player.timeline.value() == 10_000 + offset
        assert np.all(np.frombuffer(pcm, dtype="<i2") == -8192)
        if aligned:
            last = session.transcript.item(session.transcript.count() - 1)
            assert last.data(Qt.ItemDataRole.UserRole) == 3
            assert last.data(playing_role)
            assert [player.speed.itemText(i) for i in range(player.speed.count())] == [
                "0.5×",
                "0.75×",
                "1×",
                "1.25×",
                "1.5×",
                "2×",
            ]
            player.speed.setCurrentIndex(player.speed.findData(2.0))
            faster = speaker.load()
            assert next(second, None) is None
            assert sum(len(pcm) for pcm, _ in faster) == rate
            assert player.timeline.value() == 13000
            player.play.click()
            assert not last.data(playing_role)
            session.transcript.setCurrentItem(last)
            QTest.keyClick(session.transcript, Qt.Key.Key_E)
            session.editor_original.setText("hasta luego")
            session.save_edit.click()
            player.timeline.setValue(2000)
            for number, expected, button in (
                (2, 2000, "Play"),
                (1, 2000, "Pause"),
                (3, 12000, "Pause"),
            ):
                assert session.open_at_line(number)
                item = session.transcript.currentItem()
                QTest.mouseClick(
                    session.transcript.viewport(),
                    Qt.MouseButton.LeftButton,
                    pos=session.transcript.visualItemRect(item).center(),
                )
                assert player.timeline.value() == expected
                assert player.play.text() == button

        assert page.open_session("text")
        assert next(second, None) is None
        assert page.session is not None and page.session.playback is None
        assert store.has("saved")
    finally:
        page.close()
        archive.close()


@pytest.mark.parametrize(("window_lines", "jump_to"), [(12, 12), (1_000, 850)])
def test_playback_follow_keeps_the_playing_row_at_a_page_edge(
    qapp, archive, monkeypatch, window_lines, jump_to
):
    monkeypatch.setattr(SessionPage, "WINDOW_LINES", window_lines)
    header = _header()
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                number,
                header.started_at,
                f"caption {number}",
                "translation",
                start_ms=(number - 1) * 1000,
                end_ms=number * 1000,
            )
            for number in range(1, window_lines + 14)
        ],
    )
    page = SessionPage(archive, header)
    page.resize(480, 420)
    page.show()
    qapp.processEvents()
    try:
        assert page.transcript.verticalScrollBar().maximum() > 0
        for number in (jump_to, window_lines + 1):
            page._playback.follow(number * 1000 - 500)
            qapp.processEvents()
            playing = [
                item
                for row in range(page.transcript.count())
                if (item := page.transcript.item(row)).data(
                    Qt.ItemDataRole.UserRole + 2
                )
            ]
            assert [item.data(Qt.ItemDataRole.UserRole) for item in playing] == [number]
            assert (
                page.transcript.viewport()
                .rect()
                .intersects(page.transcript.visualItemRect(playing[0]))
            )
    finally:
        page.close()


def test_a_narrow_transcript_wraps_both_languages(qapp, archive):
    header = _header()
    archive.add_lines(
        header,
        [
            SessionLine(header.id, 1, header.started_at, "Hola.", "Hello."),
            SessionLine(
                header.id,
                2,
                header.started_at,
                "Cada país tiene leyes diferentes. " * 5,
                "Every country has different laws. " * 5,
            ),
        ],
    )
    page = SessionPage(archive, header)
    page.resize(480, 420)
    page.show()
    qapp.processEvents()
    try:
        lines = page.transcript
        short, long = (lines.visualItemRect(lines.item(row)) for row in range(2))
        assert long.height() > short.height() * 2
        assert all(
            bar.orientation() != Qt.Orientation.Horizontal or not bar.maximum()
            for bar in lines.findChildren(QScrollBar)
        )
        page.resize(950, 420)
        qapp.processEvents()
        assert lines.visualItemRect(lines.item(1)).height() < long.height()
    finally:
        page.close()


def test_save_as_exports_the_whole_kept_transcript_with_edits(
    qapp, tmp_path, archive, monkeypatch
):
    monkeypatch.setattr(SessionPage, "WINDOW_LINES", 2)
    header = _header()
    archive.add_lines(
        header,
        [
            SessionLine(header.id, number, header.started_at, original, translated)
            for number, (original, translated) in enumerate(
                (("hola", "hello"), ("uno", "one"), ("adiós", "bye"))
            )
        ],
    )
    archive.edit_line(header.id, 2, "hasta luego", "see you", header.started_at)
    target = tmp_path / "transcript.txt"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args: (str(target), "*.txt")
    )
    page = HistoryPage(archive)
    try:
        assert page.open_session(header.id)
        session = page.session
        assert session is not None and session.transcript.count() == 2
        session.save_button.click()
        exported = target.read_text(encoding="utf-8")
        assert "hola\nhello" in exported and "uno\none" in exported
        assert "hasta luego\nsee you" in exported
        assert "adiós" not in exported

        session.transcript.setCurrentRow(0)
        QTest.keyClick(session.transcript, Qt.Key.Key_E)
        assert session.editor_original.text() == "hola"
        assert session.editor_translation.text() == "hello"
        session.editor_translation.clear()
        session.save_edit.click()
        assert session.show_as_heard.isEnabled()
        assert "hola" in session.transcript.currentItem().text()
        assert "hello" not in session.transcript.currentItem().text()

        assert page.open_session(header.id)
        reopened = page.session
        assert reopened is not None
        reopened.transcript.setCurrentRow(0)
        QTest.keyClick(reopened.transcript, Qt.Key.Key_E)
        assert reopened.editor_original.text() == "hola"
        assert reopened.editor_translation.text() == ""
        reopened.show_as_heard.click()
        assert "hello" in reopened.transcript.currentItem().text()
        reopened.show_as_heard.click()
        assert "hello" not in reopened.transcript.currentItem().text()

        reopened.save_button.click()
        exported = target.read_text(encoding="utf-8")
        assert "hola\n\n" in exported
        assert "hello" not in exported
        assert "hasta luego\nsee you" in exported
    finally:
        page.close()


@pytest.mark.parametrize("kept", [False, True])
def test_row_has_all_details_and_file_backed_rename_delete_undo(
    qapp, history_file, kept
):
    archive = history_archive(history_file)
    header = replace(_header(keep=kept), clock_origin_at=_header().started_at)
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                "one",
                1,
                header.started_at,
                "hola",
                "hello",
                spoken_language="es",
                by_you=True,
                source_id="speaker",
                start_ms=120,
                end_ms=640,
                words_json='["hola"]',
                links_json='["word-hola"]',
            ),
            SessionLine("one", 2, header.started_at, "adios", "goodbye", "inline fix"),
        ],
    )
    archive.edit_line("one", 1, "buenas", "hi", header.started_at)
    archive.add_heard("one", [("word-hola", 1)])
    page = HistoryPage(archive, zone=QTimeZone.utc())
    row = page.list.item(1)
    assert row.text().split(" · ") == [
        (
            f"{QLocale().toString(QTime(12, 0), QLocale.FormatType.ShortFormat)}-"
            f"{QLocale().toString(QTime(12, 4), QLocale.FormatType.ShortFormat)}"
        ),
        "Lesson",
        "4 min",
        "player",
        "Spanish",
        "a useful note",
        "greeting",
    ]
    assert "0 saved" not in row.text()
    assert "0 new words" not in row.text()

    page.list.setCurrentItem(row)
    page.rename_current()
    editor = page.list.findChild(QLineEdit)
    assert editor is not None
    assert row.sizeHint().height() >= editor.sizeHint().height()
    row.setText("Renamed lesson")
    assert archive.list_sessions()[0].title == "Renamed lesson"
    archive.add_mark(SessionMark("one", 1, "word", "saved-hola", 0, 4))

    page.list.setCurrentRow(1)
    confirm_delete()
    page.tile_actions.delete_button.click()
    assert archive.list_sessions() == []
    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    assert archive.list_sessions()[0].title == "Renamed lesson"
    assert archive.open_at("one", 0)[0].original == "hola"
    archive.close()
    archive = history_archive(history_file)
    restored = archive.open_at("one", 0)
    assert [(line.number, line.edited, line.edited_original) for line in restored] == [
        (1, None, "buenas"),
        (2, "inline fix", None),
    ]
    assert archive.search_lines("buenas")[0].number == 1
    assert archive.marks("one") == [SessionMark("one", 1, "word", "saved-hola", 0, 4)]
    assert archive.heard_in("word-hola")[0].line.number == 1
    assert (
        restored[0].spoken_language,
        restored[0].by_you,
        restored[0].source_id,
        restored[0].start_ms,
        restored[0].end_ms,
        restored[0].words_json,
        restored[0].links_json,
    ) == ("es", True, "speaker", 120, 640, '["hola"]', '["word-hola"]')
    reopened = archive.get_session("one")
    assert reopened is not None and reopened.clock_origin_at == header.clock_origin_at
    assert reopened.keep is kept
    archive.close()


def test_delete_undo_restores_the_tail_beyond_one_hundred_thousand_lines(qapp, archive):
    header = _header()
    tail = SessionLine(
        "one", 100_001, header.started_at, "original 100001", "meaning 100001"
    )

    # Keep the timestamp compact and both text fields distinct so a skipped
    # or duplicated line anywhere in the undo snapshot is detectable.
    at = datetime.fromisoformat(header.started_at).strftime("%Y%m%dT%HZ")

    def lines():
        for n in range(1, 100_001):
            yield SessionLine("one", n, at, f"a{n:x}", f"b{n:x}")
        yield tail

    archive.add_session(header)
    archive.add_lines(header, lines())

    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    confirm_delete()
    page.tile_actions.delete_button.click()
    assert archive.list_sessions() == []
    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)

    restored = archive.open_at("one", 0, limit=-1)
    assert len(restored) == 100_001
    assert restored[-1] == tail
    for actual, expected in zip(restored, lines(), strict=True):
        assert actual == expected


def test_delete_undo_rolls_back_on_dependent_insert_failure(qapp, history_dir):
    archive = _archive(history_dir)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola", "hello")]
    )
    archive.add_mark(SessionMark("one", 1, "word", "saved-hola", 0, 4))
    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    archive._db.execute("PRAGMA busy_timeout = 0")
    writer = sqlite3.connect(history_dir / "history.db")
    try:
        writer.execute("BEGIN IMMEDIATE")
        confirm_delete()
        page.tile_actions.delete_button.click()
        assert archive.get_session("one") is not None
        assert archive.open_at("one", 0)[0].original == "hola"
        assert page.tile_actions.delete_button.isEnabled()
    finally:
        writer.close()
    confirm_delete()
    page.tile_actions.delete_button.click()
    assert archive.get_session("one") is None
    writer = sqlite3.connect(history_dir / "history.db")
    try:
        writer.execute("BEGIN IMMEDIATE")
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert archive.list_sessions() == []
        assert current_toast() is not None
    finally:
        writer.close()

    archive._db.execute(
        "CREATE TEMP TRIGGER fail_restored_mark BEFORE INSERT ON marks "
        "BEGIN SELECT RAISE(FAIL, 'synthetic mark failure'); END"
    )

    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    reader = sqlite3.connect(history_dir / "history.db")
    assert reader.execute("SELECT * FROM sessions").fetchall() == []
    assert reader.execute("SELECT * FROM lines").fetchall() == []
    assert reader.execute("SELECT * FROM marks").fetchall() == []
    reader.close()
    retry = current_toast()
    assert retry is not None

    archive._db.execute("DROP TRIGGER fail_restored_mark")
    QTest.mouseClick(retry, Qt.MouseButton.LeftButton)
    page.close()
    page.deleteLater()
    qapp.processEvents()
    archive.close()
    archive = _archive(history_dir)
    assert archive.open_at("one", 0)[0].original == "hola"
    assert archive.marks("one") == [SessionMark("one", 1, "word", "saved-hola", 0, 4)]

    # A reused durable ID is never overwritten, and the failed payload can
    # still be retried after the conflict is removed.
    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    confirm_delete()
    page.tile_actions.delete_button.click()
    surviving = replace(header, title="Surviving conflict", notes="do not replace")
    archive.add_session(surviving)
    assert archive.get_session("one") is None
    assert archive.pending_audio_deletions() == ("one",)

    # A second connection can only create a competing row after recording
    # cleanup releases the journal claim. Establish the conflict before Undo.
    competitor = _archive(history_dir)
    try:
        competitor.complete_audio_deletion("one")
        competitor.add_session(surviving)
        competing_line = SessionLine(
            "one", 1, header.started_at, "competing transcript", "competing meaning"
        )
        competitor.add_lines(surviving, [competing_line])
    finally:
        competitor.close()
    assert archive.list_sessions()[0].title == "Surviving conflict"
    assert archive.open_at("one", 0) == [competing_line]

    conflict_retry = current_toast()
    assert conflict_retry is not None
    QTest.mouseClick(conflict_retry, Qt.MouseButton.LeftButton)
    assert archive.list_sessions()[0].title == "Surviving conflict"
    assert archive.list_sessions()[0].notes == "do not replace"
    assert archive.open_at("one", 0) == [competing_line]
    assert archive.marks("one") == []
    archive.delete_session("one")
    final_retry = current_toast()
    assert final_retry is not None
    QTest.mouseClick(final_retry, Qt.MouseButton.LeftButton)
    assert archive.open_at("one", 0)[0].original == "hola"
    assert current_toast() is None
    page.close()
    page.deleteLater()
    qapp.processEvents()
    archive.close()


def test_delete_is_final_when_toast_expires_and_keep_follows_setting(qapp, archive):
    archive.add_session(_header(keep=False))
    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    assert not page.tile_actions.keep_button.isVisibleTo(page)
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.FOREVER))
    assert not page.tile_actions.keep_button.isVisibleTo(page)
    page.keep_current()
    assert archive.list_sessions()[0].keep
    page.list.setCurrentRow(1)
    confirm_delete()
    page.delete_current()
    toast = current_toast()
    assert toast is not None
    toast.dismiss()
    assert archive.list_sessions() == []


def test_dont_keep_can_delete_unkept_sessions_but_preserves_marked_keep(qapp, archive):
    ordinary = _header(keep=False)
    marked = SessionHeader(
        "marked",
        ordinary.started_at,
        ordinary.ended_at,
        ordinary.app_category,
        ordinary.source_id,
        ordinary.languages,
        "Marked",
        "",
        True,
    )
    archive.add_session(ordinary)
    for number in range(1_001):
        archive.add_session(replace(ordinary, id=f"ordinary-{number}"))
    archive.add_session(marked)
    page = HistoryPage(archive)

    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    assert page.keep_question.isVisibleTo(page)
    page.delete_existing.click()

    assert [item.id for item in archive.list_sessions()] == ["marked"]
    assert archive.rules.keep_for is KeepFor.NEVER


def test_dont_keep_can_leave_existing_sessions_and_empty_archive_asks_nothing(
    qapp, archive
):
    archive.add_session(_header(keep=False))
    page = HistoryPage(archive)
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    page.keep_existing.click()
    assert [item.id for item in archive.list_sessions()] == ["one"]
    assert archive.rules.keep_for is KeepFor.NEVER

    with closing(history_archive()) as empty:
        empty_page = HistoryPage(empty)
        empty_page.keep_for.setCurrentIndex(empty_page.keep_for.findData(KeepFor.NEVER))
        assert not empty_page.keep_question.isVisibleTo(empty_page)
        assert empty.rules.keep_for is KeepFor.NEVER


@pytest.mark.parametrize("is_mac", [False, True], ids=["pc", "mac"])
def test_history_space_line_refreshes_after_sessions_are_added_and_deleted(
    qapp, history_file, monkeypatch, is_mac
):
    monkeypatch.setattr("polyglotic_desktop.os_words.on_a_mac", lambda: is_mac)
    # The space label tracks the page allocation of a real archive.
    with closing(history_archive(history_file)) as archive:
        _check_space_label(archive)


def _check_space_label(archive):
    page = HistoryPage(archive)
    assert page.space.text() == (
        pc_or_mac(
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this PC",
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this Mac",
        )
    )
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("one", number, header.started_at, "x" * 500, "made up")
            for number in range(1, 80)
        ],
    )
    page.refresh()
    assert page.space.text() == (
        pc_or_mac(
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this PC",
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this Mac",
        )
    )
    archive.delete_session("one")
    page.refresh()
    assert page.space.text() == (
        pc_or_mac(
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this PC",
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this Mac",
        )
    )
    assert page.keep_for.itemText(0) == "Until you delete them"


def test_session_saved_list_suggestion_notes_and_key_words_persist(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola amiga", "hello")]
    )
    archive.add_mark(SessionMark("one", 1, "word", "hola", 0, 4))
    page = SessionPage(archive, header)
    assert page.saved.item(0).text() == "hola"
    assert page.new_words.isHidden()
    page.notes.setPlainText("remember this")
    page.key_words.add_input.setText("hola")
    page.key_words.add_button.click()
    kept = archive.list_sessions()[0]
    assert kept.notes == "remember this"
    assert kept.key_words == "greeting, hola"


def test_session_lists_learning_sentences_and_words(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola amiga", "hello")]
    )
    at = datetime.fromisoformat(header.started_at)
    sentences = [
        SavedSentence("first", "hola", "hello", (), at),
        SavedSentence("second", "amiga", "friend", (), at),
    ]
    words = [SavedWord(EntryId("hola"), "hola", "", "", "hello", "", "", at)]

    page = SessionPage(archive, header, saved_sentences=sentences, new_words=words)

    assert [page.saved.item(n).text() for n in range(page.saved.count())] == [
        "hola\nhello",
        "amiga\nfriend",
    ]
    assert page.new_words.item(0).text() == "hola"
    assert not page.new_words.isHidden()
    assert page.new_words.height() >= page.new_words.sizeHintForRow(0)


def test_overlapping_history_sessions_label_words_as_saved_during_the_time(qapp):
    with (
        closing(history_archive()) as archive,
        closing(SqliteLearningStore(":memory:")) as spanish,
        closing(SqliteLearningStore(":memory:")) as french,
    ):
        one = _header()
        two = replace(one, id="two", source_id="other", title="Other session")
        third_time = datetime.fromisoformat(one.ended_at) + timedelta(minutes=1)
        three = replace(
            one,
            id="three",
            started_at=third_time.isoformat(),
            ended_at=third_time.isoformat(),
        )
        for header in (one, two, three):
            archive.add_lines(
                header, [SessionLine(header.id, 1, header.started_at, "hola", "hello")]
            )
        archive.add_mark(SessionMark(one.id, 1, "word", "wiktes:hola", 0, 4))
        started = datetime.fromisoformat(one.started_at)
        dictionary = EnglishDictionary(english_sample())
        primary, secondary = (
            LearningTools(
                Vocabulary(store, lambda _entry, _scheme: None, code, lambda at=at: at),
                dictionary,
                pack=code,
            )
            for store, code, at in (
                (spanish, "es", started + timedelta(minutes=1)),
                (french, "fr", started + timedelta(minutes=3)),
            )
        )
        primary.learn_beside(secondary)
        for learner, entry, word in (
            (primary, "wiktes:hola", "hola"),
            (secondary, "wiktfr:salut", "salut"),
        ):
            learner.vocabulary.save(
                EntryId(entry),
                word,
                "",
                "",
                "hello",
                LookupContext(word, "hello"),
            )

        page = HistoryPage(archive, learner=primary)
        try:
            for header in (one, two, three):
                assert page.open_session(header.id)
                session = page.session
                assert session is not None
                if not session._saved_rail.isVisible():
                    session.saved_tab.click()
                assert session._saved_rail.isVisible()
                heading = session.new_words.accessibleName()
                assert heading == "New words"
                assert session.new_words.count() == 0
                assert not session._saved_rail.new_words_heading.isVisible()
                if header == one:
                    assert session.saved.item(0).text() == "hola\nhello"
        finally:
            page.close()


def test_saved_marks_refresh_from_learning_lines_after_save_and_unsave(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [SessionLine("one", n, header.started_at, f"line {n}", "") for n in range(3)],
    )
    first = SavedSentence(
        "first",
        "line 1",
        "",
        (),
        datetime.fromisoformat(header.started_at),
        session_id=header.id,
        line_number=1,
    )
    saved = [first]
    page = SessionPage(
        archive,
        header,
        saved_sentences=saved,
        saved_sentences_for=lambda _session: saved,
    )
    assert page._nav.marked_lines == (1,)
    assert page.transcript.item(1).data(Qt.ItemDataRole.UserRole + 1)
    saved[:] = [replace(first, id="second", original="line 2", line_number=2)]
    page.refresh_saved_marks()
    assert page._nav.marked_lines == (2,)
    assert not page.transcript.item(1).data(Qt.ItemDataRole.UserRole + 1)
    assert page.transcript.item(2).data(Qt.ItemDataRole.UserRole + 1)


def test_archived_transcript_reaches_past_old_cap_with_a_bounded_window(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive._db.execute(
        "WITH RECURSIVE numbers(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM numbers"
        " WHERE n<100002) INSERT INTO lines(session_id, number, at, original,"
        " translation, edited) SELECT 'one', n, ?, CASE WHEN n=1 THEN 'École'"
        " WHEN n=2 THEN 'Straße' WHEN n<=1002 THEN 'repeated hit ' || n"
        " WHEN n=100002 THEN 'repeated hit distinct last marker'"
        " ELSE 'ordinary line ' || n END, 'meaning', NULL FROM numbers"
        " WHERE n NOT IN (49999, 50000)",
        (header.started_at,),
    )
    archive._db.commit()
    # A duplicate makes add_lines recompute the digest over all bulk-loaded rows.
    archive.add_lines(
        header,
        [SessionLine("one", 0, header.started_at, "ordinary line 0", "meaning")],
    )

    page = HistoryPage(archive)
    materialized: list[int] = []
    original_after = archive.lines_after
    original_before = archive.lines_before

    def counted_after(*args, **kwargs):
        rows = original_after(*args, **kwargs)
        materialized.append(len(rows))
        return rows

    def counted_before(*args, **kwargs):
        rows = original_before(*args, **kwargs)
        materialized.append(len(rows))
        return rows

    archive.lines_after = counted_after
    archive.lines_before = counted_before
    assert page.open_session("one")
    session = page.session
    assert session is not None
    page.resize(900, 700)
    page.show()
    qapp.processEvents()
    assert session.transcript.count() == session.WINDOW_LINES
    first_page_last = session._nav.lines[-1].number
    bar = session.transcript.verticalScrollBar()
    bar.setValue(bar.maximum())
    assert session._nav.lines[0].number > first_page_last
    assert session.open_at_line(0)
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 0
    # Reopen from History to walk complete pages into the one-row tail.
    assert page.open_session("one")
    session = page.session
    assert session is not None
    bar = session.transcript.verticalScrollBar()
    qapp.processEvents()
    for _ in range(100_001 // session.WINDOW_LINES + 1):
        last = session._nav.lines[-1].number
        if last == 100002:
            break
        bar.setValue(bar.maximum())
        assert session._nav.lines[-1].number > last
    assert session._nav.lines[-1].number == 100002
    assert session.transcript.count() == 1
    qapp.processEvents()
    assert bar.minimum() == bar.maximum()
    short_page_first = session._nav.lines[0].number
    QTest.keyClick(session.transcript, Qt.Key.Key_PageUp)
    assert session._nav.lines[-1].number < short_page_first
    session.find_box.setText("distinct last marker")
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 100002
    assert session.transcript.count() <= session.WINDOW_LINES
    session.find_box.setText("repeated hit")
    assert session.count.text() == "1,002 lines"
    assert session._nav.found_key == 0
    session._nav.find_next()
    assert session._nav.found_key == 3
    session.find_box.setText("école")
    assert session._nav.found_key == 1
    session.find_box.setText("STRASSE")
    assert session._nav.found_key == 2
    assert session.open_at_line(50001)
    selected = session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)
    assert not session.open_at_line(50000)
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == selected
    assert max(materialized) <= session.WINDOW_LINES


@pytest.mark.parametrize("line", [None, 3])
@pytest.mark.parametrize("protected", [False, True], ids=["ordinary", "protected"])
def test_app_window_opens_session_inside_history_and_keeps_history_selected(
    qapp, archive, line, protected
):
    header = _header(keep=protected)
    zone = QTimeZone.fromSecondsAheadOfUtc(10 * 60 * 60)
    fixed_at = datetime(2026, 11, 29, 11, 7, tzinfo=UTC)
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                "one",
                n,
                (fixed_at + timedelta(minutes=n)).isoformat(),
                f"line {n}",
                f"meaning {n}",
            )
            for n in range(4)
        ],
    )
    history = HistoryPage(archive, zone=zone)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_history_page(history, history_kept=True)
    window.go_to("history")
    window.resize(1000, 740)
    window.show()
    qapp.processEvents()

    if line is None:
        row = next(
            history.list.item(i)
            for i in range(history.list.count())
            if history.list.item(i).data(Qt.ItemDataRole.UserRole) == "one"
        )
        history.list.setCurrentItem(row)
        QTest.keyClick(history.list, Qt.Key.Key_Return)
    else:
        assert history.open_session("one", line)
    assert window.current == "history"
    assert "history" not in window.nav_buttons
    session = history.session
    assert (
        session is not None
        and not session.isWindow()
        and session.window() is window
        and session.isVisible()
    )
    assert session.transcript.count() == 4
    if line is not None:
        assert history.session.transcript.currentRow() == line
        item = history.session.transcript.item(line)
        expected_clock = QLocale().toString(
            QTime(21, 7 + line), QLocale.FormatType.ShortFormat
        )
        assert item.text().startswith(f"{expected_clock}    line {line}\n")
        assert item.data(Qt.ItemDataRole.UserRole) == line
        assert history.session.transcript.visualItemRect(item).intersects(
            history.session.transcript.viewport().rect()
        )

    assert session.find_box.isVisible()
    QTest.keyClick(session, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(session.find_box, "line 1")
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 1
    session.find_box.clear()
    QTest.keyClicks(session.find_box, "meaning 2")
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole) == 2
    session.close()
    assert history.session is None and history.list.isVisible()
    assert window.current == "history"


def test_back_from_an_external_saved_list_uses_its_restore_callback(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive.add_lines(header, [SessionLine("one", 1, header.started_at, "line", "")])
    restored = []
    page = HistoryPage(archive)
    assert page.open_session("one", 1, return_to=lambda: restored.append(True))
    assert page.session is not None
    page.session.back.click()
    assert restored == [True]


def test_edit_restore_and_edited_copy_leave_lines_rows_byte_for_byte(
    qapp, history_file
):
    archive = history_archive(history_file)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [SessionLine("one", 1, header.started_at, "bytes as heard", "meaning")],
    )
    archive.add_mark(SessionMark("one", 1, "sentence", "saved-1", 0, 5))
    before = archive._db.execute("SELECT * FROM lines ORDER BY rowid").fetchall()

    page = SessionPage(archive, header)
    page.transcript.setCurrentRow(0)
    QTest.keyClick(page.transcript, Qt.Key.Key_E)
    page.editor_original.setText("first fix")
    page.save_edit.click()
    archive.restore_line("one", 1)
    page.close()

    restored = SessionPage(archive, header)
    restored.transcript.setCurrentRow(0)
    QTest.keyClick(restored.transcript, Qt.Key.Key_E)
    restored.editor_original.setText("edited saved copy")
    restored.fix_transcript.setChecked(False)
    restored.save_edit.click()
    restored.close()
    archive.close()

    reopened = sqlite3.connect(history_file)
    try:
        assert (
            reopened.execute("SELECT * FROM lines ORDER BY rowid").fetchall() == before
        )
        assert reopened.execute("SELECT * FROM line_edits").fetchall() == []
    finally:
        reopened.close()


def test_find_reports_as_heard_even_while_fix_is_shown(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("one", 1, header.started_at, "Straße", "plain"),
            SessionLine("one", 2, header.started_at, "plain", "Straße translation"),
            SessionLine("one", 3, header.started_at, "plain", "plain", "Straße legacy"),
            SessionLine("one", 4, header.started_at, "plain", "plain"),
            SessionLine("one", 5, header.started_at, "plain", "plain", "Straße legacy"),
            SessionLine("one", 6, header.started_at, "plain", "plain", "Straße legacy"),
        ],
    )
    archive.edit_line("one", 1, "fixed", "plain", header.started_at)
    archive.edit_line("one", 3, "Straße corrected", "plain", header.started_at)
    archive.edit_line(
        "one", 4, "plain", "Straße corrected translation", header.started_at
    )
    archive.edit_line("one", 5, "modern supersedes legacy", "plain", header.started_at)
    archive.edit_line("one", 6, "", "translation only correction", header.started_at)
    page = SessionPage(archive, header)
    page.find_box.setText("STRASSE")
    assert page.transcript.currentRow() == 0
    assert page.count.text() == "5 lines · in the line as heard"
    for number in (1, 2, 3, 4, 6, 1):
        item = page.transcript.currentItem()
        assert item.data(Qt.ItemDataRole.UserRole) == number
        QTest.keyClick(page.find_box, Qt.Key.Key_Return)


def test_unedited_find_hit_is_not_labelled_as_heard(qapp, archive):
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola", "hello")]
    )
    page = SessionPage(archive, header)
    page.find_box.setText("hola")
    assert page.count.text() == "1 line"


@pytest.mark.row(95)
def test_overlapping_sessions_are_bracketed_but_apart_sessions_are_not(qapp, archive):
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for identity, begins, ends in (
        ("older", start, start + timedelta(minutes=10)),
        ("newer", start + timedelta(minutes=5), start + timedelta(minutes=15)),
    ):
        archive.add_session(
            SessionHeader(
                identity,
                begins.isoformat(),
                ends.isoformat(),
                "video",
                identity,
                "es,en",
                identity,
                "",
                True,
            )
        )
    page = HistoryPage(archive)
    rows = [page.list.item(i).text() for i in range(page.list.count())]
    assert len(rows) == 2
    assert "15 min · newer · older" in rows[1]
    archive.end_session("older", (start + timedelta(minutes=4)).isoformat())
    page.refresh()
    assert page.list.count() == 3


@pytest.mark.row(95)
def test_four_overlapping_sessions_have_one_group_label(qapp, archive):
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for number in range(4):
        begins = start + timedelta(minutes=number)
        archive.add_session(
            replace(
                _header(),
                id=str(number),
                started_at=begins.isoformat(),
                ended_at=(begins + timedelta(minutes=10)).isoformat(),
            )
        )
    page = HistoryPage(archive)
    texts = [page.list.item(row).text() for row in range(page.list.count())]
    assert len(texts) == 2
    assert "13 min" in texts[1]


def test_fixed_clock_and_zone_ignore_the_process_clock_and_zone(
    qapp, archive, monkeypatch
):
    archive.add_session(_header())
    fixed = datetime(2026, 11, 30, 12, tzinfo=UTC)
    zone = QTimeZone(QByteArray(b"America/New_York"))

    def shown(process_zone):
        monkeypatch.setenv("TZ", process_zone)
        page = HistoryPage(archive, now=fixed, zone=zone)
        assert page.open_session("one")
        assert page.session is not None
        return (
            [page.list.item(row).text() for row in range(page.list.count())],
            page.session.status.text(),
        )

    assert shown("UTC") == shown("Pacific/Auckland")


def test_fixed_clock_refreshes_at_midnight_and_named_zone_observes_dst(qapp, archive):
    winter = replace(
        _header(),
        started_at="2026-01-15T12:00:00+00:00",
        ended_at="2026-01-15T12:04:00+00:00",
    )
    archive.add_session(winter)
    archive.add_lines(
        winter,
        [
            SessionLine("one", 0, winter.started_at, "winter line", "meaning"),
            SessionLine(
                "one", 1, "2026-07-15T12:00:00+00:00", "summer line", "meaning"
            ),
        ],
    )
    now = [datetime(2026, 1, 15, 23, 59, tzinfo=UTC)]
    zone = QTimeZone(QByteArray(b"America/New_York"))
    page = HistoryPage(archive, now=lambda: now[0], zone=zone)
    assert any(
        page.list.item(row).text().startswith("Today · ")
        for row in range(page.list.count())
    )
    now[0] += timedelta(days=1)
    page._day_timer.timeout.emit()
    assert any(
        page.list.item(row).text().startswith("Yesterday · ")
        for row in range(page.list.count())
    )

    assert page.open_session("one") and page.session is not None
    assert (
        page.session.transcript.item(0)
        .text()
        .replace("\u202f", " ")
        .startswith("7:00 AM")
    )
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("8:00 AM")
    )
    page.session._playback.paint_line(page.session.transcript.item(1), 1)
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("8:00 AM")
    )


def test_transcript_uses_exact_offset_across_adelaide_mid_hour_change(qapp, archive):
    header = replace(
        _header(),
        started_at="2026-10-03T16:20:00+00:00",
        ended_at="2026-10-03T16:40:00+00:00",
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("one", 0, header.started_at, "before", "meaning"),
            SessionLine("one", 1, header.ended_at, "after", "meaning"),
        ],
    )
    zone = QTimeZone(QByteArray(b"Australia/Adelaide"))
    page = HistoryPage(
        archive, now=datetime.fromisoformat(header.started_at), zone=zone
    )
    assert page.open_session("one") and page.session is not None
    assert (
        page.session.transcript.item(0)
        .text()
        .replace("\u202f", " ")
        .startswith("1:50 AM")
    )
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("3:10 AM")
    )
    page.session._playback.paint_line(page.session.transcript.item(1), 1)
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("3:10 AM")
    )


def test_nested_and_separate_overlap_groups_have_visible_boundaries(qapp, archive):
    base = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for identity, start, end in (
        ("outer", 30, 50),
        ("nested", 35, 40),
        ("bridge", 25, 36),
        ("apart-a", 5, 15),
        ("apart-b", 0, 10),
    ):
        archive.add_session(
            replace(
                _header(),
                id=identity,
                started_at=(base + timedelta(minutes=start)).isoformat(),
                ended_at=(base + timedelta(minutes=end)).isoformat(),
            )
        )
    page = HistoryPage(archive)
    texts = [page.list.item(row).text() for row in range(page.list.count())]
    assert len(texts) == 3
    assert "25 min" in texts[1]
    assert "15 min" in texts[2]


def test_an_older_wide_interval_brackets_the_three_nested_members_once(qapp, archive):
    base = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for identity, start, end in (
        ("newer", 40, 45),
        ("middle", 20, 25),
        ("wide", 0, 60),
        ("touching", 60, 70),
        ("zero", 20, 20),
        ("apart", -20, -10),
    ):
        archive.add_session(
            replace(
                _header(),
                id=identity,
                started_at=(base + timedelta(minutes=start)).isoformat(),
                ended_at=(base + timedelta(minutes=end)).isoformat(),
            )
        )
    page = HistoryPage(archive)
    ids = {
        page.list.item(row).data(Qt.ItemDataRole.UserRole)
        for row in range(page.list.count())
    }
    assert ids - {None} == {"newer", "touching", "zero", "apart"}
    assert any("1 h" in page.list.item(row).text() for row in range(page.list.count()))


def test_session_uses_local_minute_margin_translation_and_readable_saved_items(
    qapp, archive
):
    header = _header()
    archive.add_session(header)
    start = datetime.fromisoformat(header.started_at)
    archive.add_lines(
        header,
        [
            SessionLine("one", 1, start.isoformat(), "hola", "hello"),
            SessionLine(
                "one",
                2,
                (start + timedelta(seconds=20)).isoformat(),
                "amiga",
                "friend",
            ),
        ],
    )
    archive.add_mark(SessionMark("one", 2, "sentence", "internal-id", 0, 5))
    page = SessionPage(archive, header)
    first = page.transcript.item(0).text()
    second = page.transcript.item(1).text()
    assert "hola\n        hello" in first
    assert first.index("hola") == second.index("amiga")
    assert second.endswith("amiga\n        friend")
    assert page.saved.item(0).text() == "amiga\nfriend"
    learner_text = " ".join(
        [page.status.text(), first, second, page.saved.item(0).text()]
    )
    assert re.search(r"\d{4}-\d{2}-\d{2}T", learner_text) is None
    assert "word:" not in learner_text and "sentence:" not in learner_text


def test_empty_history_explains_itself_and_starts_captioning(qapp, archive):
    started = []
    page = HistoryPage(archive, start_captioning=lambda: started.append(True))
    assert page.empty.isVisibleTo(page)
    assert "captioned sessions" in page.empty.findChild(QLabel).text()
    page.start_captioning.click()
    assert started == [True]


def test_history_opens_one_filtered_transcript_for_overlapping_sources(qapp, archive):
    system = replace(_header(keep=False), source_id="system")
    start = datetime.fromisoformat(system.started_at)
    mic = replace(
        system,
        id="mic",
        source_id="mic",
        app_category="microphone",
        started_at=(start + timedelta(seconds=1)).isoformat(),
    )
    app = replace(
        system,
        id="discord",
        source_id="Discord.exe",
        started_at=(start + timedelta(seconds=2)).isoformat(),
    )
    for header, offsets in ((system, (0, 3, 4)), (mic, (1,)), (app, (2,))):
        archive.add_lines(
            header,
            [
                SessionLine(
                    header.id,
                    i,
                    (start + timedelta(seconds=offset)).isoformat(),
                    f"speech {offset}",
                    "",
                    spoken_language="es",
                    source_id=header.source_id,
                )
                for i, offset in enumerate(offsets, 1)
            ],
        )
    history = HistoryPage(archive, zone=QTimeZone.utc())
    rows = [history.list.item(i).text() for i in range(history.list.count())]
    assert len(rows) == 2
    assert (
        "Discord · PC audio · You" in rows[1] or "Discord · Mac audio · You" in rows[1]
    )
    assert "system" not in rows[1].lower()
    QTest.keyClick(history.search, Qt.Key.Key_D)
    assert history.list.count() == 2
    row = next(
        history.list.item(i)
        for i in range(history.list.count())
        if history.list.item(i).data(Qt.ItemDataRole.UserRole)
    )
    history.list.setCurrentItem(row)
    QTest.keyClick(history.list, Qt.Key.Key_Return)
    session = history.session
    assert session is not None
    transcript = session.transcript
    assert isinstance(transcript, CaptionLineCanvas)
    assert [line.rows[0].text for line in transcript.lines] == [
        "speech 0",
        "speech 1",
        "speech 2",
        "speech 3",
        "speech 4",
    ]
    system_name = "Mac audio" if sys.platform == "darwin" else "PC audio"
    assert [line.label for line in transcript.lines] == [
        system_name,
        "You",
        "Discord",
        system_name,
        "",
    ]
    discord = next(
        button
        for button in session.findChildren(QPushButton)
        if button.accessibleName() == "Discord"
    )
    discord.click()
    assert [line.rows[0].text for line in transcript.lines] == ["speech 2"]
    session.find_box.setText("speech")
    assert session.count.text() == "1 line"
    session.all_sources.click()
    assert session.count.text() == "5 lines"
    session.close()


def test_history_tags_count_spoken_captions_across_sources(qapp, archive):
    one = replace(_header(), source_id="Spotify.exe", languages="fr,en,es")
    two = replace(one, id="two", source_id="system")
    for header, codes in (
        (one, ["es"] * 6 + ["en"] * 5 + ["fr"]),
        (two, ["es"] * 6 + ["en"] * 5),
    ):
        archive.add_lines(
            header,
            [
                SessionLine(
                    header.id, i, header.started_at, code, "", spoken_language=code
                )
                for i, code in enumerate(codes)
            ],
        )
    short = replace(
        one,
        id="short",
        started_at=one.ended_at or "",
        ended_at=None,
        languages="fr",
    )
    archive.add_lines(
        short,
        [SessionLine(short.id, 0, short.started_at, "ciao", "", spoken_language="it")],
    )
    history = HistoryPage(archive, zone=QTimeZone.utc())
    rows = [
        history.list.item(i).text()
        for i in range(history.list.count())
        if history.list.item(i).data(Qt.ItemDataRole.UserRole)
    ]
    assert len(rows) == 2
    assert "Spotify" in rows[0] and "Spotify.exe" not in rows[0]
    assert "Italian" in rows[0] and "French" not in rows[0]
    assert "Spanish, English" in rows[1] and "French" not in rows[1]


def test_history_mandarin_pill_matches_words_spoken_tag(qapp, archive):
    from polyglotic_desktop.ui_next.language_tags import spoken_tag_text

    assert spoken_tag_text("zh") == "Mandarin"
    base = datetime(2026, 11, 29, 12, tzinfo=UTC)
    cases = (
        ("mandarin", 0, "zh", ["zh"] * 3),
        ("cantonese", 10, "yue", ["yue"] * 3),
        ("traditional", 20, "zh-hant", []),
    )
    for session_id, offset, header_lang, line_langs in cases:
        start = base + timedelta(minutes=offset)
        header = replace(
            _header(),
            id=session_id,
            started_at=start.isoformat(),
            ended_at=(start + timedelta(minutes=4)).isoformat(),
            languages=header_lang,
            title=session_id,
        )
        if line_langs:
            archive.add_lines(
                header,
                [
                    SessionLine(
                        session_id, i, header.started_at, code, "", spoken_language=code
                    )
                    for i, code in enumerate(line_langs)
                ],
            )
        else:
            archive.add_session(header)
    history = HistoryPage(archive, zone=QTimeZone.utc())
    try:
        rows_by_id = {
            history.list.item(i).data(Qt.ItemDataRole.UserRole): (
                history.list.item(i).text(),
                history._delegate._rows[i],
            )
            for i in range(history.list.count())
            if history.list.item(i).data(Qt.ItemDataRole.UserRole) is not None
        }
        mandarin_text, mandarin_row = rows_by_id["mandarin"]
        assert "Mandarin" in mandarin_text and "Chinese" not in mandarin_text
        assert mandarin_row.languages == (("zh", "Mandarin"),)

        cantonese_text, cantonese_row = rows_by_id["cantonese"]
        assert "Cantonese" in cantonese_text
        assert cantonese_row.languages == (("yue", "Cantonese"),)

        trad_text, trad_row = rows_by_id["traditional"]
        assert "Mandarin" in trad_text and "Chinese" not in trad_text
        assert trad_row.languages == (("zh-hant", "Mandarin"),)
    finally:
        history.close()


def test_history_short_mixed_sessions_show_secondary_language_pill_while_filtering_stray_noise(
    qapp, archive
):
    base = datetime(2026, 11, 29, 10, tzinfo=UTC)
    cases = (
        ("mixed_6_6", 0, ["yue"] * 6 + ["zh"] * 6),
        ("mixed_5_3", 10, ["yue"] * 5 + ["zh"] * 3),
        ("stray_20_1", 20, ["yue"] * 20 + ["zh"]),
        ("stray_4_1", 30, ["yue"] * 4 + ["zh"]),
        ("stray_20_2", 40, ["yue"] * 20 + ["zh"] * 2),
        ("long_100_10", 50, ["yue"] * 100 + ["zh"] * 10),
    )
    for session_id, offset, line_langs in cases:
        start = base + timedelta(minutes=offset)
        header = replace(
            _header(),
            id=session_id,
            started_at=start.isoformat(),
            ended_at=(start + timedelta(minutes=4)).isoformat(),
            languages="yue,en",
            title=session_id,
        )
        archive.add_lines(
            header,
            [
                SessionLine(
                    session_id, i, header.started_at, code, "", spoken_language=code
                )
                for i, code in enumerate(line_langs)
            ],
        )
    history = HistoryPage(archive, zone=QTimeZone.utc())
    try:
        rows_by_id = {
            history.list.item(i).data(Qt.ItemDataRole.UserRole): (
                history.list.item(i).text(),
                history._delegate._rows[i],
            )
            for i in range(history.list.count())
            if history.list.item(i).data(Qt.ItemDataRole.UserRole) is not None
        }
        for session_id in ("mixed_6_6", "mixed_5_3", "long_100_10"):
            text, row = rows_by_id[session_id]
            assert "Cantonese, Mandarin" in text, (session_id, text)
            assert row.languages == (("yue", "Cantonese"), ("zh", "Mandarin"))
        for session_id in ("stray_20_1", "stray_4_1", "stray_20_2"):
            text, row = rows_by_id[session_id]
            assert "Cantonese" in text and "Mandarin" not in text, (session_id, text)
            assert row.languages == (("yue", "Cantonese"),)
    finally:
        history.close()


def test_history_group_actions_cover_every_member(qapp, archive, monkeypatch):
    first = _header(keep=False)
    second = replace(first, id="two", source_id="system")
    for member in (first, second):
        archive.add_session(member)
    history = HistoryPage(archive)
    history.list.setCurrentRow(1)
    history.tile_actions.keep_button.click()
    assert all(header.keep for header in archive.list_sessions())
    history.list.setCurrentRow(1)
    history.tile_actions.rename_button.click()
    history.list.currentItem().setText("Together")
    assert {header.title for header in archive.list_sessions()} == {"Together"}
    QTest.keyClick(history.list.findChild(QLineEdit), Qt.Key.Key_Escape)
    history.list.setCurrentRow(1)
    prompts: list[str] = []
    confirm_delete(prompts)
    history.tile_actions.delete_button.click()
    assert prompts and "2" in prompts[0]
    assert archive.list_sessions() == []
    QTest.mouseClick(current_toast(), Qt.MouseButton.LeftButton)
    assert {header.id for header in archive.list_sessions()} == {"one", "two"}


def test_history_hover_saves_and_unsaves_the_original_source_occurrence(qapp):
    with (
        closing(history_archive()) as archive,
        closing(SqliteLearningStore(":memory:")) as store,
    ):
        learner = LearningTools(
            Vocabulary(
                store, lambda _entry, _scheme: None, "en", lambda: datetime.now(UTC)
            ),
            EnglishDictionary(english_sample()),
            pack="en",
        )
        one = _header()
        two = replace(one, id="two", source_id="Discord.exe")
        for header, said in ((one, "Hello"), (two, "Friend")):
            archive.add_lines(
                header,
                [
                    SessionLine(
                        header.id,
                        17,
                        header.started_at,
                        said,
                        "",
                        spoken_language="en",
                        source_id=header.source_id,
                    )
                ],
            )
        history = HistoryPage(archive, learner=learner)
        history.show()

        def open_and_hover():
            history.list.setCurrentRow(1)
            QTest.keyClick(history.list, Qt.Key.Key_Return)
            page = history.session
            assert page is not None
            qapp.processEvents()
            row = page.transcript.item(1)
            assert "Friend" in row.text()
            at = page.transcript.visualItemRect(row).center()
            QTest.mouseMove(page.transcript, at - QPoint(3, 1))
            QTest.mouseMove(page.transcript, at)
            pill = page.transcript.findChild(TranscriptLineActions)
            assert pill is not None and pill.isVisible()
            return page, pill

        try:
            page, pill = open_and_hover()
            pill.buttons[LineActionKey.COPY].click()
            assert qapp.clipboard().text() == "Friend"
            pill.buttons[LineActionKey.SAVE].click()
            assert page.save_strip is not None and page.save_strip.isVisible()
            assert page.save_strip.state.selected_original() == "Friend"
            page.save_strip.save_button.click()
            QTest.qWait(30)
            saved = learner.vocabulary.sentences_saved_in(two.id)
            assert [(item.original, item.line_number) for item in saved] == [
                ("Friend", 17)
            ]
            assert learner.vocabulary.sentences_saved_in(one.id) == []
            assert page.saved.item(0).text() == "Friend"
            page.back.click()
            page, pill = open_and_hover()
            assert pill.buttons[LineActionKey.SAVE].accessibleName() == "Unsave caption"
            learner.vocabulary.unsave_sentence(saved[0].id)
            assert pill.buttons[LineActionKey.SAVE].accessibleName() == "Save caption"
            learner.vocabulary.restore_sentence(saved[0])
            assert pill.buttons[LineActionKey.SAVE].accessibleName() == "Unsave caption"
            pill.buttons[LineActionKey.SAVE].click()
            assert learner.vocabulary.sentences_saved_in(two.id) == []
            assert page.saved.count() == 0
        finally:
            history.close()


def _add_legacy_recording(store: ClipStore, header: SessionHeader, sample: int) -> None:
    legacy_clips.seed_legacy_session(
        store,
        Recording(header.id, header.id, 1, ClipMode.SESSION, header.source_id, 0),
        [(0, flac(np.full(VAD_SAMPLE_RATE, sample, dtype=np.int16)))],
    )


def test_history_listens_to_each_source_recording_in_the_group(qapp):
    from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice

    class Speaker:
        load: LocalPlayback

        def play_clip(
            self,
            load: LocalPlayback,
            sounding: Sounding,
            ended: Ended,
            fallback: tuple[str, Voice] | None = None,
        ) -> None:
            self.load = load

    speaker = Speaker()
    first = replace(_header(), source_id="system")
    began = datetime.fromisoformat(first.started_at)
    second = replace(
        first,
        id="two",
        source_id="Discord.exe",
        started_at=(began + timedelta(seconds=1)).isoformat(),
    )
    with closing(history_archive()) as archive:
        recordings = {}
        for header, sample in ((first, 8192), (second, -8192)):
            encoded = flac(np.full(VAD_SAMPLE_RATE, sample, dtype=np.int16))
            recordings[header.id] = recorded_audio(header.source_id, encoded)
            archive.add_lines(
                header,
                [
                    SessionLine(
                        header.id,
                        1,
                        header.started_at,
                        header.source_id,
                        "",
                        start_ms=0,
                        end_ms=1000,
                        source_id=header.source_id,
                    )
                ],
            )
        history = HistoryPage(archive)

        def playback_for(session_id: str) -> SessionPlayback | None:
            audio = recordings.get(session_id)
            return SessionPlayback(audio, speaker, lambda *_: None) if audio else None

        history.playback_for = playback_for
        history.show()
        try:
            history.list.setCurrentRow(1)
            QTest.keyClick(history.list, Qt.Key.Key_Return)
            page = history.session
            assert page is not None and page.playback is not None
            qapp.processEvents()
            previous = page.playback
            for index, sample in ((0, 8192), (1, -8192)):
                row = page.transcript.item(index)
                pos = page.transcript.visualItemRect(row).center()
                QTest.mouseMove(page.transcript, pos)
                actions = page.transcript.findChild(TranscriptLineActions)
                assert actions is not None and actions.isVisible()
                actions.buttons[LineActionKey.LISTEN].click()
                pcm, rate = next(speaker.load())
                assert rate == VAD_SAMPLE_RATE
                assert np.all(np.frombuffer(pcm, dtype="<i2") == sample)
            assert page.playback is not previous
        finally:
            history.close()


def test_grouped_delete_finishes_recording_cleanup_when_the_interface_closes(
    qapp, history_file
) -> None:
    first = _header(keep=False)
    second = replace(first, id="two", source_id="Discord.exe")
    store = MemorySettingsStore(
        {"history_enabled": True, "history_keep_for": KeepFor.FOREVER.value}
    )
    finished_on_close: list[str] = []
    with (
        closing(make_app(store)) as desktop,
        closing(
            new_interface(
                desktop,
                store,
                None,
                per_app=True,
                archive_path=history_file,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        history, archive = built.history_page, built.history_archive
        assert history is not None and archive is not None
        # Only the close callback needs the wired interface. Populate its
        # own archive before the first visit instead of staging a restart.
        for header in (first, second):
            archive.add_session(header)
        history.refresh()
        history.finish_deleted_recording_on_close = finished_on_close.append
        built.hub.window.go_to("history")
        built.hub.show(picker=False)
        history.list.setCurrentRow(1)
        history.tile_actions.keep_button.click()
        assert {header.id for header in archive.list_sessions() if header.keep} == {
            "one",
            "two",
        }

        history.list.setCurrentRow(1)
        confirm_delete()
        history.tile_actions.delete_button.click()
        assert archive.list_sessions() == []
        toast = current_toast()
        assert toast is not None and "2" in toast.text()
        assert finished_on_close == []

    try:
        assert sorted(finished_on_close) == ["one", "two"]
        assert (toast := current_toast()) is None or not toast.isVisible()
    finally:
        hide_toast()


def test_no_you_title_when_system_and_you_share_session(qapp, history_file) -> None:
    """System + You must never title as 'You N'."""
    from collections import Counter

    from tests.ui_next.test_archive_presentation import _open_history_row
    from tests.ui_next.test_history_live_and_recovery import _finished, _session_rows

    from polyglotic_desktop.ui_next.history_groups import overlapping_ids, summarize

    # 1. Legacy/recovered grouped sessions: mic started later (sorted first by reversed group)
    #    must never hijack the primary header or title ('You 5').
    t0 = datetime(2026, 12, 15, 10, 0, tzinfo=UTC)
    sys_h = SessionHeader(
        "sys-1",
        t0.isoformat(),
        (t0 + timedelta(minutes=5)).isoformat(),
        "system",
        "system",
        "en",
        "PC audio 5",
        "",
        True,
    )
    mic_h = SessionHeader(
        "mic-1",
        (t0 + timedelta(seconds=10)).isoformat(),
        (t0 + timedelta(minutes=4)).isoformat(),
        "microphone",
        "mic",
        "en",
        "You 5",
        "",
        True,
    )
    grouped_ids = overlapping_ids(
        [
            (sys_h.id, sys_h.started_at, sys_h.ended_at),
            (mic_h.id, mic_h.started_at, mic_h.ended_at),
        ]
    )[sys_h.id]
    by_id = {sys_h.id: sys_h, mic_h.id: mic_h}
    members = tuple(by_id[sid] for sid in grouped_ids)
    summary = summarize(
        members,
        {sys_h.id: "PC audio", mic_h.id: "You"},
        {sys_h.id: Counter({"en": 2}), mic_h.id: Counter({"en": 1})},
    )
    assert summary.title == "PC audio 5"
    assert summary.app_category == "system"
    assert summary.source_id.startswith("PC audio")

    # 2. Live session: PC audio + You produce one unified session titled from PC audio.
    with _live_history(history_file.parent) as built:
        page = built.history_page
        archive = built.history_archive
        built.transcripts.apply(_finished(WHOLE_SYSTEM, "pc-1", "hello from pc", "en"))
        built.transcripts.apply(_finished(MIC, "mic-1", "hello from me", "en"))
        assert built.history.recorder.flush()
        ended = built.history.finish_session()
        ended.complete.result(timeout=5)
        sessions = archive.list_sessions()
        assert len(sessions) == 1
        assert sessions[0].title == f"{_SYSTEM} 1"
        assert not sessions[0].title.startswith("You ")
        page.refresh()
        ((sid, row_text),) = _session_rows(page)
        assert f"{_SYSTEM} 1" in row_text and "You 1" not in row_text
        session_page, _, _ = _open_history_row(page, sid)
        assert session_page.header.title == f"{_SYSTEM} 1"
        lines = archive.open_at(sessions[0].id, 0)
        assert [(ln.source_id, ln.by_you) for ln in lines] == [
            (str(WHOLE_SYSTEM), False),
            (str(MIC), True),
        ]
        QTest.mouseClick(session_page.back, Qt.MouseButton.LeftButton)


def test_no_you_title_when_you_speaks_first(
    qapp, history_file, _history_schema
) -> None:
    """You speaking first while captioning PC/app attaches cleanly."""
    from tests.ui.test_main_wiring import ChangingAppList, FakePipeline
    from tests.ui.test_sample import sources_with_sample
    from tests.ui_next.test_archive_presentation import _open_history_row
    from tests.ui_next.test_history_live_and_recovery import _finished, _session_rows

    from polyglotic_desktop.main import wire_history
    from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.settings import AppSettings

    # The mic caption arrives before the first PC audio caption.
    with _live_history(history_file.parent) as built:
        page = built.history_page
        archive = built.history_archive
        assert built.history.session_id_for(MIC) == built.history.session_id_for(
            WHOLE_SYSTEM
        )
        built.transcripts.apply(_finished(MIC, "you-first", "I spoke first", "en"))
        built.transcripts.apply(
            _finished(WHOLE_SYSTEM, "pc-second", "PC spoke later", "en")
        )
        assert built.history.recorder.flush()
        ended = built.history.finish_session()
        ended.complete.result(timeout=5)
        sessions = archive.list_sessions()
        assert len(sessions) == 1
        assert sessions[0].title == f"{_SYSTEM} 1"
        assert not sessions[0].title.startswith("You ")
        page.refresh()
        ((sid, row_text),) = _session_rows(page)
        assert f"{_SYSTEM} 1" in row_text and "You 1" not in row_text
        session_page, _, _ = _open_history_row(page, sid)
        assert session_page.header.title == f"{_SYSTEM} 1"
        QTest.mouseClick(session_page.back, Qt.MouseButton.LeftButton)

    # The second live writer needs a fresh archive with no system session.
    app_history = history_file.with_name("app.db")
    app_history.write_bytes(_history_schema)
    # Only mic captions arrive while captioning a specific app.
    store = MemorySettingsStore(
        {"history_enabled": True, "kept_session_notice_shown": True}
    )
    apps = ChangingAppList(PlayingApp(40, "player.exe", True, SourceCategory.VIDEO))
    with (
        closing(DesktopApp(store, None, apps)) as desktop,
        closing(
            new_interface(
                desktop,
                store,
                None,
                per_app=True,
                archive_path=app_history,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        sources = sources_with_sample(FakePipeline(), apps)
        sources.follow(
            AppSettings(whole_system=False, apps=("player.exe",), caption_mic=True)
        )
        app_source = sources.app_id("player.exe")
        assert built.history is not None and built.history_archive is not None
        wire_history(built.history, sources, desktop)
        assert built.history.session_id_for(MIC) == built.history.session_id_for(
            app_source
        )
        built.transcripts.apply(_finished(MIC, "you-only", "Only my speech", "en"))
        assert built.history.recorder.flush()
        ended = built.history.finish_session()
        ended.complete.result(timeout=5)
        sessions = built.history_archive.list_sessions()
        assert len(sessions) == 1
        assert not sessions[0].title.startswith("You ")
        assert sessions[0].source_id == "player.exe"


def test_history_strips_raw_exe_titles_before_and_after_picker_scan(
    qapp, history_dir: Path
) -> None:
    """History titles strip raw .exe names both before and after the app picker
    scan populates picker.available / source_labels, while preserving friendly
    labels, explicit user overrides, raw source_id, and sequential numbering."""
    from tests.ui.test_main_wiring import ChangingAppList, FakePipeline
    from tests.ui.test_sample import sources_with_sample
    from tests.ui_next.test_history_live_and_recovery import _finished, _session_rows

    from polyglotic_desktop.main import wire_history
    from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.settings import AppSettings
    from polyglotic_desktop.ui_next.views.home import AddableApp, AppRow, AppStatus

    store = MemorySettingsStore(
        {"history_enabled": True, "kept_session_notice_shown": True}
    )
    apps = ChangingAppList(
        PlayingApp(40, "player.exe", True, SourceCategory.VIDEO),
        PlayingApp(41, "Discord.exe", True, SourceCategory.CALL, "Discord"),
    )
    with (
        closing(DesktopApp(store, None, apps)) as desktop,
        closing(
            new_interface(
                desktop,
                store,
                None,
                per_app=True,
                archive_path=history_dir / "history.db",
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        sources = sources_with_sample(FakePipeline(), apps)
        sources.follow(
            AppSettings(whole_system=False, apps=("player.exe", "Discord.exe"))
        )
        assert built.history is not None and built.history_archive is not None
        assert built.history_page is not None
        wire_history(built.history, sources, desktop)
        page = built.history_page
        archive = built.history_archive
        player_src = sources.app_id("player.exe")
        discord_src = sources.app_id("Discord.exe")

        def record_one(source, key: str) -> SessionHeader:
            built.transcripts.apply(_finished(source, key, "hola", "es"))
            assert built.history is not None and built.history.recorder.flush()
            ended = built.history.finish_session()
            ended.complete.result(timeout=5)
            (sid,) = ended.session_ids
            header = archive.get_session(sid)
            assert header is not None
            return header

        # Before picker scan: available is empty.
        built.hub.picker.follow(replace(built.hub.picker.value, available=()))
        assert page._source_name("player.exe") == "player"
        assert page._source_name("Discord.exe") == "Discord"
        p1 = record_one(player_src, "before-p1")
        d1 = record_one(discord_src, "before-d1")
        assert p1.title == "player 1"
        assert p1.source_id == "player.exe"
        assert d1.title == "Discord 1"
        assert d1.source_id == "Discord.exe"

        # After picker scan: picker.available, picker.captioned, and source_labels hold raw player.exe.
        built.hub.picker.follow(
            replace(
                built.hub.picker.value,
                captioned=(
                    AppRow("player.exe", "player.exe", "#4dd0e1", AppStatus.PLAYING),
                    AppRow("Discord.exe", "Discord", "#669ce0", AppStatus.PLAYING),
                ),
                available=(
                    AddableApp("player.exe", "player.exe", True),
                    AddableApp("Discord.exe", "Discord", True),
                ),
            )
        )
        desktop.set_app_sources(
            {
                player_src: ("player.exe", "player.exe"),
                discord_src: ("Discord.exe", "Discord"),
            }
        )
        assert page._source_name("player.exe") == "player"
        assert page._source_name("Discord.exe") == "Discord"
        p2 = record_one(player_src, "after-p2")
        d2 = record_one(discord_src, "after-d2")
        p3 = record_one(player_src, "after-p3")
        assert [p1.title, p2.title, p3.title] == ["player 1", "player 2", "player 3"]
        assert all(s.source_id == "player.exe" for s in (p1, p2, p3))
        assert [d1.title, d2.title] == ["Discord 1", "Discord 2"]
        assert all(s.source_id == "Discord.exe" for s in (d1, d2))

        page.refresh()
        rows = dict(_session_rows(page))
        for session, expected in (
            (p1, "player 1"),
            (p2, "player 2"),
            (p3, "player 3"),
            (d1, "Discord 1"),
            (d2, "Discord 2"),
        ):
            assert expected in rows[session.id]
            assert ".exe" not in rows[session.id]

        # Explicit user overrides (including an explicit .exe name) still win.
        desktop.settings.update(source_names={"player.exe": "Custom Player"})
        assert page._source_name("player.exe") == "Custom Player"
        p4 = record_one(player_src, "override-custom")
        assert p4.title == "Custom Player 4"
        assert p4.source_id == "player.exe"

        desktop.settings.update(source_names={"player.exe": "player.exe"})
        assert page._source_name("player.exe") == "player.exe"
        p5 = record_one(player_src, "override-exe")
        assert p5.title == "player.exe 5"
        assert p5.source_id == "player.exe"
