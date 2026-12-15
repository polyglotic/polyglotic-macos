"""History at the app's start (polyglotic-hq 1027): the composition `main`'s
start runs (`new_interface`) builds nothing of History while its switch is
off - no file, no thread, no subscription - and, switched on and wired to
the real `Sources` (`wire_history`), every app's lines are kept whole,
a meeting app's like any other (1163). Made-up captions only."""

import threading
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore
from tests.ui.test_main_wiring import ChangingAppList, FakePipeline
from tests.ui.test_sample import sources_with_sample
from tests.ui_next.history_seed import save_history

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
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.os_words import pc_or_mac


@pytest.fixture
def local_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """`history_path()` on every OS, pointed into the test's folder."""
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    path = history_path()
    assert tmp_path in path.parents
    return path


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
    built = new_interface(desktop, store, None, per_app=True)
    built.windows.set_captioned([("Made-up player", SourceId("app-1"))])
    built.transcripts.apply(finished(SourceId("app-1"), "made-up finished line"))
    built.transcripts.show("Made-up player")
    shown = built.transcripts.shown["Made-up player"]
    assert built.history is None
    assert built.transcripts._finished_caption is None
    assert shown.foot.text().endswith("· not kept after you quit")
    assert built.hub.home.state._transcripts_kept is False
    assert built.hub.help._transcripts_kept() is False
    assert history_threads() == threads

    # The hidden gate is sampled only at startup: changing it cannot promise
    # storage which this run did not build.
    desktop.settings.update(history_enabled=True)
    assert shown.foot.text().endswith("· not kept after you quit")
    assert built.hub.home.state._transcripts_kept is False
    assert built.hub.help._transcripts_kept() is False
    assert built.history is None
    built.close()
    desktop.close()
    assert not local_data.exists() and not local_data.parent.exists()


