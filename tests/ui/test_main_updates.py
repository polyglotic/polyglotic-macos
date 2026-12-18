"""`main`'s wiring of updates (decision 0017): core's rules on a thread of
their own, failures logged and never raised, the channel the server names
followed, and "update required" straight to the updater."""

import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from tests.releases.test_updates import FakeUpdater
from tests.test_velopack_updates import FakeInfo
from tests.ui.fakes import FakeAppList, MemorySettingsStore

from polyglotic_desktop.adapters import velopack_updates
from polyglotic_desktop.adapters.run_health import QUIT_DEADLINE_SECONDS, CleanShutdown
from polyglotic_desktop.adapters.signed_feed import FeedNotTrusted
from polyglotic_desktop.adapters.velopack_updates import VelopackUpdater
from polyglotic_desktop.connection.reconnect import StopReason
from polyglotic_desktop.connection.session import SessionState, Status
from polyglotic_desktop.core.releases.updates import (
    CHECK_EVERY_MIN,
    UpdateCheck,
    UpdateNow,
    Updates,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ports.updates import Update
from polyglotic_desktop.startup_updates import (
    UPDATES_AT_EXIT_MARGIN_SEC,
    UPDATES_AT_EXIT_SEC,
    BackgroundUpdates,
    _periodic_update_checks,
    language_restart_action,
    start_updates,
)
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp

ALPHA, BETA = "win-x64-alpha", "win-x64-beta"


def test_update_looks_run_every_hour(qapp: QApplication) -> None:
    """The app's periodic timer runs one update look on each timeout."""
    updater = FakeUpdater({})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    checking = QTimer(qapp, interval=CHECK_EVERY_MIN * 60_000)
    _periodic_update_checks(checking, updates)

    assert CHECK_EVERY_MIN == 60
    assert checking.interval() == CHECK_EVERY_MIN * 60_000
    checking.stop()
    checking.timeout.emit()
    settle(updates)
    checking.timeout.emit()
    settle(updates)

    assert updater.calls == ["find None False", "find None False"]
    updates.at_exit()


def settle(updates: BackgroundUpdates) -> None:
    """Waits for the updates' thread to finish what it was given."""
    updates._worker.submit(lambda: None).result(timeout=5)


def wait_for(condition: Callable[[], bool], seconds: float = 5.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        QApplication.processEvents()
        time.sleep(0.01)


def test_the_look_for_updates_runs_off_the_calling_thread() -> None:
    seen: list[str] = []

    class Recording(FakeUpdater):
        def find(self, channel: str | None, allow_downgrade: bool) -> Update | None:
            seen.append(threading.current_thread().name)
            return super().find(channel, allow_downgrade)

    updates = BackgroundUpdates(Updates(Recording({}), ALPHA))
    updates.check()
    settle(updates)
    assert seen and seen[0].startswith("updates")
    assert seen[0] != threading.current_thread().name


def test_a_failure_is_logged_never_raised(caplog: pytest.LogCaptureFixture) -> None:
    class Offline(FakeUpdater):
        def find(self, channel: str | None, allow_downgrade: bool) -> Update | None:
            raise OSError("no network")

    updates = BackgroundUpdates(Updates(Offline({}), ALPHA))
    updates.check()
    settle(updates)
    updates.at_exit()
    assert "updates: check failed (OSError)" in caplog.text
    assert "no network" not in caplog.text  # the kind of failure, not its details


def test_a_feed_check_that_failed_is_named(caplog: pytest.LogCaptureFixture) -> None:
    """Distinguish an invalid signature from an incomplete download in diagnostics."""

    class CutShort(FakeUpdater):
        def find(self, channel: str | None, allow_downgrade: bool) -> Update | None:
            raise FeedNotTrusted("a package isn't the size the feed says")

    updates = BackgroundUpdates(Updates(CutShort({}), ALPHA))
    updates.check()
    settle(updates)
    updates.at_exit()
    assert (
        "updates: check failed (FeedNotTrusted: a package isn't the size the feed"
        " says)" in caplog.text
    )


def test_another_platforms_channel_is_logged_and_ignored(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Reject a Windows update channel on Linux."""
    updater = FakeUpdater({UpdateCheck(ALPHA, True): Update("0.1.9", downgrade=True)})
    updates = BackgroundUpdates(Updates(updater, "linux-x64-alpha"))
    updates.follow(ALPHA)
    settle(updates)
    updates.at_exit()
    assert updater.calls == []  # no look at Windows' feed, nothing downloaded
    assert (
        "updates: the server named another platform's channel: ignored" in caplog.text
    )


def test_the_servers_channel_is_followed_and_looked_at_once(qapp: QApplication) -> None:
    updater = FakeUpdater({UpdateCheck(BETA, True): Update("0.1.0", downgrade=True)})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    listener = QtListener(desktop, None, updates)

    listener.status_changed(Status(SessionState.LISTENING, channel=BETA))
    listener.status_changed(Status(SessionState.LISTENING, channel=BETA))  # again
    settle(updates)
    updates.at_exit()

    assert updater.calls == [
        "find win-x64-beta True",
        "download 0.1.0",
        "apply at exit 0.1.0",
    ]
    desktop.close()


def test_update_required_goes_straight_to_the_updater(qapp: QApplication) -> None:
    updater = FakeUpdater({UpdateCheck(): Update("0.2.0")})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    listener = QtListener(desktop, None, updates)

    listener.status_changed(
        Status(SessionState.STOPPED, stopped=StopReason.UPDATE_REQUIRED)
    )
    wait_for(lambda: "restart into 0.2.0" in updater.calls)
    settle(updates)

    assert updater.calls == [
        "find None False",
        "download 0.2.0",
        "restart into 0.2.0",
    ]
    assert desktop.connection is ConnectionState.UPDATE_NEEDED
    desktop.close()


@pytest.mark.parametrize(
    ("updater", "found"),
    [
        (FakeUpdater({UpdateCheck(): Update("0.2.0")}), UpdateNow.RESTARTING),
        (FakeUpdater({}), UpdateNow.NONE_YET),
        (FakeUpdater({}, installed=False), UpdateNow.NOT_INSTALLED),
    ],
)
def test_update_required_says_what_the_updater_found(
    qapp: QApplication, updater: FakeUpdater, found: UpdateNow
) -> None:
    """Return the updater's result to the interface when an update is required."""
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    listener = QtListener(desktop, None, updates)
    told: list[tuple[object, bool]] = []
    main = threading.current_thread()
    listener.update_found.connect(
        lambda what: told.append((what, threading.current_thread() is main))
    )

    listener.status_changed(
        Status(SessionState.STOPPED, stopped=StopReason.UPDATE_REQUIRED)
    )
    wait_for(lambda: bool(told))
    assert told == [(found, True)]
    desktop.close()


def test_a_failed_update_says_whether_the_next_start_installs_one() -> None:
    class Failing(FakeUpdater):
        def restart_into(self, update: Update) -> None:
            raise OSError("couldn't restart")

    class Offline(FakeUpdater):
        def find(self, channel: str | None, allow_downgrade: bool) -> Update | None:
            raise OSError("no network")

    for updater, found in (
        (Failing({UpdateCheck(): Update("0.2.0")}), UpdateNow.DOWNLOADED),
        (Offline({}), UpdateNow.NONE_YET),
    ):
        updates = BackgroundUpdates(Updates(updater, ALPHA))
        told: list[UpdateNow] = []
        updates.update_now(told.append)
        settle(updates)
        assert told == [found]


def test_asking_the_server_again_doesnt_go_to_the_updater_again(
    qapp: QApplication,
) -> None:
    """Show the required update throughout retries."""
    updater = FakeUpdater({})
    updates = BackgroundUpdates(Updates(updater, ALPHA))
    desktop = DesktopApp(MemorySettingsStore(), None, FakeAppList())
    listener = QtListener(desktop, None, updates)
    refused = Status(SessionState.STOPPED, stopped=StopReason.UPDATE_REQUIRED)
    for status in (refused, Status(SessionState.CONNECTING), refused):
        listener.status_changed(status)
        QApplication.processEvents()  # queued to the interface thread
        settle(updates)
        assert desktop.connection is ConnectionState.UPDATE_NEEDED
    assert updater.calls == ["find None False"] * 2
    desktop.close()


class _FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self._lock = threading.Lock()
        self.now = start

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds


def test_restart_now_while_check_is_in_flight_applies_within_quit_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pending hourly check must not block an already downloaded update."""
    clock = _FakeClock()
    second_check_entered = threading.Event()
    release_check = threading.Event()
    calls: list[str] = []
    applied_at: list[float] = []
    checks = 0

    class BlockingVelopackManager:
        def __init__(self, source: str, options: Any, locator: Any = None) -> None:
            self.source, self.options, self.locator = source, options, locator

        def check_for_updates(self) -> FakeInfo | None:
            nonlocal checks
            checks += 1
            if checks == 1:
                return FakeInfo("0.2.0", False)
            second_check_entered.set()
            release_check.wait(timeout=30)
            return None

        def download_updates(self, info: FakeInfo) -> None:
            calls.append(f"download {info.TargetFullRelease.Version}")

        def wait_exit_then_apply_updates(
            self, info: FakeInfo, silent: bool, restart: bool
        ) -> None:
            clock.advance(0.05)
            applied_at.append(clock())
            calls.append(
                f"at exit {info.TargetFullRelease.Version} "
                f"silent={silent} restart={restart}"
            )

        def apply_updates_and_restart(self, info: FakeInfo) -> None:
            calls.append(f"restart {info.TargetFullRelease.Version}")

    monkeypatch.setattr(
        velopack_updates.velopack, "UpdateManager", BlockingVelopackManager
    )
    updater = VelopackUpdater("https://updates.example.org/")
    updates = BackgroundUpdates(Updates(updater, ALPHA), clock=clock)
    try:
        # 1. Initial check finds and downloads 0.2.0.
        updates.check()
        settle(updates)
        assert calls == ["download 0.2.0"]

        # 2. A later hourly check starts and blocks in flight on the worker.
        updates.check()
        assert second_check_entered.wait(timeout=5)

        # 3. Learner clicks Restart now -> CleanShutdown runs updates.at_exit.
        timed_out: list[str] = []
        forced: list[int] = []

        def on_force_exit(code: int) -> None:
            forced.append(code)
            clock.advance(UPDATES_AT_EXIT_SEC + QUIT_DEADLINE_SECONDS)
            release_check.set()

        shutdown = CleanShutdown(
            [("updates", updates.at_exit)],
            deadline=QUIT_DEADLINE_SECONDS,
            timed_out=timed_out.append,
            force_exit=on_force_exit,
        )
        updates.restart_when_quitting()
        shutdown()

        assert calls == ["download 0.2.0", "at exit 0.2.0 silent=True restart=True"]
        assert timed_out == []
        assert forced == []
        assert applied_at and applied_at[0] < QUIT_DEADLINE_SECONDS
    finally:
        release_check.set()


def test_updates_exit_wait_fits_inside_quit_deadline_with_margin(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Keep the updater's exit wait within the quit deadline."""
    assert 0 < UPDATES_AT_EXIT_MARGIN_SEC < QUIT_DEADLINE_SECONDS
    assert (
        pytest.approx(QUIT_DEADLINE_SECONDS - UPDATES_AT_EXIT_MARGIN_SEC)
        == UPDATES_AT_EXIT_SEC
    )
    assert 0 < UPDATES_AT_EXIT_SEC < QUIT_DEADLINE_SECONDS

    clock = _FakeClock()
    check_entered = threading.Event()
    release_check = threading.Event()

    class HungCheck(FakeUpdater):
        def find(self, channel: str | None, allow_downgrade: bool) -> Update | None:
            check_entered.set()
            release_check.wait(timeout=30)
            return None

    updates = BackgroundUpdates(Updates(HungCheck({}), ALPHA), clock=clock)
    finished = threading.Event()
    try:
        updates.check()
        assert check_entered.wait(timeout=5)

        def run_exit() -> None:
            updates.at_exit()
            finished.set()

        with caplog.at_level(logging.WARNING):
            exiting = threading.Thread(target=run_exit)
            exiting.start()
            clock.advance(UPDATES_AT_EXIT_SEC / 2)
            assert not finished.wait(timeout=0.05)
            clock.advance(UPDATES_AT_EXIT_SEC)
            assert finished.wait(timeout=5)
            exiting.join(timeout=5)

        assert clock() < QUIT_DEADLINE_SECONDS
        assert "updates: still busy at quit" in caplog.text
    finally:
        release_check.set()


def test_start_updates_applies_on_quit_for_non_store_and_skips_store() -> None:
    """Non-Store copies configure apply_on_quit; Store copies create no updater."""
    called = 0

    def fail_if_called(_feed: str) -> FakeUpdater:
        nonlocal called
        called += 1
        return FakeUpdater({})

    store = start_updates(
        store_copy=True,
        feed="https://updates.example.org/",
        channel=ALPHA,
        metered=lambda: False,
        apply_on_quit=False,
        make_updater=fail_if_called,
    )
    settle(store)
    store.at_exit()
    assert store.updates._updater is None
    assert called == 0

    for channel in (ALPHA, "macos-arm64-alpha"):
        updater = FakeUpdater({UpdateCheck(): Update("0.2.0")})

        def _make_updater(_feed: str, current: FakeUpdater = updater) -> FakeUpdater:
            return current

        updates = start_updates(
            store_copy=False,
            feed="https://updates.example.org/",
            channel=channel,
            metered=lambda: False,
            apply_on_quit=True,
            make_updater=_make_updater,
        )
        settle(updates)
        updates.at_exit()
        assert updater.calls == [
            "find None False",
            "download 0.2.0",
            "apply at exit 0.2.0",
        ]


def test_normal_quit_with_apply_on_quit_while_check_is_in_flight_fits_quit_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Clean quit applies an already downloaded update (restart=False) within
    QUIT_DEADLINE_SECONDS even if an hourly check is blocked in flight."""
    clock = _FakeClock()
    second_check_entered = threading.Event()
    release_check = threading.Event()
    calls: list[str] = []
    checks = 0

    class BlockingVelopackManager:
        def __init__(self, source: str, options: Any, locator: Any = None) -> None:
            self.source, self.options, self.locator = source, options, locator

        def check_for_updates(self) -> FakeInfo | None:
            nonlocal checks
            checks += 1
            if checks == 1:
                return FakeInfo("0.2.0", False)
            second_check_entered.set()
            release_check.wait(timeout=30)
            return None

        def download_updates(self, info: FakeInfo) -> None:
            calls.append(f"download {info.TargetFullRelease.Version}")

        def wait_exit_then_apply_updates(
            self, info: FakeInfo, silent: bool, restart: bool
        ) -> None:
            clock.advance(0.05)
            calls.append(
                f"at exit {info.TargetFullRelease.Version} "
                f"silent={silent} restart={restart}"
            )

    monkeypatch.setattr(
        velopack_updates.velopack, "UpdateManager", BlockingVelopackManager
    )
    updater = VelopackUpdater("https://updates.example.org/")
    updates = BackgroundUpdates(
        Updates(updater, "macos-arm64-alpha", apply_on_quit=True), clock=clock
    )
    try:
        updates.check()
        settle(updates)
        assert calls == ["download 0.2.0"]

        updates.check()
        assert second_check_entered.wait(timeout=5)

        timed_out: list[str] = []
        shutdown = CleanShutdown(
            [("updates", updates.at_exit)],
            deadline=QUIT_DEADLINE_SECONDS,
            timed_out=timed_out.append,
            force_exit=lambda _code: None,
        )
        shutdown()

        assert calls == ["download 0.2.0", "at exit 0.2.0 silent=True restart=False"]
        assert timed_out == []
        assert clock() < QUIT_DEADLINE_SECONDS
    finally:
        release_check.set()


def test_updater_wires_macos_writability_guard_only_on_macos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main.releases_and_notices.updater passes MacTranslocation.writable on
    macOS and None on non-macOS."""
    import sys

    from polyglotic_desktop.main.releases_and_notices import updater

    monkeypatch.setattr(sys, "platform", "win32")
    assert updater("https://updates.example.org/")._can_write is None

    monkeypatch.setattr(sys, "platform", "darwin")
    mac_updater = updater("https://updates.example.org/")
    assert mac_updater._can_write is not None
    assert mac_updater._can_write() is True  # running from source: bundle is None


def test_restart_if_downloaded_applies_with_restart_only_when_downloaded() -> None:
    """restart_if_downloaded returns True and sets restart=True only when an
    update is already downloaded."""
    empty_updater = FakeUpdater({})
    empty_updates = BackgroundUpdates(Updates(empty_updater, ALPHA, apply_on_quit=True))
    empty_updates.check()
    settle(empty_updates)
    assert empty_updates.restart_if_downloaded() is False
    empty_updates.at_exit()
    assert empty_updater.calls == ["find None False"]

    ready_updater = FakeUpdater({UpdateCheck(): Update("0.2.0")})
    ready_updates = BackgroundUpdates(Updates(ready_updater, ALPHA, apply_on_quit=True))
    ready_updates.check()
    settle(ready_updates)
    assert ready_updates.restart_if_downloaded() is True
    ready_updates.at_exit()
    assert ready_updater.calls == [
        "find None False",
        "download 0.2.0",
        "apply at exit 0.2.0 and start",
    ]


def test_language_restart_action_avoids_relaunch_race_when_update_downloaded(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A language-change restart lets a downloaded update apply and relaunch
    (relaunch_at_exit=False), and keeps relaunch_at_exit=True otherwise."""
    timed_out: list[str] = []
    empty_updater = FakeUpdater({})
    empty_updates = BackgroundUpdates(Updates(empty_updater, ALPHA, apply_on_quit=True))
    empty_updates.check()
    settle(empty_updates)
    with caplog.at_level(logging.INFO):
        relaunch_without_update = language_restart_action(empty_updates)
    CleanShutdown(
        [("updates", empty_updates.at_exit)],
        deadline=QUIT_DEADLINE_SECONDS,
        timed_out=timed_out.append,
        force_exit=lambda _code: None,
    )()
    assert relaunch_without_update is True
    assert empty_updater.calls == ["find None False"]
    assert timed_out == []

    ready_updater = FakeUpdater({UpdateCheck(): Update("0.2.0")})
    ready_updates = BackgroundUpdates(Updates(ready_updater, ALPHA, apply_on_quit=True))
    ready_updates.check()
    settle(ready_updates)
    with caplog.at_level(logging.INFO):
        relaunch_with_update = language_restart_action(ready_updates)
    CleanShutdown(
        [("updates", ready_updates.at_exit)],
        deadline=QUIT_DEADLINE_SECONDS,
        timed_out=timed_out.append,
        force_exit=lambda _code: None,
    )()
    assert relaunch_with_update is False
    assert ready_updater.calls == [
        "find None False",
        "download 0.2.0",
        "apply at exit 0.2.0 and start",
    ]
    assert timed_out == []
    assert "applying downloaded update while relaunching" in caplog.text
