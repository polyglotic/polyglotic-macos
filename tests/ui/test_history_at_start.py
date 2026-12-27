"""Check History initialization and recovery through the app's startup wiring."""

import json
import multiprocessing
import sys
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from multiprocessing.synchronize import Event
from pathlib import Path
from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore
from tests.ui.test_main_wiring import ChangingAppList, FakePipeline
from tests.ui.test_sample import sources_with_sample
from tests.ui_next.history_seed import history_archive, save_history

import polyglotic_desktop.main.boot as boot_module
from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory, history_path
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import new_interface, wire_history
from polyglotic_desktop.main.history_startup import release_archive_path
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.history_page import HistoryPage


@pytest.fixture
def local_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`history_path()` on every OS, pointed into the test's folder."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    path = history_path()
    assert tmp_path in path.parents
    return path


@pytest.fixture
def empty_archive(local_data: Path, _history_schema: bytes) -> Path:
    # Startup checks file identity when the worker joins the UI connection.
    local_data.parent.mkdir(parents=True)
    local_data.write_bytes(_history_schema)
    return local_data


def finished(source: SourceId, text: str) -> CaptionUpdate:
    language = Language("en")
    return CaptionUpdate(
        CaptionId(text),
        source,
        CaptionKind.FINISHED,
        (Clause(text),),
        language,
        (language,),
    )


def history_threads() -> int:
    return sum(t.name == "history-store" for t in threading.enumerate())


def test_off_by_default_the_start_builds_no_file_thread_or_subscription(
    qapp: QApplication, local_data: Path
) -> None:
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": False,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    desktop = DesktopApp(store, None, ChangingAppList())
    assert desktop.settings.value.history_enabled is False
    threads = history_threads()
    built = new_interface(desktop, store, None, per_app=True, history_start=None)
    built.windows.set_captioned([("Made-up player", SourceId("app-1"))])
    built.transcripts.apply(finished(SourceId("app-1"), "made-up finished line"))
    built.transcripts.show("Made-up player")
    assert built.history is None
    assert built.transcripts._finished_caption is None
    assert built.transcripts.kept is False
    assert built.hub.home.state._transcripts_kept is False
    assert built.hub.help._transcripts_kept() is False
    assert history_threads() == threads

    # The hidden gate is sampled only at startup: changing it cannot promise
    # storage which this run did not build.
    desktop.settings.update(history_enabled=True)
    assert built.transcripts.kept is False
    assert built.hub.home.state._transcripts_kept is False
    assert built.hub.help._transcripts_kept() is False
    assert built.history is None
    built.close()
    desktop.close()
    assert not local_data.exists() and not local_data.parent.exists()


