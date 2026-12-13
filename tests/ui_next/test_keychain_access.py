"""macOS Keychain refusal, one-time Always Allow notice, Sign in retry and
non-blocking reads through `CredentialAccess` + `KeychainStore` (HQ 2840)."""

from __future__ import annotations

import gc
import sys
import time
import weakref
from collections.abc import Callable
from threading import Event, Thread, get_ident
from types import TracebackType

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.connection.feedback import FeedbackSender
from polyglotic_desktop.platform.linux.secret_service import SecretServiceStore
from polyglotic_desktop.platform.macos import keychain
from polyglotic_desktop.ports.credentials import DeviceCredentials
from polyglotic_desktop.ports.feedback import Report
from polyglotic_desktop.ui.open_beta import (
    CredentialAccess,
    _credential_relay,
    keychain_refused_notice,
)


def _wait_qt(
    condition: Callable[[], bool], qapp: QApplication, timeout: float = 5.0
) -> None:
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("timed out waiting for Qt condition")
        qapp.processEvents()
        time.sleep(0.01)


class _FakeKeychain:
    def __init__(self) -> None:
        self.items: dict[str, tuple[str, bytes]] = {}
        self.reads = 0
        self.read_error: OSError | None = None
        self.read_started = Event()
        self.read_finished = Event()
        self.unblock_read: Event | None = None
        self.last_read_thread: int | None = None

    def read(self, service: str) -> tuple[str, bytes] | None:
        self.reads += 1
        self.last_read_thread = get_ident()
        self.read_started.set()
        try:
            if self.unblock_read is not None:
                self.unblock_read.wait(timeout=5.0)
            if self.read_error is not None:
                raise self.read_error
            return self.items.get(service)
        finally:
            self.read_finished.set()

    def write(self, service: str, account: str, secret: bytes) -> None:
        self.items[service] = (account, secret)

    def delete(self, service: str) -> None:
        self.items.pop(service, None)


class _EmptyWaitingReports:
    def add(self, report: Report) -> None:
        pass

    def waiting(self) -> list[Report]:
        return []

    def remove(self, report_id: str) -> None:
        pass

    def clear(self) -> int:
        return 0


class _FakeLinuxKeyring:
    def __init__(self) -> None:
        self.reads = 0

    def read(self, entry: str) -> tuple[str, bytes] | None:
        self.reads += 1
        return ("id-1", b"token-1")

    def write(self, entry: str, account: str, secret: bytes) -> None:
        pass

    def delete(self, entry: str) -> None:
        pass


def test_refused_keychain_read_shows_notice_once_and_stops_until_sign_in(
    qapp: QApplication,
) -> None:
    fake = _FakeKeychain()
    fake.items["Polyglotic/device"] = ("id-1", b"token-1")
    fake.read_error = OSError(-128, "errSecUserCanceled")
    access = CredentialAccess(keychain.KeychainStore(keychain=fake))

    notices: list[str] = []
    access.attach_notice(notices.append)

    initial: list[DeviceCredentials | None] = []
    assert access.start_load(initial.append)
    _wait_qt(lambda: not access.loading, qapp)
    assert initial == [None]
    assert access.load() is None
    assert access.load() is None
    assert access.install_id() is None
    assert fake.reads == 1
    assert notices == [keychain_refused_notice()]
    assert "Always Allow" in notices[0]

    # A second refusal on Sign in still does not escape or repeat the notice.
    recovered: list[bool] = []
    opened: list[bool] = []
    assert access.retry_for_sign_in(
        on_recovered=lambda: recovered.append(True),
        on_open_dialog=lambda: opened.append(True),
    )
    _wait_qt(lambda: not access.loading, qapp)
    assert fake.reads == 2
    assert recovered == []
    assert opened == []
    assert notices == [keychain_refused_notice()]
    assert access.load() is None
    assert fake.reads == 2

    # Once the learner chooses Always Allow and presses Sign in, credentials recover.
    fake.read_error = None
    assert access.retry_for_sign_in(
        on_recovered=lambda: recovered.append(True),
        on_open_dialog=lambda: opened.append(True),
    )
    _wait_qt(lambda: bool(recovered), qapp)
    assert recovered == [True]
    assert opened == []
    assert fake.reads == 3
    assert access.load() == DeviceCredentials("id-1", "token-1")
    assert fake.reads == 3
    assert notices == [keychain_refused_notice()]