def test_on_at_start_live_retention_changes_storage_and_all_retention_words(
    qapp: QApplication, local_data: Path
) -> None:
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
        }
    )
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True)
    history = built.history
    assert history is not None
    built.windows.set_captioned([("Made-up player", SourceId("app-1"))])
    built.transcripts.show("Made-up player")
    shown = built.transcripts.shown["Made-up player"]
    desktop.set_connection(ConnectionState.PLUS_ENDED)

    def assert_words(kept: bool) -> None:
        assert built.transcripts.kept is kept
        assert shown.kept is kept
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

    archive = SqliteHistory(
        local_data, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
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
    built = new_interface(desktop, store, None, per_app=True, archive_path=path)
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

    archive = SqliteHistory(
        path, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
    try:
        assert archive.list_sessions()[0].title == "Renamed before quitting"
        assert archive.open_at(header.id, 0)[0].original == "Made-up transcript"
    finally:
        archive.close()


def test_switched_on_every_apps_lines_are_kept_through_the_real_wiring(
    qapp: QApplication, local_data: Path
) -> None:
    store = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    zoom = PlayingApp(30, "Zoom.exe", True, SourceCategory.CALL, "Zoom")
    player = PlayingApp(40, "player.exe", True, SourceCategory.VIDEO)
    other_process = PlayingApp(41, "player.exe", True, SourceCategory.GAME)
    apps = ChangingAppList(zoom, player, other_process)
    desktop = DesktopApp(store, None, apps)
    built = new_interface(desktop, store, None, per_app=True)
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
    built.close()  # every source's lines kept whole (RULES #34: no calls)
    desktop.close()
    archive = SqliteHistory(
        local_data, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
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
    local_data: Path,
) -> None:
    store = MemorySettingsStore(
        {"learning": "zh", "history_enabled": True, "whole_system": False}
    )
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True)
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
    qapp: QApplication, local_data: Path
) -> None:
    store = MemorySettingsStore({"learning": "zh", "history_enabled": True})
    player = PlayingApp(40, "player.exe", True, SourceCategory.VIDEO)
    apps = ChangingAppList(player)
    desktop = DesktopApp(store, None, apps)
    built = new_interface(desktop, store, None, per_app=True)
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
    archive = SqliteHistory(
        local_data, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
    try:
        assert archive.list_sessions() == []
    finally:
        archive.close()


def test_keep_them_preserves_the_whole_archive_after_reopen(
    qapp: QApplication, local_data: Path, tmp_path: Path
) -> None:
    settings_path = tmp_path / "settings.json"
    seed_store = JsonSettingsStore(settings_path)
    Settings(seed_store).update(
        learning="zh",
        history_enabled=True,
        history_keep_for=KeepFor.FOREVER.value,
        history_never_keep_from=("game-before.exe",),
    )
    seed_store.close()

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
        SqliteHistory(
            Path(":memory:"),
            rules=Retention(KeepFor.FOREVER, frozenset({"game-before.exe"})),
            now=datetime(2026, 1, 2, tzinfo=UTC),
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
    built = new_interface(desktop, store, None, per_app=True)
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
    reopened = new_interface(reopened_desktop, reopened_store, None, per_app=True)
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


def test_claimed_keep_stays_pending_until_commit(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings_path = tmp_path / "claimed-settings.json"
    seed_settings = JsonSettingsStore(settings_path)
    Settings(seed_settings).update(
        learning="zh",
        history_enabled=True,
        history_keep_for=KeepFor.FOREVER.value,
    )
    seed_settings.close()
    seeded = SqliteHistory(
        local_data, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
    old = SessionHeader(
        "claimed-old",
        datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
        None,
        "video",
        "synthetic-player.exe",
        "en",
        "",
        "",
        False,
    )
    seeded.add_lines(
        old, [SessionLine(old.id, 1, old.started_at, "claimed invented words", "")]
    )
    seeded.close()

    claimed = threading.Event()
    release = threading.Event()
    actual_mark = SqliteHistory.set_all_sessions_kept

    def gated_mark(archive: SqliteHistory) -> bool:
        claimed.set()
        assert release.wait(5)
        return actual_mark(archive)

    monkeypatch.setattr(SqliteHistory, "set_all_sessions_kept", gated_mark)
    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True)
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
    archive = SqliteHistory(
        local_data, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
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
    seed_settings = JsonSettingsStore(settings_path)
    Settings(seed_settings).update(
        learning="zh",
        history_enabled=True,
        history_keep_for=KeepFor.FOREVER.value,
    )
    seed_settings.close()
    seeded = SqliteHistory(
        local_data, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
    old = SessionHeader(
        "closing-old",
        datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
        None,
        "video",
        "synthetic-player.exe",
        "en",
        "",
        "",
        False,
    )
    seeded.add_lines(
        old, [SessionLine(old.id, 1, old.started_at, "closing invented words", "")]
    )
    seeded.close()

    claimed = threading.Event()
    release = threading.Event()
    actual_mark = SqliteHistory.set_all_sessions_kept

    def gated_mark(archive: SqliteHistory) -> bool:
        claimed.set()
        assert release.wait(5)
        return actual_mark(archive)

    monkeypatch.setattr(SqliteHistory, "set_all_sessions_kept", gated_mark)
    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True)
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
    archive = SqliteHistory(
        local_data, rules=Retention(KeepFor.NEVER), now=datetime.now(UTC)
    )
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
    seed_settings = JsonSettingsStore(settings_path)
    Settings(seed_settings).update(
        learning="zh",
        history_enabled=True,
        history_keep_for=KeepFor.DAYS_30.value,
    )
    seed_settings.close()
    seeded = SqliteHistory(
        local_data, rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
    )
    for row_id, kept in (("closing-unkept", False), ("closing-kept", True)):
        row = SessionHeader(
            row_id,
            datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
            None,
            "video",
            "synthetic-player.exe",
            "en",
            "",
            "",
            kept,
        )
        seeded.add_lines(
            row, [SessionLine(row.id, 1, row.started_at, f"{row_id} words", "")]
        )
    if delete_fails:
        seeded._db.execute(
            "CREATE TRIGGER fail_closing_delete BEFORE DELETE ON sessions "
            "WHEN OLD.keep=0 BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
        )
        seeded._db.commit()
    seeded.close()

    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True)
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
    archive = SqliteHistory(
        local_data, rules=Retention(expected_choice), now=datetime.now(UTC)
    )
    expected_rows = (
        {"closing-unkept", "closing-kept"} if delete_fails else {"closing-kept"}
    )
    assert {row.id for row in archive.list_sessions()} == expected_rows
    archive.close()
    reopened_store.close()


@pytest.mark.parametrize("failure_during_keep", [True, False], ids=["keep", "delete"])
def test_failed_keep_then_delete_respects_kept_rows_after_reopen(
    qapp: QApplication,
    local_data: Path,
    tmp_path: Path,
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
    seed_settings = JsonSettingsStore(settings_path)
    Settings(seed_settings).update(
        learning="zh",
        history_enabled=True,
        history_keep_for=saved_choice.value,
    )
    seed_settings.close()
    with closing(
        SqliteHistory(
            Path(":memory:"), rules=Retention(KeepFor.FOREVER), now=datetime.now(UTC)
        )
    ) as seeded:

        def add(row_id: str, text: str, *, kept: bool) -> None:
            row = SessionHeader(
                row_id,
                datetime(2026, 1, 1, tzinfo=UTC).isoformat(),
                None,
                "video",
                "synthetic-player.exe",
                "en",
                "",
                "",
                kept,
            )
            seeded.add_lines(row, [SessionLine(row.id, 1, row.started_at, text, "")])

        for number in range(1_001):
            add(f"unmarked-{number}", f"unmarked invented words {number}", kept=False)
        add("kept-control", "kept control invented words", kept=True)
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
        assert not seeded.index_search_chunk(10_000)
        save_history(seeded, local_data)

    store = JsonSettingsStore(settings_path)
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True)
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
    check = SqliteHistory(
        local_data, rules=Retention(saved_choice), now=datetime.now(UTC)
    )
    rows = check.list_sessions(limit=2_000)
    assert len(rows) == 1_002
    assert {row.id for row in rows} == {
        *(f"unmarked-{number}" for number in range(1_001)),
        "kept-control",
    }
    assert {row.id for row in rows if row.keep} == {"kept-control"}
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
    archive = SqliteHistory(
        local_data, rules=Retention(KeepFor.NEVER), now=datetime.now(UTC)
    )
    rows = archive.list_sessions()
    assert [(row.id, row.keep) for row in rows] == [("kept-control", True)]
    assert archive.open_at("kept-control", 0)[0].original == (
        "kept control invented words"
    )
    archive.close()
    reopened_store.close()


def test_keep_them_serializes_with_search_indexing(
    qapp: QApplication,
    local_data: Path,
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
            archive.path != local_data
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
        if archive.path == local_data:
            calls.append(("keep started", threading.current_thread()))
        return mark_all(archive)

    settings_path = tmp_path / "indexing-settings.json"
    with closing(JsonSettingsStore(settings_path)) as seed:
        Settings(seed).update(
            learning="zh",
            history_enabled=True,
            history_keep_for=KeepFor.FOREVER.value,
            kept_session_notice_shown=True,
        )

    player = PlayingApp(40, "player.exe", True, SourceCategory.VIDEO)
    apps = ChangingAppList(player)
    with (
        monkeypatch.context() as patch,
        closing(JsonSettingsStore(settings_path)) as store,
        closing(DesktopApp(store, None, apps)) as desktop,
        closing(new_interface(desktop, store, None, per_app=True)) as built,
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
        closing(new_interface(app, restored, None, per_app=True)) as restarted,
    ):
        assert app.settings.value.history_keep_for == KeepFor.NEVER.value
        reopened = restarted.history_archive
        assert reopened is not None and reopened.rules.keep_for is KeepFor.NEVER
        rows = reopened.list_sessions()
        # A false success can leave this transcript readable but unmarked.
        assert [(row.id, row.keep) for row in rows] == [(saved.id, True)]
        assert reopened.open_at(saved.id, 0) == transcript

    assert calls == [("indexed", recorder._thread), ("keep started", recorder._thread)]