def test_omitted_decision_keeps_archive_closed(
    qapp: QApplication, local_data: Path
) -> None:
    store = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    threads = history_threads()
    with (
        closing(DesktopApp(store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(desktop, store, None, per_app=True, archive_path=local_data)
        ) as built,
    ):
        assert desktop.settings.value.history_enabled is True
        assert built.history_archive is None
        assert built.history is None
        assert built.history_page is None
        assert built.transcripts._finished_caption is None
        assert not built.windows.recording_available
        assert not built.hub.settings.audio_clips.recording_available
        assert built.hub.settings.history_restart_note.isHidden()
        assert history_threads() == threads
        assert not local_data.exists()
    assert not local_data.exists()


def test_on_at_start_live_retention_changes_storage_and_all_retention_words(
    qapp: QApplication, empty_archive: Path
) -> None:
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    history = built.history
    assert history is not None
    built.windows.set_captioned([("Made-up player", SourceId("app-1"))])
    built.transcripts.show("Made-up player")
    desktop.set_connection(ConnectionState.PLUS_ENDED)

    def assert_words(kept: bool) -> None:
        assert built.transcripts.kept is kept
        assert built.hub.home.state._transcripts_kept is kept
        assert built.hub.help._transcripts_kept() is kept
        built.hub.help.refresh()
        help_words = " ".join(fix.text() for fix in built.hub.help.fixes.values())
        if kept:
            assert (
                "words, lookups and sessions stay until you delete them" in help_words
            )
            assert (
                "words, lookups and transcripts stay"
                in built.hub.home.state.detail.text()
            )
        else:
            restored = (
                "Get Plus on Account, and captions start again by themselves. "
                "Your words and lookups stay; a transcript is gone when you quit, "
                "unless you save it."
            )
            assert restored in help_words
            assert "Your words and lookups stay" in built.hub.home.state.detail.text()

    assert_words(True)
    built.transcripts.apply(finished(SourceId("app-1"), "kept forever"))
    assert history.recorder.flush()

    desktop.settings.update(history_keep_for=KeepFor.NEVER.value)
    assert_words(False)
    built.transcripts.apply(finished(SourceId("app-1"), "not kept"))
    assert history.recorder.flush()

    desktop.settings.update(history_keep_for=KeepFor.FOREVER.value)
    assert_words(True)
    built.transcripts.apply(finished(SourceId("app-1"), "kept again"))
    assert history.recorder.flush()

    # A gate flip is deferred to the next start, while live retention remains.
    desktop.settings.update(history_enabled=False)
    assert_words(True)
    built.transcripts.apply(finished(SourceId("app-1"), "kept after gate flip"))
    assert history.recorder.flush()
    built.close()
    desktop.close()

    archive = history_archive(empty_archive)
    try:
        assert archive._db.execute("SELECT original FROM lines").fetchall() == [
            ("kept forever",),
            ("kept again",),
            ("kept after gate flip",),
        ]
    finally:
        archive.close()


def test_separate_profile_owns_history_and_flushes_an_open_transcript_on_quit(
    qapp: QApplication, local_data: Path, tmp_path: Path
) -> None:
    store = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    desktop = DesktopApp(store, None, ChangingAppList())
    path = tmp_path / "trial" / "history.db"
    built = new_interface(
        desktop,
        store,
        None,
        per_app=True,
        archive_path=path,
        history_start=KeepFor.FOREVER,
    )
    assert built.history is not None and built.history_page is not None
    source = SourceId("app-1")
    built.windows.set_captioned([("Made-up player", source)])
    built.transcripts.apply(finished(source, "Made-up transcript"))
    built.windows.set_captioned([])
    built.history.finish_session()
    assert built.history.recorder.flush()
    header = built.history_page.archive.list_sessions()[0]
    assert built.history_page.open_session(header.id)
    session = built.history_page.session
    assert session is not None
    session.title.setText("Renamed before quitting")
    session.title.setModified(True)
    built.close()
    desktop.close()
    assert not local_data.exists()

    archive = history_archive(path)
    try:
        assert archive.list_sessions()[0].title == "Renamed before quitting"
        assert archive.open_at(header.id, 0)[0].original == "Made-up transcript"
    finally:
        archive.close()


def test_switched_on_every_apps_lines_are_kept_through_the_real_wiring(
    qapp: QApplication, empty_archive: Path
) -> None:
    store = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    zoom = PlayingApp(30, "Zoom.exe", True, SourceCategory.CALL, "Zoom")
    player = PlayingApp(40, "player.exe", True, SourceCategory.VIDEO)
    other_process = PlayingApp(41, "player.exe", True, SourceCategory.GAME)
    apps = ChangingAppList(zoom, player, other_process)
    desktop = DesktopApp(store, None, apps)
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    history = built.history
    assert history is not None
    sources = sources_with_sample(FakePipeline(), apps)
    sources.follow(AppSettings(whole_system=False, apps=("Zoom.exe", "player.exe")))
    meeting, video = sources.app_id("Zoom.exe"), sources.app_id("player.exe")
    tick = wire_history(history, sources, desktop)
    assert tick.isActive()
    built.transcripts.apply(finished(meeting, "made-up words from Zoom"))
    built.transcripts.apply(finished(video, "made-up words of the video"))
    assert history.recorder.flush()
    built.close()
    desktop.close()
    archive = history_archive(empty_archive)
    try:
        rows = archive._db.execute(
            "SELECT s.app_category, s.source_id, l.original FROM lines l"
            " JOIN sessions s ON s.id = l.session_id"
        ).fetchall()
        assert sorted(rows) == [
            ("other", "Zoom.exe", "made-up words from Zoom"),
            ("video", "player.exe", "made-up words of the video"),
        ]
        kinds = sorted((h.app_category, h.source_id) for h in archive.list_sessions())
        assert kinds == [("other", "Zoom.exe"), ("video", "player.exe")]
    finally:
        archive.close()


def test_empty_history_start_button_sends_one_production_captioning_command(
    qapp: QApplication,
    empty_archive: Path,
) -> None:
    store = MemorySettingsStore(
        {"learning": "zh", "history_enabled": True, "whole_system": False}
    )
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    page = built.hub.window.findChild(HistoryPage)
    assert page is not None and page.empty.isVisibleTo(page)
    changes: list[bool] = []
    desktop.settings.changed.connect(
        lambda: changes.append(desktop.settings.value.whole_system)
    )

    page.start_captioning.click()

    assert changes == [True]
    built.close()
    desktop.close()


def test_history_page_choices_reach_the_recorder_through_real_wiring(
    qapp: QApplication, empty_archive: Path
) -> None:
    store = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    player = PlayingApp(40, "player.exe", True, SourceCategory.VIDEO)
    apps = ChangingAppList(player)
    desktop = DesktopApp(store, None, apps)
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    history = built.history
    assert history is not None
    page = built.hub.window.findChild(HistoryPage)
    assert page is not None
    sources = sources_with_sample(FakePipeline(), apps)
    sources.follow(AppSettings(whole_system=False, apps=("player.exe",)))
    wire_history(history, sources, desktop)
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    assert desktop.settings.value.history_keep_for == KeepFor.NEVER.value
    built.transcripts.apply(
        finished(sources.app_id("player.exe"), "made-up words after Don't keep")
    )
    assert history.recorder.flush()

    built.close()
    desktop.close()
    archive = history_archive(empty_archive)
    try:
        assert archive.list_sessions() == []
    finally:
        archive.close()


def test_keep_them_preserves_the_whole_archive_after_reopen(
    qapp: QApplication, local_data: Path, tmp_path: Path
) -> None:
    settings_path = tmp_path / "settings.json"
    _seed_history_settings(
        settings_path, KeepFor.FOREVER, history_never_keep_from=("game-before.exe",)
    )

    def header(number: int) -> SessionHeader:
        started = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=number)
        return SessionHeader(
            f"old-{number}",
            started.isoformat(),
            (started + timedelta(minutes=1)).isoformat(),
            "video",
            "synthetic-player.exe",
            "en",
            "",
            "",
            False,
        )

    expected: dict[str, str] = {}
    with closing(
        history_archive(
            rules=Retention(KeepFor.FOREVER, frozenset({"game-before.exe"}))
        )
    ) as seed:
        for number in range(1001):
            old = header(number)
            text = f"synthetic archived words {number}"
            seed.add_lines(
                old,
                [SessionLine(old.id, 1, old.started_at, text, "")],
            )
            expected[old.id] = text
        save_history(seed, local_data)

    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    try:
        history = built.history
        page = built.hub.window.findChild(HistoryPage)
        assert history is not None and page is not None

        archive = built.history_archive
        assert archive is not None

        queued = header(1001)
        queued_text = "synthetic words queued before Keep them"
        history.recorder.write(
            queued,
            [SessionLine(queued.id, 1, queued.started_at, queued_text, "")],
        )
        expected[queued.id] = queued_text
        page.refresh()
        visible = archive.list_sessions(limit=1000)
        assert len(visible) == 1000
        assert all(row.id != "old-0" for row in visible)

        page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
        assert page.keep_question.isVisibleTo(page)
        page.keep_existing.click()
        for _ in range(100):
            qapp.processEvents()
            if desktop.settings.value.history_keep_for == KeepFor.NEVER.value:
                break
            threading.Event().wait(0.01)
        assert desktop.settings.value.history_keep_for == KeepFor.NEVER.value
        assert desktop.settings.value.history_never_keep_from == ("game-before.exe",)

        store.flush()
    finally:
        built.close()
        desktop.close()
        store.close()

    reopened_store = JsonSettingsStore(settings_path)
    reopened_desktop = DesktopApp(reopened_store, None, ChangingAppList())
    reopened = new_interface(
        reopened_desktop,
        reopened_store,
        None,
        per_app=True,
        history_start=KeepFor.NEVER,
    )
    try:
        assert reopened_desktop.settings.value.history_keep_for == KeepFor.NEVER.value
        reopened_archive = reopened.history_archive
        reopened_history = reopened.history
        assert reopened_archive is not None and reopened_history is not None
        rows = reopened_archive.list_sessions(limit=2000)
        assert len(rows) == len(expected)
        assert all(row.keep for row in rows)
        assert {
            row.id: reopened_archive.open_at(row.id, 0, limit=1)[0].original
            for row in rows
        } == expected
        assert (
            reopened_archive.open_at("old-0", 0, limit=1)[0].original
            == expected["old-0"]
        )

        excluded = header(1002)
        reopened_history.recorder.write(
            excluded,
            [SessionLine(excluded.id, 1, excluded.started_at, "excluded words", "")],
        )
        assert reopened_history.recorder.flush()
        assert all(
            row.id != excluded.id for row in reopened_archive.list_sessions(limit=2000)
        )
    finally:
        reopened.close()
        reopened_desktop.close()
        reopened_store.close()


