"""Exercise History write, session end and index failures through real startup."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, current_thread

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from tests.shell import recorder
from tests.shell.test_recording_retention_quit import PCM, SOURCE, _wait_for

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import Retention
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows

OLD = "earlier-synthetic-history"
OLD_TEXT = "An earlier synthetic transcript."
FAILED = "The synthetic first line cannot be saved."
HEALTHY = "History is healthy again in this synthetic line."
DISPLACED = "This caption must never write to a replaced archive."
NOTICE = "History could not finish saving this session."


def probe(work: Path, case: str, *, reopening: bool) -> None:
    seed = recorder.seed_data_folder
    wrap = recorder._install_main_wrappers
    real_server = recorder.FakeServer
    open_archive = SqliteHistory.__init__
    file_info = Path.stat
    end_session = SqliteHistory.end_session
    index_chunk = SqliteHistory.index_search_chunk
    real_end_card = CaptionWindows.show_session_end
    servers: list[recorder.FakeServer] = []
    cards: list[bool] = []
    errors: list[Exception] = []
    fail = Event()
    hit = Event()
    indexed = Event()
    writer_opened = Event()
    displaced = Event()
    replacement_checked = Event()
    if case == "open" and not reopening:
        fail.set()
    data = work / "data"
    replacement = work / "replacement-history.db"
    now = datetime.now(UTC)
    timestamp = now.isoformat()

    def seed_profiles(path, *, settings=None, **kwargs) -> None:
        if reopening:
            return
        seed(
            path,
            settings={
                **(settings or {}),
                "history_enabled": True,
                "kept_session_notice_shown": case not in {"open", "write"},
                "source_chosen": True,
                "whole_system": True,
            },
            **kwargs,
        )
        archive = SqliteHistory(path / "history.db", rules=Retention(), now=now)
        try:
            archive.add_lines(
                SessionHeader(
                    OLD, timestamp, timestamp, "video", "lesson", "en", "", "", False
                ),
                [SessionLine(OLD, 1, timestamp, OLD_TEXT, "")],
            )
            if case == "write":
                archive._db.execute(
                    "CREATE TRIGGER synthetic_full_disk BEFORE INSERT ON lines "
                    f"WHEN NEW.original = '{FAILED}' "
                    "BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END;"
                )
        finally:
            archive.close()
        if case == "open":
            unrelated = SqliteHistory(replacement, rules=Retention(), now=now)
            unrelated.close()
        clips = ClipStore(path / "audio-clips.sqlite")
        clips.append(
            Recording("saved", OLD, 0, ClipMode.SENTENCE, "fixture", 0),
            [(0, flac(PCM))],
        )

    def observe_server() -> recorder.FakeServer:
        server = real_server()
        servers.append(server)
        return server

    def deny_statement(archive, action, name, run):
        def authorize(operation, subject, *_):
            return (
                sqlite3.SQLITE_DENY
                if (operation, subject) == (action, name)
                else sqlite3.SQLITE_OK
            )

        archive._db.set_authorizer(authorize)
        try:
            return run()
        finally:
            archive._db.set_authorizer(None)

    def writer_file_info(path: Path, *args, **kwargs):
        # Windows cannot rename the live SQLite handle. Return another real
        # archive's identity at this filesystem boundary while it is displaced.
        if (
            displaced.is_set()
            and current_thread().name == "history-store"
            and path == data / "history.db"
        ):
            replacement_checked.set()
            return file_info(replacement, *args, **kwargs)
        return file_info(path, *args, **kwargs)

    def open_with_fault(self, *args, **kwargs) -> None:
        writer_opening = case == "open" and current_thread().name == "history-store"
        if writer_opening and fail.is_set():
            hit.set()
            raise sqlite3.OperationalError("Synthetic error opening the History writer")
        open_archive(self, *args, **kwargs)
        if writer_opening:
            writer_opened.set()

    def end_with_fault(self, session_id: str, ended_at: str) -> None:
        if case == "end" and fail.is_set():
            hit.set()
            fail.clear()
            deny_statement(
                self,
                sqlite3.SQLITE_UPDATE,
                "sessions",
                lambda: end_session(self, session_id, ended_at),
            )
            return
        end_session(self, session_id, ended_at)

    def index_with_fault(self, *args, **kwargs) -> bool:
        matches = case == "index" and current_thread().name == "history-store"
        if matches and fail.is_set():
            hit.set()
            fail.clear()
            return deny_statement(
                self,
                sqlite3.SQLITE_TRANSACTION,
                "BEGIN",
                lambda: index_chunk(self, *args, **kwargs),
            )
        result = index_chunk(self, *args, **kwargs)
        if matches and hit.is_set():
            indexed.set()
        return result

    def observe_end(self, *, kept, excluded_sources) -> None:
        cards.append(bool(kept))
        real_end_card(self, kept=kept, excluded_sources=excluded_sources)

    def install(main_mod, log, state, *, on_exec, **kwargs) -> None:
        assert on_exec is not None

        def exercise(app: QApplication) -> None:
            try:
                interface = state["interface"]
                archive = interface.history_archive
                assert archive is not None
                assert archive.open_at(OLD, 1)[0].original == OLD_TEXT
                expected = archive.search_lines(HEALTHY)
                if reopening:
                    assert expected and expected[0].original == HEALTHY
                    if case in {"open", "write"}:
                        assert not archive.search_lines(FAILED)
                    return
                history = interface.history
                assert history is not None
                (server,) = servers

                def listening() -> bool:
                    return state["connection"].listening is not None

                _wait_for(
                    lambda: any(
                        hello.get("purpose", "listen") == "listen"
                        for hello in server.hellos
                    ),
                    "the real desktop did not start listening",
                )
                interface.hub.show(picker=False)
                interface.hub.window.go_to("home")

                def publish(key: str, original: str) -> None:
                    server.send_to_all(
                        {
                            "type": "caption_update",
                            "caption_id": key,
                            "source_id": SOURCE,
                            "kind": "finished",
                            "language": "en",
                            "languages_heard": ["en"],
                            "clauses": [{"original": original}],
                        }
                    )
                    window = interface.windows.windows[SOURCE]
                    _wait_for(
                        lambda: any(
                            caption.caption_id == key
                            for caption in window.canvas.lines_in_view()
                        ),
                        "the caption did not arrive in the real Caption window",
                    )

                shown = interface.windows.windows[SOURCE]
                notices: list[str] = []
                state["desktop"].home_notice.connect(notices.append)
                if case in {"open", "write"}:
                    if case == "open":
                        _wait_for(
                            hit.is_set,
                            "startup did not attempt its History writer connection",
                        )
                        assert not writer_opened.is_set()
                    publish("synthetic-failed", FAILED)
                    assert not shown.kept_notice.isVisible(), (
                        "the first-kept notice claimed a write that failed"
                    )
                    _wait_for(
                        lambda: (
                            shown.notice.isVisible() and shown.notice.text() == NOTICE
                        ),
                        "an archive open or write failure did not tell the learner",
                    )
                    assert not archive.search_lines(FAILED)
                    assert archive.session_count() == 1
                    assert not state["desktop"].settings.value.kept_session_notice_shown
                    if case == "open":
                        assert listening()
                        assert state["desktop"].settings.value.history_enabled
                        assert archive.open_at(OLD, 1)[0].original == OLD_TEXT
                        displaced.set()
                        fail.clear()
                        publish("synthetic-displaced", DISPLACED)
                        assert history.recorder.flush()
                        assert replacement_checked.is_set()
                        assert not writer_opened.is_set(), (
                            "the writer opened a different archive"
                        )
                        assert not archive.search_lines(DISPLACED)
                        displaced.clear()
                    publish("synthetic-recovered", HEALTHY)
                    if case == "open":
                        _wait_for(
                            writer_opened.is_set,
                            "the next save did not reopen History's writer",
                        )
                    _wait_for(
                        shown.kept_notice.isVisible,
                        "a healthy write did not acknowledge History",
                    )
                    assert archive.search_lines(HEALTHY)
                elif case == "end":
                    publish("synthetic-before-end", HEALTHY)
                    assert history.recorder.flush()
                    fail.set()
                    stop = interface.hub.home.findChild(QPushButton, "picker.stop.0")
                    assert stop is not None and stop.isVisible()
                    QTest.mouseClick(stop, Qt.MouseButton.LeftButton)
                    _wait_for(
                        hit.is_set, "the real Stop did not reach History’s writer"
                    )
                    _wait_for(
                        lambda: not listening(), "the caption connection did not stop"
                    )
                    assert history.recorder.flush()
                    _wait_for(
                        lambda: NOTICE in notices,
                        "Home did not show the failed archive status",
                    )
                    assert True not in cards, "a failed session end claimed it was kept"
                    assert archive.search_lines(HEALTHY)
                    start = interface.hub.home.findChild(QPushButton, "picker.start")
                    assert start is not None and start.isVisible()
                    before_start = len(server.hellos)
                    QTest.mouseClick(start, Qt.MouseButton.LeftButton)
                    _wait_for(
                        lambda: listening() and len(server.hellos) > before_start,
                        "the next listening session did not start",
                    )
                    publish("synthetic-after-end", HEALTHY)
                    assert history.recorder.flush()
                else:
                    fail.set()
                    publish("synthetic-before-index", HEALTHY)
                    _wait_for(hit.is_set, "the idle indexer did not exercise the fault")
                    assert archive.search_lines(HEALTHY)
                    publish("synthetic-after-index", HEALTHY)
                    assert history.recorder.flush()
                    _wait_for(
                        indexed.is_set,
                        "the index did not recover after a healthy write",
                    )
                    assert len(archive.search_lines(HEALTHY)) >= 2
                assert listening()
            except Exception as error:  # noqa: BLE001 - report after normal Quit
                errors.append(error)
            finally:
                on_exec(app)

        wrap(main_mod, log, state, on_exec=exercise, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_profiles)
        patch.setattr(recorder, "_install_main_wrappers", install)
        patch.setattr(recorder, "FakeServer", observe_server)
        patch.setattr(SqliteHistory, "__init__", open_with_fault)
        patch.setattr(Path, "stat", writer_file_info)
        patch.setattr(SqliteHistory, "end_session", end_with_fault)
        patch.setattr(SqliteHistory, "index_search_chunk", index_with_fault)
        patch.setattr(CaptionWindows, "show_session_end", observe_end)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if errors:
        print(f"History worker fixture: {errors[0]}", file=sys.stderr)
        raise errors[0]
    assert receipt["exit_code"] == 0
    if case == "open":
        unrelated = SqliteHistory(replacement, rules=Retention(), now=now)
        try:
            assert unrelated.session_count() == 0
        finally:
            unrelated.close()
    assert list(ClipStore(data / "audio-clips.sqlite").playback("saved")) == [
        (PCM.tobytes(), VAD_SAMPLE_RATE)
    ]


@pytest.mark.parametrize("case", ["open", "write", "end", "index"])
def test_history_worker_failure_does_not_claim_saved_and_recovers(
    tmp_path: Path, case: str
) -> None:
    for stage in ("first", "reopen"):
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "tests.shell.test_history_worker_failure",
                str(tmp_path),
                case,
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
    probe(Path(sys.argv[1]), sys.argv[2], reopening=sys.argv[3] == "reopen")