def test_sign_in_after_refusal_opens_dialog_when_keychain_has_no_item(
    qapp: QApplication,
) -> None:
    fake = _FakeKeychain()
    fake.read_error = OSError(-25293, "errSecAuthFailed")
    access = CredentialAccess(keychain.KeychainStore(keychain=fake))
    notices: list[str] = []
    access.attach_notice(notices.append)

    assert access.start_load(lambda _: None)
    _wait_qt(lambda: not access.loading, qapp)
    assert access.load() is None
    assert fake.reads == 1
    assert len(notices) == 1

    fake.read_error = None
    recovered: list[bool] = []
    opened: list[bool] = []
    assert access.retry_for_sign_in(
        on_recovered=lambda: recovered.append(True),
        on_open_dialog=lambda: opened.append(True),
    )
    _wait_qt(lambda: bool(opened), qapp)
    assert fake.reads == 2
    assert recovered == []
    assert opened == [True]
    assert access.access_refused is False


def test_blocking_keychain_read_keeps_interface_thread_responsive(
    qapp: QApplication,
) -> None:
    ui_thread = get_ident()
    fake = _FakeKeychain()
    fake.items["Polyglotic/device"] = ("id-1", b"token-1")
    fake.unblock_read = Event()
    access = CredentialAccess(keychain.KeychainStore(keychain=fake))

    assert access.needs_async_load is True
    assert access.load() is None
    assert access.install_id() is None
    assert fake.reads == 0
    delivered: list[tuple[int, DeviceCredentials | None]] = []
    assert access.start_load(lambda device: delivered.append((get_ident(), device)))

    assert fake.read_started.wait(timeout=2.0)
    assert fake.last_read_thread != ui_thread

    # While macOS's keychain prompt blocks the worker, Qt events and reads stay responsive.
    ticked: list[bool] = []
    QTimer.singleShot(0, lambda: ticked.append(True))
    _wait_qt(lambda: bool(ticked), qapp)
    assert ticked == [True]
    assert access.loading is True
    assert access.load() is None
    assert access.install_id() is None
    assert fake.reads == 1

    fake.unblock_read.set()
    _wait_qt(lambda: bool(delivered), qapp)
    assert delivered == [(ui_thread, DeviceCredentials("id-1", "token-1"))]
    assert access.loading is False
    assert access.needs_async_load is False
    assert access.load() == DeviceCredentials("id-1", "token-1")
    assert fake.reads == 1


def test_access_refused_and_loaded_do_not_block_while_keychain_read_waits(
    qapp: QApplication,
) -> None:
    """Desk 2843 H2: access_refused and loaded answer immediately while a
    background Keychain read is blocked."""
    fake = _FakeKeychain()
    fake.items["Polyglotic/device"] = ("id-1", b"token-1")
    fake.unblock_read = Event()
    store = keychain.KeychainStore(keychain=fake)
    access = CredentialAccess(store)

    done: list[DeviceCredentials | None] = []
    assert access.start_load(done.append)
    assert fake.read_started.wait(timeout=2.0)

    probe_done = Event()
    probe_result: list[tuple[bool, bool]] = []

    def probe() -> None:
        probe_result.append((access.access_refused, store.loaded))
        probe_done.set()

    try:
        Thread(target=probe, daemon=True).start()
        assert probe_done.wait(timeout=0.3), (
            "access.access_refused blocked on KeychainStore._lock while read waited"
        )
        assert probe_result == [(False, False)]
    finally:
        fake.unblock_read.set()
        _wait_qt(lambda: bool(done), qapp)


def test_shutdown_while_keychain_read_blocks_drops_late_delivery(
    qapp: QApplication,
) -> None:
    """Desk 2843 H3: CredentialAccess.close() cancels in-flight delivery,
    drops strong references, shares a singleton relay, and avoids touching
    closed senders when a blocked read finishes after Quit."""
    fake = _FakeKeychain()
    fake.items["Polyglotic/device"] = ("id-1", b"token-1")
    fake.unblock_read = Event()
    access = CredentialAccess(keychain.KeychainStore(keychain=fake))
    delivered_after_close: list[DeviceCredentials | None] = []

    def start_and_close_sender() -> weakref.ref[FeedbackSender]:
        sender = FeedbackSender(
            "https://example.invalid", access, _EmptyWaitingReports()
        )

        def on_loaded(device: DeviceCredentials | None) -> None:
            delivered_after_close.append(device)
            sender.send_waiting()

        assert access.start_load(on_loaded)
        assert fake.read_started.wait(timeout=2.0)
        assert _credential_relay() is _credential_relay()
        sender.close()
        return weakref.ref(sender)

    uncaught: list[BaseException] = []
    previous_hook = sys.excepthook

    def capture_hook(
        exc_type: type[BaseException],
        value: BaseException,
        tb: TracebackType | None,
    ) -> None:
        uncaught.append(value)

    sys.excepthook = capture_hook
    try:
        sender_ref = start_and_close_sender()
        access.close()
        gc.collect()
        assert sender_ref() is None, (
            "CredentialAccess.close() kept a strong reference to callback state"
        )

        fake.unblock_read.set()
        assert fake.read_finished.wait(timeout=2.0)
        qapp.processEvents()
        time.sleep(0.02)
        qapp.processEvents()
    finally:
        sys.excepthook = previous_hook
        fake.unblock_read.set()

    assert uncaught == [], f"Late delivery crashed after shutdown: {uncaught!r}"
    assert delivered_after_close == []