def _seed_history_settings(path: Path, keep_for: KeepFor, **choices: object) -> None:
    # Build the initial profile in memory. The app must still read and
    # persist the real file so a fresh store can check the committed choice.
    store = MemorySettingsStore()
    Settings(store).update(
        learning="zh",
        history_enabled=True,
        history_keep_for=keep_for.value,
        **choices,
    )
    path.write_text(json.dumps(store.load()), encoding="utf-8")


def _add_player_session(
    archive: SqliteHistory, session_id: str, text: str, *, kept: bool
) -> SessionHeader:
    stamp = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
    # Leave both kept and unkept sessions open so startup must recover
    # the full batch without changing which rows a later Delete removes.
    header = SessionHeader(
        session_id, stamp, None, "video", "synthetic-player.exe", "en", "", "", kept
    )
    archive.add_lines(header, [SessionLine(session_id, 1, stamp, text, "")])
    return header


def _hold_keep(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[threading.Event, threading.Event]:
    """Pause the worker after it claims Keep but before it changes the archive."""
    claimed = threading.Event()
    release = threading.Event()
    actual_mark = SqliteHistory.set_all_sessions_kept

    def gated_mark(archive: SqliteHistory) -> bool:
        claimed.set()
        assert release.wait(5)
        return actual_mark(archive)

    monkeypatch.setattr(SqliteHistory, "set_all_sessions_kept", gated_mark)
    return claimed, release


@contextmanager
def _pending_archive(path: Path) -> Iterator[SqliteHistory]:
    # The pending operation and its recovery need the same real profile.
    with closing(history_archive()) as seed:
        yield seed
        save_history(seed, path)


def test_claimed_keep_stays_pending_until_commit(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_path = tmp_path / "claimed-settings.json"
    _seed_history_settings(settings_path, KeepFor.FOREVER)
    with _pending_archive(local_data) as seeded:
        old = _add_player_session(
            seeded, "claimed-old", "claimed invented words", kept=False
        )

    claimed, release = _hold_keep(monkeypatch)
    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    assert built.recovered_orphans == {old.id}
    page = built.hub.window.findChild(HistoryPage)
    assert page is not None
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    page.keep_existing.click()
    assert claimed.wait(5)

    page._keep_deadline.timeout.emit()
    built.hub.settings.keep_for.setCurrentIndex(
        built.hub.settings.keep_for.findData(KeepFor.DAYS_7)
    )
    built.hub.settings.keep_for.activated.emit(
        built.hub.settings.keep_for.currentIndex()
    )
    assert page.keep_for.currentData() is KeepFor.NEVER
    assert built.hub.settings.keep_for.currentData() is KeepFor.NEVER
    desktop.settings.update(
        history_never_keep_from=("newer-game.exe",), window_theme="dark"
    )
    qapp.processEvents()
    assert page.keep_for.currentData() is KeepFor.NEVER
    assert not page.keep_for.isEnabled()
    assert not page.keep_existing.isEnabled()
    assert not page.delete_existing.isEnabled()
    assert desktop.settings.value.history_keep_for == KeepFor.FOREVER.value

    release.set()
    for _ in range(100):
        qapp.processEvents()
        if desktop.settings.value.history_keep_for == KeepFor.NEVER.value:
            break
        threading.Event().wait(0.01)
    assert desktop.settings.value.history_keep_for == KeepFor.NEVER.value
    assert page.keep_for.isEnabled()
    assert built.hub.settings.keep_for.currentData() is KeepFor.NEVER
    store.flush()
    built.close()
    desktop.close()
    store.close()

    reopened_store = JsonSettingsStore(settings_path)
    reopened = Settings(reopened_store)
    assert reopened.value.history_never_keep_from == ("newer-game.exe",)
    assert reopened.value.window_theme == "dark"
    assert reopened.value.history_keep_for == KeepFor.NEVER.value
    archive = history_archive(local_data)
    assert archive.open_at(old.id, 0)[0].original == "claimed invented words"
    assert archive.list_sessions()[0].keep
    archive.close()
    reopened_store.close()


def test_close_while_keep_is_pending_leaves_a_consistent_archive(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_path = tmp_path / "closing-settings.json"
    _seed_history_settings(settings_path, KeepFor.FOREVER)
    with _pending_archive(local_data) as seeded:
        old = _add_player_session(
            seeded, "closing-old", "closing invented words", kept=False
        )

    claimed, release = _hold_keep(monkeypatch)
    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
    )
    assert built.recovered_orphans == {old.id}
    page = built.hub.window.findChild(HistoryPage)
    assert page is not None
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    page.keep_existing.click()
    assert claimed.wait(5)

    closed = threading.Event()

    def release_during_close() -> None:
        threading.Event().wait(0.05)
        release.set()
        closed.set()

    releaser = threading.Thread(target=release_during_close)
    releaser.start()
    built.close()
    releaser.join()
    assert closed.is_set()
    assert desktop.settings.value.history_keep_for == KeepFor.NEVER.value
    desktop.close()
    store.close()
    qapp.processEvents()

    reopened_store = JsonSettingsStore(settings_path)
    assert Settings(reopened_store).value.history_keep_for == KeepFor.NEVER.value
    archive = SqliteHistory(local_data, rules=Retention(KeepFor.NEVER))
    assert archive.list_sessions()[0].keep
    assert archive.open_at(old.id, 0)[0].original == "closing invented words"
    archive.close()
    reopened_store.close()


@pytest.mark.parametrize("delete_fails", [False, True])
def test_close_drains_pending_delete_before_qt_completion(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    delete_fails: bool,
) -> None:
    """Interface.close owns the worker result even before Qt delivers its signal."""
    settings_path = tmp_path / f"closing-delete-{delete_fails}.json"
    _seed_history_settings(settings_path, KeepFor.DAYS_30)
    with _pending_archive(local_data) as seeded:
        for row_id, kept in (("closing-unkept", False), ("closing-kept", True)):
            _add_player_session(seeded, row_id, f"{row_id} words", kept=kept)
        if delete_fails:
            seeded._db.execute(
                "CREATE TRIGGER fail_closing_delete BEFORE DELETE ON sessions "
                "WHEN OLD.keep=0 BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
            )
            seeded._db.commit()

    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(
        desktop, store, None, per_app=True, history_start=KeepFor.DAYS_30
    )
    assert built.recovered_orphans == {"closing-unkept", "closing-kept"}
    page = built.hub.window.findChild(HistoryPage)
    assert page is not None
    page.delete_existing.click()

    # Closing joins the recorder before the queued _delete_finished signal runs.
    built.close()
    desktop.close()
    store.close()

    reopened_store = JsonSettingsStore(settings_path)
    expected_choice = KeepFor.DAYS_30 if delete_fails else KeepFor.NEVER
    assert Settings(reopened_store).value.history_keep_for == expected_choice.value
    archive = SqliteHistory(local_data, rules=Retention(expected_choice))
    expected_rows = (
        {"closing-unkept", "closing-kept"} if delete_fails else {"closing-kept"}
    )
    rows = archive.list_sessions()
    assert {row.id for row in rows} == expected_rows
    assert {row.id for row in rows if row.keep} == {"closing-kept"}
    archive.close()
    reopened_store.close()


@pytest.fixture(scope="module")
def _unmarked_archive_image() -> bytes:
    """Share the 1,002-session base archive image across failure variants."""
    with closing(history_archive()) as seeded:
        for number in range(1_001):
            _add_player_session(
                seeded,
                f"unmarked-{number}",
                f"unmarked invented words {number}",
                kept=False,
            )
        _add_player_session(
            seeded, "kept-control", "kept control invented words", kept=True
        )
        assert not seeded.index_search_chunk(10_000)
        assert not seeded._db.in_transaction
        return seeded._db.serialize()


@pytest.mark.parametrize("failure_during_keep", [True, False], ids=["keep", "delete"])
def test_failed_keep_then_delete_respects_kept_rows_after_reopen(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    _unmarked_archive_image: bytes,
    failure_during_keep: bool,
) -> None:
    saved_choice = KeepFor.FOREVER if failure_during_keep else KeepFor.DAYS_30
    kept_label = (
        pc_or_mac(
            "On this PC only · Kept until you delete them",
            "On this Mac only · Kept until you delete them",
        )
        if failure_during_keep
        else pc_or_mac("On this PC only", "On this Mac only")
    )
    settings_path = tmp_path / "failed-then-delete-settings.json"
    _seed_history_settings(settings_path, saved_choice)
    with closing(history_archive()) as seeded:
        seeded._db.deserialize(_unmarked_archive_image)
        if failure_during_keep:
            seeded._db.execute(
                "CREATE TRIGGER fail_keep BEFORE UPDATE OF keep ON sessions "
                "WHEN NEW.keep=1 BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
            )
        else:
            seeded._db.execute(
                "CREATE TRIGGER fail_delete AFTER DELETE ON sessions "
                "WHEN OLD.id='unmarked-500' "
                "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
            )
        seeded._db.commit()
        save_history(seeded, local_data)

    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(
        desktop, store, None, per_app=True, history_start=saved_choice
    )
    expected_ids = {*(f"unmarked-{number}" for number in range(1_001)), "kept-control"}
    assert built.recovered_orphans == expected_ids
    page = built.hub.window.findChild(HistoryPage)
    assert page is not None
    assert page.kept.text() == kept_label
    assert built.hub.settings.keep_for.currentText() == "Until you delete them"
    if failure_during_keep:
        page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
        page.keep_existing.click()
    else:
        page.delete_existing.click()
    for _ in range(100):
        qapp.processEvents()
        if page.keep_for.isEnabled():
            break
        threading.Event().wait(0.01)
    assert page.keep_for.currentData() is KeepFor.FOREVER
    assert built.hub.settings.keep_for.currentData() is KeepFor.FOREVER
    assert page.kept.text() == kept_label
    assert built.hub.settings.keep_for.currentText() == "Until you delete them"
    assert desktop.settings.value.history_keep_for == saved_choice.value
    assert page.delete_existing.isEnabled()

    store.flush()
    check_settings = JsonSettingsStore(settings_path)
    assert Settings(check_settings).value.history_keep_for == saved_choice.value
    check_settings.close()
    # The failed transaction leaves the same complete archive on disk.
    check = SqliteHistory(local_data, rules=Retention(saved_choice))
    rows = check.list_sessions(limit=2_000)
    assert len(rows) == 1_002
    assert {row.id for row in rows} == expected_ids
    assert all(row.ended_at == row.started_at for row in rows)
    assert {row.id for row in rows if row.keep} == {"kept-control"}
    assert [line.session_id for line in check.search_lines("words 500")] == [
        "unmarked-500"
    ]
    if not failure_during_keep:
        check._db.execute("DROP TRIGGER fail_delete")
        check._db.commit()
    check.close()

    if failure_during_keep:
        assert page.keep_question.isHidden()
        page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    page.delete_existing.click()
    for _ in range(100):
        qapp.processEvents()
        if desktop.settings.value.history_keep_for == KeepFor.NEVER.value:
            break
        threading.Event().wait(0.01)
    assert desktop.settings.value.history_keep_for == KeepFor.NEVER.value
    assert page.kept.text() == pc_or_mac(
        "On this PC only · Not kept", "On this Mac only · Not kept"
    )
    assert built.hub.settings.keep_for.currentText() == "Don't keep"
    assert built.history is not None
    assert built.history.recorder.flush()
    store.flush()
    built.close()
    desktop.close()
    store.close()

    reopened_store = JsonSettingsStore(settings_path)
    assert Settings(reopened_store).value.history_keep_for == KeepFor.NEVER.value
    archive = SqliteHistory(local_data, rules=Retention(KeepFor.NEVER))
    rows = archive.list_sessions()
    assert [(row.id, row.keep) for row in rows] == [("kept-control", True)]
    assert archive.open_at("kept-control", 0)[0].original == (
        "kept control invented words"
    )
    assert [line.session_id for line in archive.search_lines("invented")] == [
        "kept-control"
    ]
    archive.close()
    reopened_store.close()


def test_keep_them_serializes_with_search_indexing(
    qapp: QApplication,
    empty_archive: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timeout = 3.0  # Seconds per wait, short of the unclaimed Keep deadline.
    indexing = threading.Event()
    release = threading.Event()
    expired = threading.Event()
    calls: list[tuple[str, threading.Thread]] = []
    index_chunk = SqliteHistory.index_search_chunk
    mark_all = SqliteHistory.set_all_sessions_kept

    def gated_index(archive: SqliteHistory) -> bool:
        # The writer can also idle once at startup, before the first caption.
        if (
            archive.path != empty_archive
            or indexing.is_set()
            or not archive.session_count()
        ):
            return index_chunk(archive)
        indexing.set()
        if not release.wait(timeout):
            expired.set()
        more = index_chunk(archive)
        if not more:  # A busy chunk can yield without indexing the line.
            calls.append(("indexed", threading.current_thread()))
        return more

    def observed_mark(archive: SqliteHistory) -> bool:
        if archive.path == empty_archive:
            calls.append(("keep started", threading.current_thread()))
        return mark_all(archive)

    settings_path = tmp_path / "indexing-settings.json"
    _seed_history_settings(
        settings_path, KeepFor.FOREVER, kept_session_notice_shown=True
    )

    player = PlayingApp(40, "player.exe", True, SourceCategory.VIDEO)
    apps = ChangingAppList(player)
    with (
        monkeypatch.context() as patch,
        closing(JsonSettingsStore(settings_path)) as store,
        closing(DesktopApp(store, None, apps)) as desktop,
        closing(
            new_interface(
                desktop, store, None, per_app=True, history_start=KeepFor.FOREVER
            )
        ) as built,
    ):
        history = built.history
        page = built.history_page
        archive = built.history_archive
        assert history is not None and page is not None and archive is not None
        recorder = history.recorder
        sources = sources_with_sample(FakePipeline(), apps)
        sources.follow(AppSettings(whole_system=False, apps=("player.exe",)))
        wire_history(history, sources, desktop)
        source = sources.app_id("player.exe")
        built.hub.open_caption_settings("keep_sessions")
        qapp.processEvents()
        setting = built.hub.settings.keep_for
        assert setting.isVisible() and setting.currentData() is KeepFor.FOREVER

        patch.setattr(SqliteHistory, "index_search_chunk", gated_index)
        patch.setattr(SqliteHistory, "set_all_sessions_kept", observed_mark)
        try:
            text = "Synthetic words waiting for indexing"
            built.transcripts.apply(finished(source, text))
            assert indexing.wait(timeout)
            (saved,) = archive.list_sessions()
            assert not saved.keep
            transcript = archive.open_at(saved.id, 0)
            assert [line.original for line in transcript] == [text]

            QTest.keyClick(setting, Qt.Key.Key_End)
            qapp.processEvents()
            assert page.keep_for.currentData() is KeepFor.NEVER
            assert page.keep_existing.isVisible() and page.keep_existing.isEnabled()
            assert desktop.settings.value.history_keep_for == KeepFor.FOREVER.value

            queued = recorder._queue.qsize()
            QTest.mouseClick(page.keep_existing, Qt.MouseButton.LeftButton)
            assert recorder._queue.qsize() == queued + 1
            qapp.processEvents()
            pending = page._pending_keep
            assert pending is not None and not pending.running() and not pending.done()
            assert page._keep_deadline.remainingTime() > 0
            assert not page.keep_existing.isEnabled()
            assert desktop.settings.value.history_keep_for == KeepFor.FOREVER.value
            assert (
                AppSettings.from_stored(store.load()).history_keep_for
                == KeepFor.FOREVER.value
            )
            assert history.live_keep_choice(source) is KeepFor.FOREVER
            assert archive.get_session(saved.id) == saved
            assert not calls
        finally:
            release.set()

        assert recorder.flush(timeout)
        qapp.processEvents()
        assert not expired.is_set()
        assert not pending.cancelled() and pending.result(timeout=0)
        assert page._pending_keep is None
        assert not page._keep_deadline.isActive()
        assert page.keep_for.isEnabled() and page.keep_question.isHidden()
        assert desktop.settings.value.history_keep_for == KeepFor.NEVER.value
        assert history.live_keep_choice(source) is KeepFor.NEVER

    with (
        closing(JsonSettingsStore(settings_path)) as restored,
        closing(DesktopApp(restored, None, ChangingAppList())) as app,
        closing(
            new_interface(
                app, restored, None, per_app=True, history_start=KeepFor.NEVER
            )
        ) as restarted,
    ):
        assert app.settings.value.history_keep_for == KeepFor.NEVER.value
        reopened = restarted.history_archive
        assert reopened is not None and reopened.rules.keep_for is KeepFor.NEVER
        rows = reopened.list_sessions()
        # A false success can leave this transcript readable but unmarked.
        assert [(row.id, row.keep) for row in rows] == [(saved.id, True)]
        assert reopened.open_at(saved.id, 0) == transcript

    assert calls == [("indexed", recorder._thread), ("keep started", recorder._thread)]


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows-only legacy %LOCALAPPDATA%\\Polyglotic\\history.db relocation",
)
def test_new_interface_relocates_legacy_windows_archive_before_opening(
    qapp: QApplication, local_data: Path, tmp_path: Path
) -> None:
    legacy = tmp_path / "Polyglotic" / "history.db"
    at = datetime.now(UTC).isoformat()
    legacy_store = SqliteHistory(legacy, rules=Retention(KeepFor.FOREVER))
    legacy_store.add_lines(
        SessionHeader("legacy-1", at, at, "other", "Old source", "", "", "", False),
        [SessionLine("legacy-1", 1, at, "Legacy Windows caption.", "")],
    )
    legacy_store.close()
    assert not local_data.exists()

    settings_store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    with (
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is not None
        assert built.history_archive.path == local_data
        assert local_data.is_file()
        assert not legacy.exists()
        assert [
            line.original for line in built.history_archive.open_at("legacy-1", 1)
        ] == ["Legacy Windows caption."]


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows-only legacy %LOCALAPPDATA%\\Polyglotic\\history.db relocation",
)
def test_new_interface_falls_back_to_legacy_windows_archive_on_relocation_error(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy = tmp_path / "Polyglotic" / "history.db"
    at = datetime.now(UTC).isoformat()
    legacy_store = SqliteHistory(legacy, rules=Retention(KeepFor.FOREVER))
    legacy_store.add_lines(
        SessionHeader("kept-pre-020", at, at, "other", "Old source", "", "", "", True),
        [SessionLine("kept-pre-020", 1, at, "Kept before 0.2.0.", "")],
    )
    legacy_store.close()
    assert not local_data.exists()

    real_rename = Path.rename
    block_rename = True

    def transient_permission_error(self: Path, dest: Path) -> Path:
        if block_rename and self == legacy:
            raise PermissionError("transient lock on legacy archive")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", transient_permission_error)

    settings_store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    # Launch 1: relocation fails -> falls back to legacy, never creates empty target DB.
    with (
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is not None
        assert built.history_archive.path == legacy
        assert not local_data.exists()
        assert [
            line.original for line in built.history_archive.open_at("kept-pre-020", 1)
        ] == ["Kept before 0.2.0."]
    assert not local_data.exists()

    # Launch 2: lock cleared -> relocates legacy into Polyglotic Data\history.db.
    block_rename = False
    with (
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is not None
        assert built.history_archive.path == local_data
        assert local_data.is_file()
        assert not legacy.exists()
        assert [
            line.original for line in built.history_archive.open_at("kept-pre-020", 1)
        ] == ["Kept before 0.2.0."]


def _seed_two_session_wal_legacy(
    staging: Path, legacy: Path, *, heard_word_id: str | None = None
) -> None:
    """Create a legacy archive with s1-ckpt in DB and s1-wal only in its WAL."""
    at = datetime.now(UTC).isoformat()
    writer = SqliteHistory(staging, rules=Retention(KeepFor.FOREVER))
    writer.add_lines(
        SessionHeader("s1-ckpt", at, at, "other", "Old source", "", "", "", True),
        [SessionLine("s1-ckpt", 1, at, "Checkpointed before 0.2.0.", "")],
    )
    if heard_word_id is not None:
        writer.add_heard("s1-ckpt", [(heard_word_id, 1)])
    writer._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    reader = SqliteHistory(staging, rules=Retention(KeepFor.FOREVER))
    reader._db.execute("BEGIN")
    reader._db.execute("SELECT COUNT(*) FROM sessions").fetchone()
    writer._db.execute("PRAGMA wal_autocheckpoint = 0")
    writer.add_lines(
        SessionHeader("s1-wal", at, at, "other", "Old source", "", "", "", True),
        [SessionLine("s1-wal", 1, at, "Uncheckpointed WAL before 0.2.0.", "")],
    )
    legacy.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        src = staging.with_name(f"{staging.name}{suffix}")
        assert src.is_file()
        legacy.with_name(f"{legacy.name}{suffix}").write_bytes(src.read_bytes())
    reader._db.execute("ROLLBACK")
    reader.close()
    writer.close()


def _start_channel(store: bool) -> boot_module.FirstCopy:
    package = "Polyglotic.Polyglotic_1234567890abc" if store else None
    host = replace(boot_module.os_adapters(), store_package=lambda: package)
    with patch.object(boot_module, "os_adapters", return_value=host):
        copy = boot_module.this_copy([])
    assert copy is not None
    return copy


def _pause_before_wal_cleanup(
    target: Path, store: bool, paused: Event, resume: Event
) -> None:
    """Stop the first launch after its state checks, before its first unlink."""
    copy = _start_channel(store)
    wal = target.with_name("history.db-wal")

    def barrier(event: str, args: tuple[object, ...]) -> None:
        if event == "os.remove" and args[0] == str(wal) and not paused.is_set():
            paused.set()
            assert resume.wait(60)

    sys.addaudithook(barrier)
    try:
        assert release_archive_path(target.parent, private_profile=False) == target
    finally:
        copy.lock.release()


@pytest.mark.windows_only
@pytest.mark.parametrize(
    "store_first", [False, True], ids=["direct-first", "store-first"]
)
def test_overlapping_channels_preserve_checkpointed_and_wal_only_sessions(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    store_first: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    legacy = tmp_path / "Polyglotic" / "history.db"
    _seed_two_session_wal_legacy(tmp_path / "seed" / "history.db", legacy)
    ctx = multiprocessing.get_context("spawn")
    paused, resume = ctx.Event(), ctx.Event()
    owner = ctx.Process(
        target=_pause_before_wal_cleanup, args=(local_data, store_first, paused, resume)
    )
    owner.start()
    try:
        assert paused.wait(30), owner.exitcode
        contender = _start_channel(not store_first)
        try:
            selected = release_archive_path(local_data.parent, private_profile=False)
        finally:
            contender.lock.release()
    finally:
        resume.set()
        owner.join(30)
        if owner.is_alive():
            owner.kill()
            owner.join()
    assert owner.exitcode == 0
    assert local_data.is_file() and not legacy.exists()
    with closing(
        SqliteHistory(local_data, rules=Retention(), existing=True)
    ) as reopened:
        assert sorted((s.id, s.keep) for s in reopened.list_sessions()) == [
            ("s1-ckpt", True),
            ("s1-wal", True),
        ]
        assert [line.original for line in reopened.open_at("s1-ckpt", 1)] == [
            "Checkpointed before 0.2.0."
        ]
        assert [line.original for line in reopened.open_at("s1-wal", 1)] == [
            "Uncheckpointed WAL before 0.2.0."
        ]

    # A timeout remains unavailable even if the other launch finishes before
    # the release reaches new_interface. Only the next launch may retry.
    assert selected is None
    settings = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    with (
        caplog.at_level("WARNING"),
        closing(DesktopApp(settings, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings,
                None,
                True,
                archive_path=selected,
                history_start=KeepFor.FOREVER,
            )
        ) as ui,
    ):
        assert ui.history_archive is None
        assert not ui.windows.recording_available
        assert "History is unavailable on this launch" in caplog.text


@pytest.mark.windows_only
def test_moved_legacy_fallback_cannot_be_recreated_before_interface_open(
    qapp: QApplication, local_data: Path, tmp_path: Path
) -> None:
    legacy = tmp_path / "Polyglotic" / "history.db"
    _seed_two_session_wal_legacy(tmp_path / "seed" / "history.db", legacy)
    # A Windows handle denies the first rename. Once released, the other
    # channel can complete migration while this one is preparing its UI.
    with legacy.open("rb"):
        selected = release_archive_path(local_data.parent, private_profile=False)
        assert selected == legacy
    assert release_archive_path(local_data.parent, private_profile=False) == local_data
    settings = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    with (
        closing(DesktopApp(settings, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings,
                None,
                True,
                archive_path=selected,
                history_start=KeepFor.FOREVER,
            )
        ) as ui,
    ):
        assert ui.history_archive is None
        assert not legacy.exists()
        assert local_data.is_file()


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows-only legacy %LOCALAPPDATA%\\Polyglotic\\history.db relocation",
)
def test_new_interface_reunites_resumed_wal_on_relocation_error_and_recovers(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    legacy = tmp_path / "Polyglotic" / "history.db"
    _seed_two_session_wal_legacy(tmp_path / "staging" / "history.db", legacy)

    local_data.parent.mkdir(parents=True)
    marker = local_data.with_name(".relocating-history")
    marker.write_bytes(b"")
    legacy.with_name("history.db-shm").rename(local_data.with_name("history.db-shm"))
    legacy.with_name("history.db-wal").rename(local_data.with_name("history.db-wal"))
    assert not local_data.exists()

    real_rename = Path.rename
    block_legacy = True

    def blocked_legacy_rename(self: Path, dest: Path) -> Path:
        if block_legacy and self == legacy:
            raise PermissionError("transient lock on legacy archive")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", blocked_legacy_rename)

    settings_store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    now = datetime.now(UTC).isoformat()
    # Launch 2: resumed move fails -> reunites WAL with legacy, opens both sessions, saves s2-kept.
    with (
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is not None
        assert built.history_archive.path == legacy
        assert not local_data.exists()
        assert not marker.exists()
        assert not local_data.with_name("history.db-wal").exists()
        assert {row.id for row in built.history_archive.list_sessions()} == {
            "s1-ckpt",
            "s1-wal",
        }
        built.history_archive.add_lines(
            SessionHeader("s2-kept", now, now, "other", "New source", "", "", "", True),
            [SessionLine("s2-kept", 1, now, "Kept on fallback launch.", "")],
        )
    assert not local_data.exists()

    # Launch 3: lock cleared -> relocates all three sessions intact into Polyglotic Data\history.db.
    block_legacy = False
    with (
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is not None
        assert built.history_archive.path == local_data
        assert local_data.is_file()
        assert not legacy.exists()
        assert not marker.exists()
        assert {
            (row.id, row.keep) for row in built.history_archive.list_sessions()
        } == {("s1-ckpt", True), ("s1-wal", True), ("s2-kept", True)}


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows-only legacy %LOCALAPPDATA%\\Polyglotic\\history.db relocation",
)
def test_new_interface_fails_closed_when_legacy_wal_remains_split_and_recovers(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from tests.ui.fakes import chinese_tools

    from polyglotic_desktop.app.history_rollout import HistoryHold
    from polyglotic_desktop.core.learning.lookups import LookupContext

    tools = chinese_tools()
    entry = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        entry.entry_id, "电脑", "電腦", "diàn nǎo", "computer", LookupContext("")
    )

    legacy = tmp_path / "Polyglotic" / "history.db"
    _seed_two_session_wal_legacy(
        tmp_path / "staging" / "history.db", legacy, heard_word_id=entry.entry_id
    )

    local_data.parent.mkdir(parents=True)
    marker = local_data.with_name(".relocating-history")
    marker.write_bytes(b"")
    target_wal = local_data.with_name("history.db-wal")
    target_shm = local_data.with_name("history.db-shm")
    legacy.with_name("history.db-shm").rename(target_shm)
    legacy.with_name("history.db-wal").rename(target_wal)
    legacy_before = legacy.read_bytes()
    wal_before = target_wal.read_bytes()

    real_rename = Path.rename
    block_both = True

    def compound_permission_error(self: Path, dest: Path) -> Path:
        if block_both and self in (legacy, target_wal):
            raise PermissionError("locked during resumed relocation and rollback")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", compound_permission_error)

    settings_store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    # Launch 2a (default path): fails closed without opening legacy or creating target.
    with (
        caplog.at_level("WARNING"),
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is None
        assert built.windows.recording_available is False
        assert "History is unavailable on this launch" in caplog.text
        assert not local_data.exists()
        assert marker.is_file()
        assert legacy.read_bytes() == legacy_before
        assert target_wal.read_bytes() == wal_before

    # Launch 2b (explicit archive_path=legacy): fails closed and skips forget_heard_if_exists.
    with (
        closing(DesktopApp(settings_store, tools, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                tools,
                per_app=True,
                archive_path=legacy,
                history_start=HistoryHold.NEEDS_CHOICE,
            )
        ) as built,
    ):
        assert built.history_archive is None
        tools.vocabulary.unsave(entry.entry_id)
        assert not local_data.exists()
        assert marker.is_file()
        assert legacy.read_bytes() == legacy_before
        assert target_wal.read_bytes() == wal_before

    with (
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                archive_path=legacy,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is None
        assert not local_data.exists()
        assert legacy.read_bytes() == legacy_before
        assert target_wal.read_bytes() == wal_before

    # Launch 3: locks cleared -> relocates and recovers both s1-ckpt and s1-wal intact.
    block_both = False
    with (
        closing(DesktopApp(settings_store, None, ChangingAppList())) as desktop,
        closing(
            new_interface(
                desktop,
                settings_store,
                None,
                per_app=True,
                history_start=KeepFor.FOREVER,
            )
        ) as built,
    ):
        assert built.history_archive is not None
        assert built.history_archive.path == local_data
        assert local_data.is_file()
        assert not legacy.exists()
        assert not marker.exists()
        assert {
            (row.id, row.keep) for row in built.history_archive.list_sessions()
        } == {("s1-ckpt", True), ("s1-wal", True)}
        assert [
            line.original for line in built.history_archive.open_at("s1-ckpt", 1)
        ] == ["Checkpointed before 0.2.0."]
        assert [
            line.original for line in built.history_archive.open_at("s1-wal", 1)
        ] == ["Uncheckpointed WAL before 0.2.0."]
        assert len(built.history_archive.heard_in(entry.entry_id)) == 1