def test_async_non_refused_error_does_not_wedge_startup_as_ready(
    qapp: QApplication,
) -> None:
    """Desk 2843 M1: a non-refused OSError during async load reports through
    sys.excepthook without raising in the slot, keeps needs_async_load True,
    and finishes startup as signed out."""
    fake = _FakeKeychain()
    fake.read_error = OSError(-25291, "errSecNotAvailable")
    store = keychain.KeychainStore(keychain=fake)
    access = CredentialAccess(store)

    done: list[DeviceCredentials | None] = []
    uncaught: list[BaseException] = []
    previous_hook = sys.excepthook

    def capture_hook(
        exc_type: type[BaseException],
        value: BaseException,
        tb: TracebackType | None,
    ) -> None:
        uncaught.append(value)

    sys.excepthook = capture_hook
    try:
        assert access.start_load(done.append)
        _wait_qt(lambda: not access.loading, qapp)
    finally:
        sys.excepthook = previous_hook

    assert store.loaded is False
    assert access.needs_async_load is True
    assert done == [None]
    assert len(uncaught) == 1
    assert isinstance(uncaught[0], OSError)
    assert uncaught[0].errno == -25291
    assert access.load() is None
    assert access.install_id() is None
    assert fake.reads == 1


def test_for_first_run_keeps_pre_window_read_for_non_interactive_stores() -> None:
    """Desk 2843 M2: non-interactive stores (Linux SecretServiceStore, Windows)
    keep the eager pre-window load; only macOS interactive stores defer."""
    keyring = _FakeLinuxKeyring()
    linux_access = CredentialAccess(SecretServiceStore(keyring=keyring))
    assert linux_access.needs_async_load is False
    assert linux_access.first_run_sign_in_needed() is False
    assert keyring.reads == 1

    fake_mac = _FakeKeychain()
    fake_mac.items["Polyglotic/device"] = ("id-1", b"token-1")
    mac_access = CredentialAccess(keychain.KeychainStore(keychain=fake_mac))
    assert mac_access.needs_async_load is True
    assert mac_access.first_run_sign_in_needed() is False
    assert fake_mac.reads == 0


def test_retry_for_sign_in_marks_loading_before_allowing_retry(
    qapp: QApplication,
) -> None:
    """Desk 2843 M3: retry_for_sign_in sets loading before allow_retry(), and
    start_load() sets loading under its lock so no second read starts."""
    fake = _FakeKeychain()
    fake.read_error = OSError(-128, "errSecUserCanceled")
    loading_during_allow_retry: list[bool] = []

    class ObservingStore(keychain.KeychainStore):
        def allow_retry(self) -> None:
            loading_during_allow_retry.append(access.loading)
            super().allow_retry()

    store = ObservingStore(keychain=fake)
    access = CredentialAccess(store)
    assert access.start_load(lambda _: None)
    _wait_qt(lambda: not access.loading, qapp)
    assert access.load() is None
    assert access.access_refused is True

    fake.read_error = None
    fake.items["Polyglotic/device"] = ("id-1", b"token-1")
    recovered: list[bool] = []
    assert access.retry_for_sign_in(
        on_recovered=lambda: recovered.append(True),
        on_open_dialog=lambda: None,
    )
    _wait_qt(lambda: bool(recovered), qapp)
    assert loading_during_allow_retry == [True]

    # Concurrent start_load calls spawn only one background read.
    fake2 = _FakeKeychain()
    fake2.items["Polyglotic/device"] = ("id-1", b"token-1")
    fake2.unblock_read = Event()
    access2 = CredentialAccess(keychain.KeychainStore(keychain=fake2))
    done2: list[DeviceCredentials | None] = []
    try:
        assert access2.start_load(done2.append) is True
        assert access2.start_load(done2.append) is True
        assert fake2.read_started.wait(timeout=2.0)
    finally:
        fake2.unblock_read.set()
        _wait_qt(lambda: bool(done2), qapp)
    assert fake2.reads == 1
