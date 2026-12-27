"""Subprocess harness that runs `polyglotic_desktop.main.main` offscreen and
records its exact start order, signal connection counts and stop order.

No file under `src/` is touched: every component constructed by `main` is
observed by wrapping its class/factory on `main` (and deferred modules) before
calling `main.main(argv)` in a fresh Python process.  A temporary data folder,
sample dictionaries, made-up credentials and a local stand-in server keep the
run completely isolated from the PC and network.
"""

from __future__ import annotations

import argparse
import base64
import faulthandler
import functools
import io
import json
import logging
import logging.handlers
import os
import shutil
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from nacl.signing import SigningKey
from PySide6 import QtCore
from PySide6.QtCore import QEvent, QMetaMethod, QObject, QTimer, SignalInstance
from PySide6.QtGui import QFontDatabase
from PySide6.QtNetwork import QLocalSocket
from PySide6.QtWidgets import QApplication, QPushButton, QSystemTrayIcon
from tests.fake_server import FakeServer
from tests.shell.probe import read_result, send_result
from tests.test_sqlite_dictionary import sample_dictionary_bytes

import polyglotic_desktop.main.boot as boot_module
import polyglotic_desktop.main.cli as cli_module
import polyglotic_desktop.main.hotkeys as hotkeys_module
import polyglotic_desktop.main.startup_logging as logging_module
import polyglotic_desktop.main.window_wiring as wiring_module
from polyglotic_desktop import main as real_main
from polyglotic_desktop.adapters import signed_feed
from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.run_health import CleanShutdown
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.adapters.sqlite_outbox import SqliteOutbox
from polyglotic_desktop.adapters.windows_session import (
    WM_ENDSESSION,
    WM_QUERYENDSESSION,
)
from polyglotic_desktop.connection import sign_in, tls
from polyglotic_desktop.connection.reconnect import StopReason
from polyglotic_desktop.connection.session import SessionState, Status
from polyglotic_desktop.core.shared.papers import TESTER_AGREEMENT_VERSION
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ports.capture import (
    AppCaptureSupport,
    AudioCallback,
    PlayingApp,
    SoundDevices,
)
from polyglotic_desktop.ports.consent import Agreement, ConsentChoice
from polyglotic_desktop.ports.credentials import DeviceCredentials
from polyglotic_desktop.ports.updates import Update
from polyglotic_desktop.ui import one_copy

PACK_REOPEN_SCENARIOS = ("signed_dictionary_install", "signed_dictionary_cold_reopen")
WORDS_RESTART_SCENARIOS = ("cantonese_caption_save", "cantonese_words_reopen")

# Use intervals for unnamed timers. The update timer has an object name because
# it shares its interval with the sharing timer.
TIMER_NAMES: dict[int, str] = {
    30_000: "account_refresh",
    60_000: "trace_kept_small",
    24 * 3600 * 1000: "pack_updates",
    5_000: "looking",
    100: "hearing",
    3_600_000: "sharing",
    600_000: "resending",
}

HISTORY_TEMPLATE_ENV = "POLYGLOTIC_SHELL_HISTORY_TEMPLATE"
CONSENT_TEMPLATE_ENV = "POLYGLOTIC_SHELL_CONSENT_TEMPLATE"
DICTIONARY_TEMPLATE_ENV = "POLYGLOTIC_SHELL_DICTIONARY_TEMPLATE"
TICKS_ENV = "POLYGLOTIC_SHELL_TICKS"
CONSENT_ID = "00000000-0000-4000-8000-000000000001"
INSTALL_ID = "00000000-0000-4000-8000-000000000002"
FAKE_TOKEN = "pgd_" + "a" * 43
CHECK_KEY = SigningKey(b"\x07" * 32)

# Faults change real registrations in this subprocess, before the net observes them.
FAULTS = ("swapped_close", "doubled_about_to_quit", "doubled_connection")
# Stall these operations to exercise the subprocess's three-second quit deadline.
HANGS = ("connection.close", "app_scan.stop")
QUIT_STARTED = "quit_started"
"""A file in the work folder: the time the one quit path began (`time.time()`)."""
HANG_STARTED = "hang_started"
"""A file in the work folder: the time a `--hang` part began to hang."""
# Short times for the freeze scenario, so a test can block the interface
# thread for a second and a half rather than the product's ten.
FREEZE_SHORT = {"after": 0.5, "poll": 0.05, "heartbeat_ms": 50}
APP_LINE = "polyglotic_desktop.shell_net"
"""An app logger of the net's own, for the lines it plants in a run's log."""
OTHER_LINE = "websockets.client"
"""A library's logger: its lines never go into crash details."""
PLANTED = "PLANTED-caption-heron"
"""A caption-like value planted in a run's log: never in crash details."""


def load_main_module(fault: str | None, work_dir: Path) -> Any:
    """Plant a fault at registration time in this scenario's disposable process."""
    if fault is None:
        return real_main
    if fault == "swapped_close":
        original_init = CleanShutdown.__init__

        def swapped_init(
            self: CleanShutdown,
            steps: list[tuple[str, Callable[[], None]]],
            **kwargs: Any,
        ) -> None:
            # Look up the methods after the recorder has wrapped them.
            callbacks = [getattr(step, "__func__", None) for _, step in steps]
            interface = callbacks.index(real_main.Interface.close)
            store = callbacks.index(JsonSettingsStore.close)
            steps[interface], steps[store] = steps[store], steps[interface]
            original_init(self, steps, **kwargs)

        CleanShutdown.__init__ = swapped_init  # type: ignore[method-assign]
    elif fault in ("doubled_about_to_quit", "doubled_connection"):
        original_connect = SignalInstance.connect

        def connect(
            signal: SignalInstance, slot: Any, *args: Any, **kwargs: Any
        ) -> Any:
            # The script projection is idempotent. Duplicating the live capture
            # handler instead would also change shutdown when it disconnects.
            target = (
                isinstance(slot, CleanShutdown)
                if fault == "doubled_about_to_quit"
                else getattr(slot, "__name__", None) == "follow_script"
            )
            if target:
                # Double just this registration, then leave Qt alone.
                SignalInstance.connect = original_connect  # type: ignore[method-assign]
                original_connect(signal, slot, *args, **kwargs)
            return original_connect(signal, slot, *args, **kwargs)

        SignalInstance.connect = connect  # type: ignore[method-assign]
    else:
        raise ValueError(f"unknown fault: {fault!r}")
    return real_main


def make_sample_dictionaries(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    templates = os.environ.get(DICTIONARY_TEMPLATE_ENV)
    # Packs can install beside the built-ins, so keep each directory private.
    samples = (
        ((p.name, p.read_bytes()) for p in Path(templates).glob("*.sqlite"))
        if templates
        else sample_dictionary_bytes()
    )
    for name, contents in samples:
        path = folder / name
        # Match write_dictionary's replacement semantics even for linked files.
        path.unlink(missing_ok=True)
        path.write_bytes(contents)
    return folder


def link_sample_dictionaries(folder: Path, templates: Path) -> None:
    # SqliteDictionary opens built-ins with mode=ro&immutable=1. Packs still
    # need a private sibling directory, and mutable samples use independent
    # files from make_sample_dictionaries instead.
    folder.mkdir(parents=True)
    for sample in templates.glob("*.sqlite"):
        target = folder / sample.name
        try:
            target.hardlink_to(sample)
        except (OSError, NotImplementedError):
            shutil.copyfile(sample, target)


def seed_data_folder(
    data: Path,
    *,
    settings: Mapping[str, object] | None = None,
    with_consent: bool = True,
) -> None:
    data.mkdir(parents=True, exist_ok=True)
    if settings is not None:
        (data / "settings.json").write_text(
            json.dumps(dict(settings)), encoding="utf-8"
        )
    if with_consent:
        path = data / "outbox.sqlite"
        template = os.environ.get(CONSENT_TEMPLATE_ENV)
        if template and not path.exists():
            # A private copy lets the real app write and checkpoint independently.
            with path.open("xb") as target:
                target.write(Path(template).read_bytes())
        else:
            # Standalone recorder runs and restarts use the existing store in place.
            save_seed_consent(path)


def save_seed_consent(path: Path) -> None:
    with closing(SqliteOutbox(path)) as outbox:
        outbox.save_consent(_seed_consent())


def _seed_consent() -> ConsentChoice:
    now = datetime(2026, 11, 28, 0, 0, tzinfo=UTC)
    return ConsentChoice(
        id=CONSENT_ID,
        at=now,
        usage=False,
        crashes=False,
        exposures=False,
        agreement=Agreement(TESTER_AGREEMENT_VERSION, now),
    )


def use_memory_outbox(main_mod: Any) -> None:
    """Keep outbox and consent in memory for a disposable child process."""

    def open_outbox(_path: Path) -> SqliteOutbox:
        outbox = SqliteOutbox(":memory:")
        outbox.save_consent(_seed_consent())
        return outbox

    main_mod.boot.open_outbox = open_outbox


PERSIST_STORES = frozenset({"outbox", "learning", "collections"})


def use_memory_collections(main_mod: Any) -> Callable[[], None]:
    """Keep collections in a private named memdb for a disposable child process."""
    import sqlite3
    from uuid import uuid4

    from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
    from polyglotic_desktop.main import collections_wiring

    _ = main_mod
    uri = f"file:/collections-{uuid4()}?vfs=memdb"
    keepers: list[sqlite3.Connection] = []
    previous = collections_wiring.SqliteCollections
    patch = pytest.MonkeyPatch()

    def open_store(_path: Path | str) -> SqliteCollections:
        if not keepers:
            keepers.append(sqlite3.connect(uri, uri=True))
        return previous(uri)

    patch.setattr(collections_wiring, "SqliteCollections", open_store)

    def cleanup() -> None:
        patch.undo()
        while keepers:
            keepers.pop().close()

    return cleanup


def use_memory_stores(main_mod: Any) -> Callable[[], None]:
    """For a disposable child only. Keep real workers and create each
    connection on its owning thread, just as the file-backed factories do."""
    use_memory_outbox(main_mod)
    use_memory_learning(main_mod)
    return use_memory_collections(main_mod)


def use_memory_learning(main_mod: Any) -> None:
    main_mod.open_learning_store = lambda path: SqliteLearningStore(":memory:")


def memory_capture(patch: pytest.MonkeyPatch) -> None:
    """Encode in memory when the probe never reads or deletes the new Opus files."""
    from tests.test_audio_clips import MemorySessions

    from polyglotic_desktop.platform.session_audio import SessionAudio

    # Leave recovery, playback and deletion on the real recording directory.
    patch.setattr(SessionAudio, "open", MemorySessions().open)


def recording_outputs(
    patch: pytest.MonkeyPatch, *, persist_settings: bool, persist_logs: bool = False
) -> None:
    """Keep only outputs that the probe or a subsequent launch consumes."""
    # Keep the real handlers and privacy formatters, routing just their output
    # to per-handler streams. CrashTrace still needs a real file descriptor.
    if not persist_logs:
        patch.setattr(
            logging.handlers.RotatingFileHandler, "_open", lambda self: io.StringIO()
        )
    if not persist_settings:
        # Read the actual startup profile, but keep subsequent saves in the
        # production store's memory when no later launch consumes them.
        def open_settings(path: Path) -> JsonSettingsStore:
            store = JsonSettingsStore(path)
            store.preserve_file()
            return store

        patch.setattr(boot_module, "JsonSettingsStore", open_settings)


class EventLog:
    """Thread-safe recorder split into `start` (before quitting) and `stop`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.phase: str = "start"
        self.start: list[str] = []
        self.stop: list[str] = []
        self.notes: dict[str, Any] = {}

    def enter_stop(self) -> None:
        with self._lock:
            self.phase = "stop"

    def record(self, name: str, *, phase: str | None = None) -> None:
        with self._lock:
            target = phase or self.phase
            if target == "start":
                self.start.append(name)
            else:
                self.stop.append(name)


def _signal_receivers(
    obj: QObject, names: Sequence[str] | None = None
) -> dict[str, int]:
    """Return receiver counts for signals on `obj` via Qt's QMetaObject."""
    meta = obj.metaObject()
    found: dict[str, int] = {}
    wanted = set(names) if names is not None else None
    for index in range(meta.methodCount()):
        method = meta.method(index)
        if method.methodType() != QMetaMethod.MethodType.Signal:
            continue
        sig = bytes(method.methodSignature().data()).decode("ascii", "replace")
        short = sig.split("(", 1)[0]
        if wanted is not None and short not in wanted:
            continue
        if short in ("destroyed", "objectNameChanged"):
            continue
        count = obj.receivers("2" + sig)
        if count > 0 or wanted is not None:
            found[sig] = count
    return found


def _capture_connections(
    app: QApplication,
    app_baseline: Mapping[str, int],
    objects: Mapping[str, QObject | None],
) -> dict[str, int]:
    """Snapshot signal receiver counts for every wired shell object."""
    snapshot: dict[str, int] = {}
    app_now = _signal_receivers(
        app, ("aboutToQuit", "commitDataRequest", "applicationStateChanged")
    )
    for sig, count in sorted(app_now.items()):
        snapshot[f"app.{sig}"] = count - app_baseline.get(sig, 0)
    for label, obj in sorted(objects.items()):
        if obj is None:
            continue
        for sig, count in sorted(_signal_receivers(obj).items()):
            snapshot[f"{label}.{sig}"] = count
    return snapshot


# --- Stand-in OS adapters -----------------------------------------------------


class _FakeCopyLock:
    def __init__(self, log: EventLog, held: bool = False) -> None:
        self._log = log
        self._held = held

    def take(self) -> bool:
        self._log.record("copy_lock.take")
        return not self._held

    def release(self) -> None:
        self._log.record("copy_lock.release", phase="stop")


class _FakeAppList:
    def playing_apps(self) -> list[PlayingApp]:
        return []


class _FakeCapture:
    restarts = 0

    def __init__(self, log: EventLog, label: str, level: float = 0.25) -> None:
        self._log = log
        self._label = label
        self._level = level
        self._stopped: threading.Event | None = None
        self._thread: threading.Thread | None = None

    def start(self, on_audio: AudioCallback) -> None:
        self._stop_worker()
        self._log.record(f"capture.{self._label}.start")
        if self._level > 0:
            stopped = threading.Event()
            thread = threading.Thread(
                target=self._send_first_frame,
                args=(on_audio, stopped),
                name=f"fake-capture-{self._label}",
                daemon=True,
            )
            self._stopped = stopped
            self._thread = thread
            thread.start()

    def _send_first_frame(
        self, on_audio: AudioCallback, stopped: threading.Event
    ) -> None:
        if stopped.is_set():
            return
        import numpy as np

        frame = np.full(1600, self._level, dtype="<f4").tobytes()
        if stopped.is_set():
            return
        on_audio(0.0, frame)

    def _stop_worker(self) -> None:
        stopped, self._stopped = self._stopped, None
        thread, self._thread = self._thread, None
        if stopped is not None:
            stopped.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join()

    def stop(self) -> None:
        self._stop_worker()
        self._log.record(f"capture.{self._label}.stop", phase="stop")

    @property
    def capturing(self) -> str | None:
        return f"Fake {self._label}"

    @property
    def error(self) -> str | None:
        return None


class _FakeCredentials:
    def __init__(self, signed_in: bool) -> None:
        self._creds = DeviceCredentials(INSTALL_ID, FAKE_TOKEN) if signed_in else None
        self._install_id = INSTALL_ID if signed_in else None

    def load(self) -> DeviceCredentials | None:
        return self._creds

    def install_id(self) -> str | None:
        return self._install_id

    def save(self, credentials: DeviceCredentials) -> None:
        self._creds = credentials
        self._install_id = credentials.install_id

    def forget(self) -> None:
        self._creds = None


class _FakeHotkeys:
    available = True

    def __init__(self, log: EventLog) -> None:
        self._log = log

    def start(self) -> list[str]:
        return []

    def stop(self) -> None:
        pass


class _FakeHoldKey:
    def start(self) -> bool:
        return True

    def stop(self) -> None:
        pass


class _FakeSoundOut:
    def play(self, _audio: object, _rate: int) -> None:
        pass

    def stop(self) -> None:
        pass


class _FakeSpeaker:
    def __init__(self, log: EventLog) -> None:
        self._log = log

    def voices(self) -> tuple[object, ...]:
        return ()

    def look_for_voices(self) -> None:
        pass

    def say(self, *_args: object, **_kwargs: object) -> None:
        pass

    def read(self, *_args: object, **_kwargs: object) -> None:
        pass

    def stop(self) -> None:
        pass

    def close(self) -> None:
        self._log.record("speaker.close", phase="stop")


class _FakeOnTop:
    def game_in_front(self) -> bool:
        return False

    def put_on_top(self, _windows: Sequence[int], _lifted: Sequence[int] = ()) -> None:
        pass

    def set_normal_level(self, _windows: Sequence[int]) -> None:
        pass


class _FakeForegroundWatch:
    def __init__(self, log: EventLog) -> None:
        self._log = log

    def start(self) -> bool:
        self._log.record("in_front.start")
        return True

    def stop(self) -> None:
        self._log.record("in_front.stop", phase="stop")


class _FakeTranslocation:
    def __init__(self, log: EventLog, destination: Path) -> None:
        self._log = log
        self._destination = destination

    def translocated(self) -> bool:
        return True

    def move(self) -> Path:
        self._log.record("translocation.move")
        return self._destination

    def reopen(self, _app: Path) -> None:
        self._log.record("translocation.reopen", phase="stop")


class _FakeUpdater:
    """Stand-in Updater that records `apply_at_exit` and `restart_into`."""

    def __init__(
        self,
        log: EventLog,
        *,
        available: Update | None = None,
        installed: bool = True,
    ) -> None:
        self._log = log
        self._available = available
        self._installed = installed
        self.restarted = threading.Event()

    def installed(self) -> bool:
        return self._installed

    def find(self, _channel: str | None, _allow_downgrade: bool) -> Update | None:
        return self._available

    def download(self, _update: Update) -> None:
        pass

    def apply_at_exit(self, _update: Update, restart: bool = False) -> None:
        self._log.record(f"updater.apply_at_exit(restart={restart})", phase="stop")

    def restart_into(self, _update: Update) -> None:
        self._log.record("updater.restart_into", phase="stop")
        self.restarted.set()


def _make_os_adapters(
    main_mod: Any,
    log: EventLog,
    data: Path,
    *,
    os_name: str = "linux-6",
    lock_held: bool = False,
    signed_in: bool = True,
    with_translocation: bool = False,
    dictation: bool = True,
    list_voices_at_start: bool = False,
) -> Any:
    lock = _FakeCopyLock(log, held=lock_held)
    creds = _FakeCredentials(signed_in)

    def taskbar_id(tid: str) -> str:
        log.record("taskbar_identity")
        return tid

    return main_mod.OsAdapters(
        app_list=_FakeAppList,
        app_capture_support=lambda: AppCaptureSupport.YES,
        app_capture=lambda _pid, _name, _trial: _FakeCapture(log, "app"),
        everything_else_capture=lambda _left, _trial: _FakeCapture(log, "other"),
        system_capture=lambda _dev: _FakeCapture(log, "system"),
        mic_capture=lambda _dev: _FakeCapture(log, "mic"),
        outputs_playing=lambda: None,
        credentials=lambda _entry: creds,
        hotkeys=lambda _mapping: _FakeHotkeys(log),
        sound_out=_FakeSoundOut,
        speaker=lambda _recordings: _FakeSpeaker(log),
        start_at_sign_in=None,
        copy_lock=lambda _name: lock,
        let_to_front=lambda _pid: None,
        keys=lambda _name: False,
        on_top=_FakeOnTop,
        foreground_watch=lambda _cb: _FakeForegroundWatch(log),
        light_taskbar=lambda: False,
        taskbar_identity=taskbar_id,
        os_name=lambda: os_name,
        os_version=lambda: "1.0",
        data_folder=lambda: data,
        settings_folder=lambda: data,
        show_error=lambda title, _text: log.record(f"show_error({title})"),
        seconds_since_launch=lambda: 0.1,
        hold_key=lambda _k, _d, _u, _o: _FakeHoldKey(),
        type_text=lambda _text: False,
        keyboard_window=lambda: 0,
        sound_devices=SoundDevices,
        translocation=(
            (lambda: _FakeTranslocation(log, data / "Applications" / "Polyglotic.app"))
            if with_translocation
            else None
        ),
        dictation=dictation,
        list_voices_at_start=list_voices_at_start,
    )


class _HttpAnswer:
    def __init__(self, status: int, body: bytes = b"") -> None:
        self.status = status
        self._body = io.BytesIO(body)

    def read(self, limit: int = -1) -> bytes:
        return self._body.read(limit)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _install_check_network_standins(main_mod: Any, log: EventLog) -> None:
    """Replace network calls used by `--check-tls` and `--check-release`."""
    from polyglotic_desktop.main import diagnostics

    channel = main_mod.boot.this_copys_release().channel
    feed = json.dumps(
        {
            "Assets": [
                {
                    "Type": "Full",
                    "Version": "0.1.13",
                    "FileName": f"Polyglotic-0.1.13-{channel}-full.nupkg",
                    "Size": 100,
                    "SHA256": "ab" * 32,
                }
            ]
        }
    ).encode()
    signature = CHECK_KEY.sign(signed_feed.signed_message(channel, feed)).signature
    public = base64.b64encode(bytes(CHECK_KEY.verify_key)).decode()

    def fake_urlopen(request: Any, timeout: float = 0.0) -> _HttpAnswer:
        _ = timeout
        url = request.full_url
        if url.endswith("/health"):
            log.record("check_tls.health")
            return _HttpAnswer(200, b"ok")
        if url.endswith(f"releases.{channel}.json"):
            log.record("check_release.feed")
            return _HttpAnswer(200, feed)
        if url.endswith(".json.sig"):
            log.record("check_release.signature")
            return _HttpAnswer(200, base64.b64encode(signature))
        if url.endswith(".nupkg"):
            log.record("check_release.package_head")
            return _HttpAnswer(206, b"P")
        if url.endswith("/v1/feedback"):
            log.record("check_release.report")
            raise urllib.error.HTTPError(
                url,
                401,
                "Unauthorized",
                {},  # type: ignore[arg-type]
                io.BytesIO(b'{"error": "token_not_valid"}'),
            )
        raise AssertionError(f"unexpected URL in check stand-in: {url}")

    tls.urlopen = fake_urlopen  # type: ignore[assignment]
    tls.roots = lambda: {"count": 1}
    main_mod.FEED_KEYS = (public,)

    def fake_redeem(*_args: object, **_kwargs: object) -> object:
        log.record("check_tls.sign_in")
        return sign_in.InviteNotValid()

    sign_in.redeem = fake_redeem  # type: ignore[assignment]

    def fake_session_reached(_server: str, _seconds: float) -> str:
        log.record("check_tls.session")
        return "opened"

    pytest.MonkeyPatch().setattr(diagnostics, "session_reached", fake_session_reached)


def _wrap_deferred_modules(
    log: EventLog,
    state: dict[str, Any],
) -> None:
    """Import and wrap the modules `_start_and_run` imports after first paint.

    Importing them inside this test harness before `main.main` does not touch
    production code; `tests/test_start_imports.py` checks deferred imports
    separately in its own subprocess.
    """
    from polyglotic_desktop.connection import feedback, problem_reports
    from polyglotic_desktop.platform import dictation_mic, speech_pipeline
    from polyglotic_desktop.ui import dictation

    orig_sender_close = feedback.FeedbackSender.close

    def sender_close(self: Any) -> None:
        log.record("sender.close", phase="stop")
        orig_sender_close(self)

    feedback.FeedbackSender.close = sender_close  # type: ignore[method-assign]

    orig_problem_close = problem_reports.ProblemReportSender.close

    def problem_close(self: Any) -> None:
        log.record("problem_sender.close", phase="stop")
        orig_problem_close(self)

    problem_reports.ProblemReportSender.close = problem_close  # type: ignore[method-assign]

    orig_pipeline_init = speech_pipeline.SpeechPipeline.__init__
    orig_pipeline_stop = speech_pipeline.SpeechPipeline.stop

    def pipeline_init(self: Any, *args: Any, **kwargs: Any) -> None:
        log.record("pipeline.init")
        orig_pipeline_init(self, *args, **kwargs)

    def pipeline_stop(self: Any) -> None:
        log.record("pipeline.stop", phase="stop")
        orig_pipeline_stop(self)

    speech_pipeline.SpeechPipeline.__init__ = pipeline_init  # type: ignore[method-assign]
    speech_pipeline.SpeechPipeline.stop = pipeline_stop  # type: ignore[method-assign]

    orig_dictating_init = dictation.Dictating.__init__
    orig_dictating_stop = dictation.Dictating.stop

    def dictating_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_dictating_init(self, *args, **kwargs)
        state["dictating"] = self
        log.record("dictating.init")

    def dictating_stop(self: Any) -> None:
        if log.phase == "stop":
            log.record("dictating.stop", phase="stop")
        orig_dictating_stop(self)

    dictation.Dictating.__init__ = dictating_init  # type: ignore[method-assign]
    dictation.Dictating.stop = dictating_stop  # type: ignore[method-assign]

    orig_dmic_init = dictation_mic.DictationMic.__init__
    orig_dmic_stop = dictation_mic.DictationMic.stop

    def dmic_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_dmic_init(self, *args, **kwargs)
        log.record("dictation_mic.init")

    def dmic_stop(self: Any) -> None:
        log.record("dictation_mic.stop", phase="stop")
        orig_dmic_stop(self)

    dictation_mic.DictationMic.__init__ = dmic_init  # type: ignore[method-assign]
    dictation_mic.DictationMic.stop = dmic_stop  # type: ignore[method-assign]


def _install_run_health_wrappers(
    main_mod: Any,
    log: EventLog,
    state: dict[str, Any],
    work_dir: Path | None,
    *,
    short_freeze: bool,
    crash_before_paint: bool = False,
    recover_before_paint: bool = False,
) -> None:
    """Record shutdown order, session end, crash offers and reports sent."""
    orig_note_finish = main_mod.boot.RunningNote.finish

    def note_finish(self: Any) -> None:
        log.record("running_note.finish", phase="stop")  # only as a run ends
        orig_note_finish(self)

    main_mod.boot.RunningNote.finish = note_finish

    if crash_before_paint or recover_before_paint:
        # The interface is still being built when a callback reports an error.
        orig_new_interface = main_mod.new_interface

        def faulting_build(*args: Any, **kwargs: Any) -> Any:
            if crash_before_paint:
                plant_lines("early")
                crash_with_fatal_error()
            else:
                error = RuntimeError("synthetic recovered Qt callback during startup")
                sys.excepthook(type(error), error, None)
            return orig_new_interface(*args, **kwargs)

        main_mod.new_interface = faulting_build

    if work_dir is not None:
        started = work_dir / QUIT_STARTED
        orig_shutdown = CleanShutdown.__call__

        def timed_shutdown(self: CleanShutdown) -> None:
            if not started.exists():
                started.write_text(repr(time.time()), encoding="utf-8")
            orig_shutdown(self)

        CleanShutdown.__call__ = timed_shutdown  # type: ignore[method-assign]

    orig_session_end = main_mod.WindowsSessionEnd

    class SeenSessionEnd(orig_session_end):  # type: ignore[valid-type, misc]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            state["session_end"] = self

    main_mod.WindowsSessionEnd = SeenSessionEnd

    orig_offer = main_mod.offer_previous_crash

    def seen_offer(*args: Any, **kwargs: Any) -> Any:
        offer = orig_offer(*args, **kwargs)
        state["crash_offer"] = offer
        return offer

    main_mod.offer_previous_crash = seen_offer

    orig_submit = main_mod.submit_report_dialog
    submitted: list[dict[str, Any]] = state.setdefault("submitted", [])

    def seen_submit(
        mode: Any, text: Any, ticked: Any, *args: Any, **kwargs: Any
    ) -> Any:
        submitted.append(
            {
                "mode": mode,
                "ticked": sorted(ticked),
                "log_text": kwargs.get("log_text"),
            }
        )
        return orig_submit(mode, text, ticked, *args, **kwargs)

    main_mod.submit_report_dialog = seen_submit

    if short_freeze:
        main_mod.boot.start_freeze_watch = functools.partial(
            main_mod.boot.start_freeze_watch, **FREEZE_SHORT
        )


def _install_main_wrappers(
    main_mod: Any,
    log: EventLog,
    state: dict[str, Any],
    *,
    fake_updater: _FakeUpdater | None,
    on_linux_override: bool | None,
    tray_available: bool,
    on_exec: Callable[[QApplication], None] | None,
    hang: str | None = None,
    work_dir: Path | None = None,
) -> None:
    """Instrument `main_mod` so every lifecycle step is recorded in order."""
    if on_linux_override is not None:
        main_mod.boot.on_linux = main_mod.on_linux = lambda: on_linux_override

    QSystemTrayIcon.isSystemTrayAvailable = staticmethod(lambda: tray_available)  # type: ignore[method-assign]

    if ticks := os.environ.get(TICKS_ENV):
        from polyglotic_desktop.ui_next.kit import style

        # Qt requires files for stylesheet URLs. Reuse the parent's rendered
        # ticks and let the child render any additional colours as usual.
        paths = json.loads(ticks)
        render = style.tick
        style.tick = lambda colour: paths.get(colour) or render(colour)

    # Pre-window steps
    def wrap_fn(
        attr: str, event: str, *, owner: Any = main_mod.boot, phase: str | None = None
    ) -> None:
        orig = getattr(owner, attr)

        @functools.wraps(orig)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            log.record(event, phase=phase)
            return orig(*args, **kwargs)

        setattr(owner, attr, wrapped)

    wrap_fn("leave_packed_environment", "leave_packed_environment")
    wrap_fn("store_copy_here", "store_copy_here")
    wrap_fn("refuse_unknown_arguments", "refuse_unknown_arguments")
    wrap_fn("start_logging", "start_logging", owner=logging_module)
    wrap_fn("start_logging", "start_logging", owner=cli_module)
    wrap_fn("last_crash", "last_crash")
    wrap_fn("use_qt_platform", "use_qt_platform")
    wrap_fn("use_input_methods", "use_input_methods")
    wrap_fn("use_file_dialogs", "use_file_dialogs")
    wrap_fn("start_interface_language", "start_interface_language")
    wrap_fn("windows_deleted", "windows_deleted", owner=main_mod, phase="stop")

    # Never invoke real Velopack hooks during tests
    main_mod.boot.run_installer_hooks = lambda: log.record("run_installer_hooks")

    # Never spawn a real child process on relaunch
    def fake_relaunch(given_argv: Sequence[str] = ()) -> bool:
        log.record("relaunch_app", phase="stop")
        log.notes["relaunch_flags"] = [a for a in given_argv if a.startswith("--")]
        return True

    main_mod.relaunch_app = fake_relaunch

    # Never hit real network for packs/fonts
    main_mod._open_pack_url = lambda _req, _timeout: (_ for _ in ()).throw(
        OSError("blocked in shell net")
    )

    # CrashTrace
    orig_ct_start = main_mod.boot.CrashTrace.start
    orig_ct_stop = main_mod.boot.CrashTrace.stop

    def ct_start(self: Any) -> bool:
        log.record("crash_trace.start")
        state["crash_trace"] = self
        return bool(orig_ct_start(self))

    def ct_stop(self: Any) -> None:
        log.record("crash_trace.stop", phase="stop")
        orig_ct_stop(self)

    main_mod.boot.CrashTrace.start = ct_start
    main_mod.boot.CrashTrace.stop = ct_stop

    # CrashLog
    orig_cl_install = main_mod.boot.CrashLog.install

    def cl_install(self: Any) -> None:
        log.record("crashes.install")
        orig_cl_install(self)

    main_mod.boot.CrashLog.install = cl_install

    from polyglotic_desktop import startup_updates

    # Updater & BackgroundUpdates
    if fake_updater is not None:

        def make_fake_updater(_feed: str) -> _FakeUpdater:
            log.record("updater")
            return fake_updater

        main_mod.boot.updater = make_fake_updater
    else:
        wrap_fn("updater", "updater")

    orig_bu_check = startup_updates.BackgroundUpdates.check
    orig_bu_restart = startup_updates.BackgroundUpdates.restart_when_quitting
    orig_bu_update_now = startup_updates.BackgroundUpdates.update_now
    orig_bu_at_exit = startup_updates.BackgroundUpdates.at_exit

    def bu_check(self: Any) -> None:
        state["updates"] = self
        log.record("updates.check")
        orig_bu_check(self)

    def bu_restart(self: Any) -> None:
        log.record("updates.restart_when_quitting", phase="stop")
        orig_bu_restart(self)

    def bu_update_now(self: Any, found: Any) -> None:
        log.record("updates.update_now", phase="stop")
        orig_bu_update_now(self, found)

    def bu_at_exit(self: Any) -> None:
        log.record("updates.at_exit", phase="stop")
        orig_bu_at_exit(self)

    pytest.MonkeyPatch().setattr(startup_updates.BackgroundUpdates, "check", bu_check)
    pytest.MonkeyPatch().setattr(
        startup_updates.BackgroundUpdates, "restart_when_quitting", bu_restart
    )
    pytest.MonkeyPatch().setattr(
        startup_updates.BackgroundUpdates, "update_now", bu_update_now
    )
    pytest.MonkeyPatch().setattr(
        startup_updates.BackgroundUpdates, "at_exit", bu_at_exit
    )

    # QApplication
    orig_qapp = main_mod.boot.QApplication

    class RecordingQApplication(orig_qapp):  # type: ignore[valid-type, misc]
        def __init__(self, argv: list[str]) -> None:
            log.record("QApplication.init")
            super().__init__(argv)
            state["app"] = self
            state["app_baseline"] = _signal_receivers(
                self, ("aboutToQuit", "commitDataRequest", "applicationStateChanged")
            )

        def setQuitOnLastWindowClosed(self, on: bool) -> None:
            log.record(f"app.setQuitOnLastWindowClosed({on})")
            super().setQuitOnLastWindowClosed(on)

        def exit(self, retcode: int = 0) -> None:
            log.enter_stop()
            log.record(f"app.exit({retcode})", phase="stop")
            super().exit(retcode)

        def exec(self) -> int:
            log.record("app.exec")
            state["connections"] = _capture_connections(
                self,
                state.get("app_baseline", {}),
                {
                    "desktop": state.get("desktop"),
                    "desktop.settings": (
                        state["desktop"].settings if "desktop" in state else None
                    ),
                    "desktop.quit": (
                        state["desktop"].quit if "desktop" in state else None
                    ),
                    "desktop.feed": (
                        state["desktop"].feed if "desktop" in state else None
                    ),
                    "desktop.pause": (
                        state["desktop"].pause if "desktop" in state else None
                    ),
                    "desktop.usage": (
                        state["desktop"].usage if "desktop" in state else None
                    ),
                    "desktop.lock_windows": (
                        state["desktop"].lock_windows if "desktop" in state else None
                    ),
                    "listener": state.get("listener"),
                    "hub.window": (
                        state["interface"].hub.window if "interface" in state else None
                    ),
                    "hub.home": (
                        state["interface"].hub.home if "interface" in state else None
                    ),
                    "hub.settings": (
                        state["interface"].hub.settings
                        if "interface" in state
                        else None
                    ),
                    "hub.account": (
                        state["interface"].hub.account if "interface" in state else None
                    ),
                    "windows": (
                        state["interface"].windows if "interface" in state else None
                    ),
                    "transcripts": (
                        state["interface"].transcripts if "interface" in state else None
                    ),
                    "packs": state.get("packs"),
                    "per_app": state.get("per_app"),
                    "dictating": state.get("dictating"),
                    **{
                        f"timer.{name}": timer
                        for name, timer in state.get("timers", {}).items()
                    },
                },
            )
            if on_exec is not None:
                QTimer.singleShot(0, lambda: on_exec(self))
            return int(super().exec())

    main_mod.boot.QApplication = RecordingQApplication

    class RecordingQTimer(QTimer):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            # Deferred widgets also import from QtCore. The caption pointer
            # poll, for example, has the same interval as hearing.
            self._shell_net_name: str | None = None
            parent = self.parent()
            if parent is None or self.isSingleShot():
                return
            interface = state.get("interface")
            if parent is state.get("desktop") or (
                interface is not None and parent is interface.hub.window
            ):
                self._shell_net_name = TIMER_NAMES.get(self.interval())
                if self._shell_net_name is not None:
                    state.setdefault("timers", {}).setdefault(
                        self._shell_net_name, self
                    )

        def setObjectName(self, name: str) -> None:
            super().setObjectName(name)
            if name == "checking":
                self._shell_net_name = name
                state.setdefault("timers", {})[name] = self

        def start(self, *args: Any, **kwargs: Any) -> None:
            if self._shell_net_name is not None:
                log.record(f"timer.{self._shell_net_name}.start")
            super().start(*args, **kwargs)

        def stop(self) -> None:
            if self._shell_net_name is not None:
                log.record(f"timer.{self._shell_net_name}.stop", phase="stop")
            super().stop()

    # Late imports see QtCore directly. Eager shell modules already hold
    # their own references, including any imported under another name.
    QtCore.QTimer = RecordingQTimer  # type: ignore[misc]
    for module_name, module in sys.modules.copy().items():
        if module is not None and (
            module_name == main_mod.__name__
            or module_name.startswith(main_mod.__name__ + ".")
        ):
            for attr, value in vars(module).items():
                if value is QTimer:
                    setattr(module, attr, RecordingQTimer)

    # SecondStarts
    orig_ss_init = one_copy.SecondStarts.__init__
    orig_ss_close = one_copy.SecondStarts.close

    def ss_init(self: Any, *args: Any, **kwargs: Any) -> None:
        log.record("second_starts.init")
        orig_ss_init(self, *args, **kwargs)
        state["second_starts"] = self

    def ss_close(self: Any) -> None:
        log.record("second_starts.close", phase="stop")
        orig_ss_close(self)

    one_copy.SecondStarts.__init__ = ss_init  # type: ignore[method-assign]
    one_copy.SecondStarts.close = ss_close  # type: ignore[method-assign]

    # Watchdog
    orig_wd_start = main_mod.boot.Watchdog.start
    orig_wd_stop = main_mod.boot.Watchdog.stop

    def wd_start(self: Any) -> None:
        log.record("watchdog.start")
        orig_wd_start(self)

    def wd_stop(self: Any) -> None:
        log.record("watchdog.stop", phase="stop")
        orig_wd_stop(self)

    main_mod.boot.Watchdog.start = wd_start
    main_mod.boot.Watchdog.stop = wd_stop

    # JsonSettingsStore
    orig_store_init = JsonSettingsStore.__init__
    orig_store_close = JsonSettingsStore.close

    def store_init(self: Any, *args: Any, **kwargs: Any) -> None:
        log.record("store.init")
        orig_store_init(self, *args, **kwargs)

    def store_close(self: Any) -> None:
        log.record("store.close", phase="stop")
        orig_store_close(self)

    JsonSettingsStore.__init__ = store_init  # type: ignore[method-assign]
    JsonSettingsStore.close = store_close  # type: ignore[method-assign]

    # BackgroundOutbox
    orig_outbox_init = main_mod.boot.BackgroundOutbox.__init__
    orig_outbox_close = main_mod.boot.BackgroundOutbox.close

    def outbox_init(self: Any, *args: Any, **kwargs: Any) -> None:
        log.record("outbox.init")
        orig_outbox_init(self, *args, **kwargs)

    def outbox_close(self: Any) -> None:
        log.record("outbox.close", phase="stop")
        orig_outbox_close(self)

    main_mod.boot.BackgroundOutbox.__init__ = outbox_init
    main_mod.boot.BackgroundOutbox.close = outbox_close

    # BackgroundLearningStore (primary vs beside vs check_install's chinese/english)
    orig_bls_init = main_mod.BackgroundLearningStore.__init__
    orig_bls_close = main_mod.BackgroundLearningStore.close
    bls_count = [0]

    def bls_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_bls_init(self, *args, **kwargs)
        bls_count[0] += 1
        label = (
            "learning_store"
            if bls_count[0] == 1
            else f"beside_learning_store_{bls_count[0] - 1}"
        )
        self._shell_net_label = label
        log.record(f"{label}.init")

    def bls_close(self: Any) -> None:
        label = getattr(self, "_shell_net_label", "learning_store")
        log.record(f"{label}.close", phase="stop")
        orig_bls_close(self)

    main_mod.BackgroundLearningStore.__init__ = bls_init
    main_mod.BackgroundLearningStore.close = bls_close

    # DesktopApp
    orig_da_init = main_mod.first_window.DesktopApp.__init__
    orig_da_show_tray = main_mod.first_window.DesktopApp.show_tray
    orig_da_show_window = main_mod.first_window.DesktopApp.show_window
    orig_da_close = main_mod.first_window.DesktopApp.close

    def da_init(self: Any, *args: Any, **kwargs: Any) -> None:
        log.record("desktop.init")
        orig_da_init(self, *args, **kwargs)
        state["desktop"] = self
        if hang == "app_scan.stop" and work_dir is not None and self.apps is not None:

            def app_scan_stop() -> None:
                (work_dir / HANG_STARTED).write_text(repr(time.time()), "utf-8")
                (work_dir / "app_scan_stop_order.json").write_text(
                    json.dumps(log.stop), "utf-8"
                )
                threading.Event().wait()  # the native app scan never returns

            self.apps.stop = app_scan_stop

    def da_show_tray(self: Any) -> None:
        log.record("desktop.show_tray")
        orig_da_show_tray(self)

    def da_show_window(self: Any) -> None:
        log.record("desktop.show_window")
        orig_da_show_window(self)

    def da_close(self: Any) -> None:
        log.record("desktop.close", phase="stop")
        orig_da_close(self)

    main_mod.first_window.DesktopApp.__init__ = da_init
    main_mod.first_window.DesktopApp.show_tray = da_show_tray
    main_mod.first_window.DesktopApp.show_window = da_show_window
    main_mod.first_window.DesktopApp.close = da_close

    # AppsOneByOne
    orig_per_app_init = main_mod.first_window.AppsOneByOne.__init__

    def per_app_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_per_app_init(self, *args, **kwargs)
        state["per_app"] = self
        log.record("per_app.init")

    main_mod.first_window.AppsOneByOne.__init__ = per_app_init

    # new_interface & Interface.close (plus its 5 internal substeps)
    orig_new_interface = main_mod.new_interface

    def wrapped_new_interface(*args: Any, **kwargs: Any) -> Any:
        log.record("new_interface")
        built = orig_new_interface(*args, **kwargs)
        state["interface"] = built
        return built

    main_mod.new_interface = wrapped_new_interface

    orig_iface_close = main_mod.Interface.close

    def iface_close(self: Any) -> None:
        log.enter_stop()
        log.record("interface.close", phase="stop")
        orig_iface_close(self)

    main_mod.Interface.close = iface_close

    orig_panels_save = main_mod.Panels.save_look

    def panels_save(self: Any) -> None:
        if log.phase == "stop":
            log.record("interface.panels.save_look", phase="stop")
        orig_panels_save(self)

    main_mod.Panels.save_look = panels_save

    orig_hub_keep = main_mod.Hub.keep_size
    orig_hub_close = main_mod.Hub.close

    def hub_keep(self: Any) -> None:
        log.record("interface.hub.keep_size", phase="stop")
        orig_hub_keep(self)

    def hub_close(self: Any) -> None:
        log.record("interface.hub.close", phase="stop")
        orig_hub_close(self)

    main_mod.Hub.keep_size = hub_keep
    main_mod.Hub.close = hub_close

    orig_transcripts_close = main_mod.Transcripts.close

    def transcripts_close(self: Any) -> None:
        log.record("interface.transcripts.close", phase="stop")
        orig_transcripts_close(self)

    main_mod.Transcripts.close = transcripts_close

    orig_windows_close = main_mod.CaptionWindows.close

    def windows_close(self: Any) -> None:
        log.record("interface.windows.close", phase="stop")
        orig_windows_close(self)

    main_mod.CaptionWindows.close = windows_close

    # QtListener & caption_connection
    orig_listener_init = QtListener.__init__

    def listener_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_listener_init(self, *args, **kwargs)
        state["listener"] = self
        log.record("listener.init")

    QtListener.__init__ = listener_init  # type: ignore[method-assign]

    orig_caption_conn = wiring_module.caption_connection

    def wrapped_caption_conn(*args: Any, **kwargs: Any) -> Any:
        log.record("connection.init")
        conn = orig_caption_conn(*args, **kwargs)
        state["connection"] = conn
        orig_conn_close = conn.close

        def conn_close(timeout: float | None = None) -> None:
            log.record("connection.close", phase="stop")
            if hang == "connection.close" and work_dir is not None:
                (work_dir / HANG_STARTED).write_text(repr(time.time()), "utf-8")
                threading.Event().wait()  # a part that never returns
            orig_conn_close(timeout=timeout)

        conn.close = conn_close  # type: ignore[method-assign]
        return conn

    wiring_module.caption_connection = wrapped_caption_conn

    # PackDelivery owns both dictionary and font delivery lanes.
    orig_packs_init = main_mod.PackDelivery.__init__
    orig_packs_close = main_mod.PackDelivery.close

    def packs_init(self: Any, *args: Any, **kwargs: Any) -> None:
        log.record("packs.init")
        orig_packs_init(self, *args, **kwargs)
        state["packs"] = self

    def packs_close(self: Any) -> None:
        log.record("packs.close", phase="stop")
        orig_packs_close(self)

    main_mod.PackDelivery.__init__ = packs_init
    main_mod.PackDelivery.close = packs_close

    # UpdateShown (captures `restart_into_update` callback for update-restart tests)
    orig_us_init = main_mod.UpdateShown.__init__

    def us_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_us_init(self, *args, **kwargs)
        state["update_shown"] = self

    main_mod.UpdateShown.__init__ = us_init

    # AppHotkeys & DictationKeyHeld
    orig_ah_init = main_mod.AppHotkeys.__init__
    orig_ah_stop = main_mod.AppHotkeys.stop

    def ah_init(self: Any, *args: Any, **kwargs: Any) -> None:
        log.record("hotkeys.init")
        orig_ah_init(self, *args, **kwargs)

    def ah_stop(self: Any) -> None:
        if log.phase == "stop":
            log.record("hotkeys.stop", phase="stop")
        orig_ah_stop(self)

    main_mod.AppHotkeys.__init__ = ah_init
    main_mod.AppHotkeys.stop = ah_stop

    orig_dk_init = hotkeys_module.DictationKeyHeld.__init__
    orig_dk_stop = hotkeys_module.DictationKeyHeld.stop

    def dk_init(self: Any, *args: Any, **kwargs: Any) -> None:
        orig_dk_init(self, *args, **kwargs)
        log.record("dictation_key.init")

    def dk_stop(self: Any) -> None:
        if log.phase == "stop":
            log.record("dictation_key.stop", phase="stop")
        orig_dk_stop(self)

    hotkeys_module.DictationKeyHeld.__init__ = dk_init  # type: ignore[method-assign]
    hotkeys_module.DictationKeyHeld.stop = dk_stop  # type: ignore[method-assign]

    # ThreadPoolExecutor for pack learners
    import polyglotic_desktop.main.qt_exchange as exchange_module

    class RecordingTPE(exchange_module.ThreadPoolExecutor):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._shell_net_prefix = kwargs.get("thread_name_prefix", "")
            if self._shell_net_prefix == "pack-learner":
                log.record("pack_learners.init")
            super().__init__(*args, **kwargs)

        def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
            if self._shell_net_prefix == "pack-learner":
                log.record("pack_learners.shutdown", phase="stop")
            super().shutdown(wait=wait, cancel_futures=cancel_futures)

    exchange_module.ThreadPoolExecutor = RecordingTPE  # type: ignore[misc]

    # Background threads started directly by `_start_and_run`
    orig_thread_start = threading.Thread.start

    def recording_thread_start(self: threading.Thread) -> None:
        if self.name in ("imports", "milestones"):
            log.record(f"thread.{self.name}.start")
        orig_thread_start(self)

    threading.Thread.start = recording_thread_start  # type: ignore[method-assign]

    # Pin OS locale language list so runs are independent of runner locale.
    from polyglotic_desktop.ui import interface_language

    interface_language.windows_languages = lambda: ["en"]

    # Deferred modules
    _wrap_deferred_modules(log, state)


def prepare_dictionaries(scenario: str, work_dir: Path) -> Path:
    """Keep installed packs and the same built-ins across a profile's restarts."""
    dictionaries = work_dir / "dictionaries"
    if not dictionaries.exists() and (
        not scenario.startswith("check_") or scenario == "check_install"
    ):
        if templates := os.environ.get(DICTIONARY_TEMPLATE_ENV):
            link_sample_dictionaries(dictionaries, Path(templates))
        else:
            make_sample_dictionaries(dictionaries)
    return dictionaries


def recorder_command(scenario: str, work_dir: Path) -> list[str]:
    # Build in the parent so even callers outside tests/shell reuse its cache.
    prepare_dictionaries(scenario, work_dir)
    return [
        sys.executable,
        "-m",
        "tests.shell.recorder",
        scenario,
        "--work-dir",
        str(work_dir),
    ]


def run_scenario(
    scenario: str,
    work_dir: Path,
    *,
    fault: str | None = None,
    hang: str | None = None,
    persist: Collection[str] = (),
    record_quit: bool = False,
    pack_feed: str | None = None,
) -> dict[str, Any]:
    """Run one named shell lifecycle scenario and return its recorded trace."""
    unknown = set(persist) - PERSIST_STORES
    if unknown:
        raise ValueError(f"unknown persist store(s): {sorted(unknown)}")
    main_mod = load_main_module(fault, work_dir)
    log = EventLog()
    state: dict[str, Any] = {}
    data = work_dir / "data"
    dicts = prepare_dictionaries(scenario, work_dir)
    # The fake updater receives a private feed path but never opens it.
    updates_dir = work_dir / "updates"
    report_path = work_dir / "check-report.json"

    server: FakeServer | None = None
    server_url = "http://127.0.0.1:9"
    needs_server = scenario in (
        *WORDS_RESTART_SCENARIOS,
        "upgrade_market_refusal",
        "normal_tray_quit",
        "normal_with_beside",
        "language_relaunch",
        "linux_start_to_quit",
        "legacy_profile_restart",
        "quit_close_last_window_with_tray",
        "quit_close_last_window_no_tray_quit",
        "quit_close_last_window_no_tray_keep",
        "quit_close_last_window_neither",
        "quit_second_copy_asks_quit",
        "quit_update_restart_windows",
        "quit_update_restart_linux",
        "quit_update_restart_forced",
        "quit_windows_session_end",
        "quit_ctrl_c",
        *RUN_HEALTH_SCENARIOS,
    )
    if needs_server:
        server = FakeServer()
        server_url = server.url

    try:
        return _dispatch_scenario(
            scenario,
            main_mod,
            log,
            state,
            data=data,
            dicts=dicts,
            updates_dir=updates_dir,
            report_path=report_path,
            server_url=server_url,
            work_dir=work_dir,
            hang=hang,
            persist=frozenset(persist),
            record_quit=record_quit,
            pack_feed=pack_feed,
        )
    finally:
        if server is not None:
            server.stop()


def _dispatch_scenario(
    scenario: str,
    main_mod: Any,
    log: EventLog,
    state: dict[str, Any],
    *,
    data: Path,
    dicts: Path,
    updates_dir: Path,
    report_path: Path,
    server_url: str,
    work_dir: Path,
    hang: str | None,
    persist: frozenset[str],
    record_quit: bool,
    pack_feed: str | None,
) -> dict[str, Any]:
    # Recording probes that reopen only History, settings and audio can still
    # use fresh Learning and outbox connections. Keep those two stores together
    # when checking saved words or sync because a fresh learner resets its cursor.
    persist_set = set(persist)
    if scenario in (
        *WORDS_RESTART_SCENARIOS,
        "legacy_profile_restart",
        "check_install",
    ):
        persist_set.update(("outbox", "learning"))
    cleanup_stack = ExitStack()
    if "outbox" not in persist_set:
        use_memory_outbox(main_mod)
    if "learning" not in persist_set:
        use_memory_learning(main_mod)
    if "collections" not in persist_set:
        cleanup_stack.callback(use_memory_collections(main_mod))

    base_settings: dict[str, object] = {
        "learning": "zh",
        "whole_system": False,
        "apps": [],
        "first_run_step": "done",
    }
    if scenario == "normal_with_beside":
        base_settings["also_learning"] = ["en"]

    on_linux_override: bool | None = False
    tray_available = True
    dictation = True
    os_name = "linux-6"
    lock_held = False
    with_translocation = False
    fake_updater: _FakeUpdater | None = _FakeUpdater(
        log, available=None, installed=False
    )
    on_exec: Callable[[QApplication], None] | None = None
    direct_patch: pytest.MonkeyPatch | None = None
    pack_endpoint: Callable[..., Any] | None = None
    argv: list[str] = [
        "--data",
        str(data),
        "--dictionaries",
        str(dicts),
        "--server",
        server_url,
        "--updates",
        str(updates_dir),
    ]

    def seed() -> None:
        seed_data_folder(
            data, settings=base_settings, with_consent="outbox" in persist_set
        )
        # The lifecycle net exercises both History connections, including the
        # writer's file identity check. Only its first launch needs a copy.
        template = os.environ.get(HISTORY_TEMPLATE_ENV)
        if template and not scenario.startswith("early_exit_"):
            with (data / "history.db").open("xb") as target:
                target.write(Path(template).read_bytes())

    if scenario == "normal_tray_quit":
        seed()
        on_exec = lambda _app: state["desktop"].quit.trigger()

    elif scenario == "legacy_profile_restart":
        import traceback

        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        def inspect_profile(app: QApplication) -> None:
            try:
                hub = state["interface"].hub
                window = hub.window
                window.nav_buttons["settings"].click()
                app.processEvents()
                hub.settings.show_section("text_size")
                app.processEvents()
                size = hub.settings.text_size
                starting_size = size.value()
                assert size.isVisible()
                size.buttons[2].click()
                window.go_to("history")
                app.processEvents()
                history = state["interface"].history_page
                sessions = {}
                for row in range(history.list.count()):
                    session_id = history.list.item(row).data(Qt.ItemDataRole.UserRole)
                    if not session_id:
                        continue
                    history.list.setCurrentRow(row)
                    QTest.keyClick(history.list, Qt.Key.Key_Return)
                    app.processEvents()
                    session = history.session
                    assert session is not None and session.isVisible()
                    sessions[session_id] = {
                        "title": session.title.text(),
                        "lines": [
                            session.transcript.item(line).text()
                            for line in range(session.transcript.count())
                        ],
                    }
                    session.back.click()
                    app.processEvents()
                log.notes["legacy_profile"] = {
                    "starting_size": starting_size,
                    "sessions": sessions,
                }
            except Exception:  # noqa: BLE001 - return Qt callback errors to pytest
                log.notes["legacy_profile_failure"] = traceback.format_exc()
            finally:
                state["desktop"].quit.trigger()

        on_exec = inspect_profile

    elif scenario == "upgrade_market_refusal":
        seed()
        refusing = False

        def account_urlopen(
            request: Any, *_args: object, **_kwargs: object
        ) -> _HttpAnswer:
            url = request.full_url
            if "/v1/account" in url:
                return _HttpAnswer(
                    200,
                    json.dumps(
                        {
                            "account_id": "test-account",
                            "cohort": "open_beta",
                            "registered": True,
                            "plan": "beta_free",
                            "allowance_percent": 42,
                            "resets_at": "2027-01-01T00:00:00Z",
                        }
                    ).encode(),
                )
            if "/v1/checkout/prices" in url:
                if refusing:
                    raise urllib.error.HTTPError(
                        url,
                        403,
                        "Forbidden",
                        {},  # type: ignore[arg-type]
                        io.BytesIO(b'{"error":"market_not_available"}'),
                    )
                return _HttpAnswer(
                    200,
                    b'{"prices":[{"plan":"plus","period":"year",'
                    b'"currency":"USD","amount":"99.00",'
                    b'"renewal_amount":"119.00",'
                    b'"renewal_at":"2027-12-01T00:00:00Z"}],'
                    b'"offer":null,"tax_note":"Taxes may be added at checkout."}',
                )
            raise AssertionError(f"unexpected account URL: {url}")

        tls.urlopen = account_urlopen  # type: ignore[assignment]

        def drive_upgrade(_app: QApplication) -> None:
            def open_when_account_ready() -> None:
                if not state["interface"].hub.account.beta_plan.text():
                    QTimer.singleShot(10, open_when_account_ready)
                    return
                state["interface"].hub.home.upgrade_wanted.emit()
                QTimer.singleShot(10, refuse_when_quote_visible)

            def refuse_when_quote_visible() -> None:
                nonlocal refusing
                hub = state["interface"].hub
                page = hub.window.pages.get("upgrade")
                if page is None or page.choices.count() == 0:
                    QTimer.singleShot(10, refuse_when_quote_visible)
                    return
                refusing = True
                hub.home.upgrade_wanted.emit()
                QTimer.singleShot(10, finish_when_refused)

            def finish_when_refused() -> None:
                page = state["interface"].hub.window.pages.get("upgrade")
                if page is None or not page.message.text():
                    QTimer.singleShot(10, finish_when_refused)
                    return
                log.notes["upgrade_refusal"] = {
                    "message": page.message.text(),
                    "choices": page.choices.count(),
                    "renewal_visible": page.renewal.isVisibleTo(page),
                    "tax_visible": page.tax_note.isVisibleTo(page),
                }
                state["desktop"].quit.trigger()

            open_when_account_ready()

        on_exec = drive_upgrade

    elif scenario == "linux_start_to_quit":
        base_settings["learning"] = "ja"
        seed()
        on_linux_override = True
        dictation = False
        from tests.packs_server import StandIn
        from tests.packs_storage import PUBLIC
        from tests.test_font_packs import built_faces, publish

        from polyglotic_desktop.adapters.pack_downloads import PackDeliveries

        # The normal app receives the same signed list through its two real
        # transports.  Its first injected request is the dictionary lane; hold
        # that response while the font lane uses the direct list route and the
        # injected payload route.
        bucket = work_dir / "font-bucket"
        with pytest.MonkeyPatch.context() as publish_environment:
            assert (
                publish(
                    publish_environment,
                    bucket,
                    built_faces(work_dir / "faces", "notosansjp"),
                )
                == 0
            )
        font_server = StandIn(bucket)
        font_server.__enter__()
        argv.extend(["--packs-from", font_server.base, "--packs-key", PUBLIC])

        dictionary_gate = threading.Event()
        dictionary_waiting = threading.Event()
        injected: list[str] = []
        direct: list[str] = []
        dictionary_list_held = False

        def routed_open(request: Any, timeout: float) -> Any:
            nonlocal dictionary_list_held
            injected.append(request.full_url)
            if (
                request.full_url.endswith("/packs/v1/list.signed")
                and not dictionary_list_held
            ):
                dictionary_list_held = True
                dictionary_waiting.set()
                if not dictionary_gate.wait(15):
                    raise TimeoutError("dictionary gate was not released")
            return direct_open(request, timeout=timeout)

        main_mod._open_pack_url = routed_open
        direct_open = signed_feed.urllib.request.urlopen

        def record_direct(request: Any, *args: Any, **kwargs: Any) -> Any:
            direct.append(
                request.full_url if hasattr(request, "full_url") else str(request)
            )
            return direct_open(request, *args, **kwargs)

        direct_patch = pytest.MonkeyPatch()
        direct_patch.setattr(signed_feed.urllib.request, "urlopen", record_direct)
        closed_lanes: list[str] = []
        log.notes["pack_worker_shutdown"] = closed_lanes
        close_worker = PackDeliveries.close

        def record_worker_close(worker: PackDeliveries) -> None:
            close_worker(worker)
            closed_lanes.append(worker.folder.folder.name)

        direct_patch.setattr(PackDeliveries, "close", record_worker_close)

        registered = threading.Event()
        registered_families: list[str] = []
        add_faces = main_mod.boot.caption_faces.add

        def record_faces(paths: Any) -> Any:
            families = add_faces(paths)
            registered_families.extend(families)
            if families and all(QFontDatabase.hasFamily(family) for family in families):
                registered.set()
            return families

        main_mod.boot.caption_faces.add = record_faces
        font_language_seeded = False
        proof_deadline = time.monotonic() + 15

        class RepaintAfterFont(QObject):
            repainted = False

            def eventFilter(self, watched: QObject, event: QEvent) -> bool:
                if registered.is_set() and event.type() == QEvent.Type.UpdateRequest:
                    self.repainted = True
                return False

        repaint = RepaintAfterFont()

        def grab_main_window_then_quit(app: QApplication) -> None:
            """Keep the journey's proof at the learner-visible Qt boundary."""
            nonlocal font_language_seeded
            if not font_language_seeded:
                font_language_seeded = True
                state["interface"].hub.window.installEventFilter(repaint)
                state["interface"].hub.window.go_to("learning")
                from polyglotic_desktop.ui_next.views.panels import SessionLanguages

                state["interface"].panels.languages.follow(
                    SessionLanguages(in_use=("ja",))
                )
            if not (
                dictionary_waiting.is_set()
                and registered.is_set()
                and repaint.repainted
            ):
                if time.monotonic() >= proof_deadline:
                    log.notes["automatic_fonts"] = {
                        "dictionary_held": not dictionary_gate.is_set(),
                        "direct": [
                            url.removeprefix(font_server.base) for url in direct
                        ],
                        "injected": [
                            url.removeprefix(font_server.base) for url in injected
                        ],
                        "registered_families": registered_families,
                        "repainted": repaint.repainted,
                    }
                    dictionary_gate.set()
                    state["desktop"].quit.trigger()
                    font_server.__exit__()
                    return
                QTimer.singleShot(10, lambda: grab_main_window_then_quit(app))
                return
            log.notes["automatic_fonts"] = {
                "dictionary_held": not dictionary_gate.is_set(),
                "direct": [url.removeprefix(font_server.base) for url in direct],
                "injected": [url.removeprefix(font_server.base) for url in injected],
                "registered_families": registered_families,
                "repainted": repaint.repainted,
            }
            app.processEvents()
            frame = state["interface"].hub.window.grab()
            log.notes["main_window_grab"] = {
                "is_null": frame.isNull(),
                "width": frame.width(),
                "height": frame.height(),
            }
            dictionary_gate.set()
            state["desktop"].quit.trigger()
            font_server.__exit__()

        on_exec = grab_main_window_then_quit

    elif scenario in PACK_REOPEN_SCENARIOS:
        from tests.packs_storage import PUBLIC
        from tests.shell.pack_cold_reopen import attach_pack_journey

        install = scenario == "signed_dictionary_install"
        if install:
            seed_data_folder(
                data,
                settings={**base_settings, "apps": ["app"], "source_chosen": True},
                with_consent=False,
            )
        assert pack_feed is not None
        feed = pack_feed
        argv.extend(["--packs-from", feed, "--packs-key", PUBLIC])
        direct_patch = pytest.MonkeyPatch()
        on_exec, pack_endpoint = attach_pack_journey(
            log, state, direct_patch, feed, install=install
        )

    elif scenario == "normal_with_beside":
        seed()

        def wait_for_beside_then_quit(_app: QApplication) -> None:
            desktop = state["desktop"]
            if desktop.tools is not None and len(desktop.tools.every) >= 2:
                desktop.quit.trigger()
            else:
                QTimer.singleShot(10, lambda: wait_for_beside_then_quit(_app))

        on_exec = wait_for_beside_then_quit

    elif scenario == "language_relaunch":
        seed()
        on_exec = lambda _app: state[
            "interface"
        ].hub.settings.language_restart_wanted.emit()

    elif scenario == "early_exit_moved_to_applications":
        seed()
        with_translocation = True
        orig_moved = main_mod.boot.moved_to_applications

        def moved_auto(place: Any, settings: Any) -> bool:
            return bool(orig_moved(place, settings, offer=lambda p: p.move()))

        main_mod.boot.moved_to_applications = moved_auto

    elif scenario == "early_exit_restart_for_language":
        seed()

        def first_run_restart(
            _store: Any, learner: Any, *_args: Any, **_kwargs: Any
        ) -> Any:
            _tools, learning_store = learner(False)
            log.enter_stop()
            learning_store.close()
            raise main_mod.first_window.RestartForLanguage

        main_mod.first_window.first_run = first_run_restart

    elif scenario == "early_exit_not_agreed":
        seed()

        def first_run_not_agreed(
            _store: Any, learner: Any, *_args: Any, **_kwargs: Any
        ) -> Any:
            _tools, learning_store = learner(False)
            log.enter_stop()
            learning_store.close()
            raise main_mod.first_window.NotAgreed

        main_mod.first_window.first_run = first_run_not_agreed

    elif scenario == "check_install":
        # The diagnostic creates its own temporary settings and learners.
        # --data is only the folder it inspects and uses for the pack check.
        data.mkdir(parents=True, exist_ok=True)
        fake_updater = _FakeUpdater(log, available=None, installed=False)
        argv = [
            "--check-install",
            str(report_path),
            "--dictionaries",
            str(dicts),
            "--data",
            str(data),
        ]

    elif scenario in ("check_capture_non_windows", "check_capture_windows"):
        os_name = "windows-11" if scenario == "check_capture_windows" else "linux-6"
        argv = ["--check-capture", str(report_path)]

    elif scenario == "check_parity_non_macos":
        os_name = "linux-6"
        argv = ["--check-parity", str(report_path)]

    elif scenario == "check_tls":
        _install_check_network_standins(main_mod, log)
        argv = ["--check-tls", str(report_path), "--server", "https://api.example"]

    elif scenario == "check_release":
        _install_check_network_standins(main_mod, log)
        argv = [
            "--check-release",
            str(report_path),
            "--server",
            "https://api.example",
            "--updates",
            "https://updates.example/",
        ]

    elif scenario == "quit_close_last_window_with_tray":
        seed()

        def close_with_tray(app: QApplication) -> None:
            hub = state["interface"].hub
            hidden: list[bool] = []
            hub.window.hidden_to_tray.connect(lambda: hidden.append(True))
            log.enter_stop()
            hub.window.close()
            app.processEvents()
            log.notes["window_visible_after_close"] = hub.window.isVisible()
            log.notes["hidden_to_tray_emitted"] = bool(hidden)
            log.notes["quit_triggered_by_close"] = "app.exit(0)" in log.stop
            # Capture stop steps triggered by close itself, then end the loop
            # without letting teardown masquerade as close-triggered steps.
            log.notes["stop_during_action"] = list(log.stop)
            QApplication.exit(0)

        on_exec = close_with_tray

    elif scenario == "quit_close_last_window_no_tray_quit":
        seed()
        tray_available = False

        def close_no_tray_quit(_app: QApplication) -> None:
            hub = state["interface"].hub
            hub.keep_running = lambda _parent: False
            log.enter_stop()
            hub.window.close()

        on_exec = close_no_tray_quit

    elif scenario == "quit_close_last_window_no_tray_keep":
        seed()
        tray_available = False

        def close_no_tray_keep(app: QApplication) -> None:
            hub = state["interface"].hub
            hub.keep_running = lambda _parent: True
            log.enter_stop()
            hub.window.close()
            app.processEvents()
            log.notes["window_visible_after_close"] = hub.window.isVisible()
            log.notes["stop_during_action"] = list(log.stop)
            QApplication.exit(0)

        on_exec = close_no_tray_keep

    elif scenario == "quit_close_last_window_neither":
        seed()
        tray_available = False

        def close_neither(app: QApplication) -> None:
            hub = state["interface"].hub
            hub.window.keep_in_tray = False
            hub.window.no_tray = False
            log.enter_stop()
            closed = hub.window.close()
            app.processEvents()
            log.notes["close_accepted"] = bool(closed)
            log.notes["quit_on_last_window_closed"] = app.quitOnLastWindowClosed()
            log.notes["stop_during_action"] = list(log.stop)
            QApplication.exit(0)

        on_exec = close_neither

    elif scenario == "quit_second_copy_asks_quit":
        seed()

        def send_quit_over_socket(app: QApplication) -> None:
            name = one_copy.copy_name(data, one_copy.user())
            log.enter_stop()
            # 1) Send "quit\n" directly to SecondStarts socket
            sock = QLocalSocket()
            sock.connectToServer(name)
            connected = sock.waitForConnected(2000)
            greeting = b""
            reply = b""
            if connected:
                deadline = time.monotonic() + 2.0
                while not sock.canReadLine() and time.monotonic() < deadline:
                    app.processEvents()
                    sock.waitForReadyRead(20)
                greeting = bytes(sock.readLine(64).data()).strip()
                sock.write(b"quit\n")
                sock.flush()
                deadline = time.monotonic() + 0.5
                while (
                    sock.state() == QLocalSocket.LocalSocketState.ConnectedState
                    and time.monotonic() < deadline
                ):
                    app.processEvents()
                    sock.waitForReadyRead(20)
                reply = bytes(sock.readAll().data()).strip()
            sock.abort()
            app.processEvents()
            log.notes["socket_connected"] = connected
            log.notes["greeting_prefix"] = greeting.split(b" ")[0].decode(
                "ascii", "replace"
            )
            log.notes["quit_command_reply"] = reply.decode("ascii", "replace")
            log.notes["supported_commands"] = list(one_copy.COMMANDS)
            log.notes["stop_during_action"] = list(log.stop)
            QApplication.exit(0)

        on_exec = send_quit_over_socket

    elif scenario == "quit_second_copy_second_process_show":
        lock_held = True

        def fake_one_copy_start(
            _take: object, _ask: object, show: bool, *_args: object, **_kwargs: object
        ) -> one_copy.Start:
            log.record(f"one_copy.start(show={show})")
            return one_copy.Start.SHOWN

        one_copy.start = fake_one_copy_start  # type: ignore[assignment]

    elif scenario == "quit_second_copy_cli_flag":
        argv = ["--data", str(data), "--quit"]

    elif scenario == "quit_update_restart_windows":
        seed()
        on_linux_override = False
        update = Update("9.9.9")
        fake_updater = _FakeUpdater(log, available=update, installed=True)

        def trigger_restart_win(_app: QApplication) -> None:
            updates = state["updates"]
            updates._worker.submit(lambda: None).result(timeout=5)
            state["desktop"].install_update.trigger()

        on_exec = trigger_restart_win

    elif scenario == "quit_update_restart_linux":
        seed()
        on_linux_override = True
        dictation = False
        update = Update("9.9.9")
        fake_updater = _FakeUpdater(log, available=update, installed=True)

        def trigger_restart_linux(_app: QApplication) -> None:
            updates = state["updates"]
            updates._worker.submit(lambda: None).result(timeout=5)
            state["desktop"].install_update.trigger()

        on_exec = trigger_restart_linux

    elif scenario == "quit_update_restart_forced":
        seed()
        on_linux_override = False
        update = Update("9.9.9")
        fake_updater = _FakeUpdater(log, available=update, installed=True)

        def trigger_forced_update(app: QApplication) -> None:
            updates = state["updates"]
            updates._worker.submit(lambda: None).result(timeout=5)
            log.enter_stop()
            state["listener"].status_changed(
                Status(SessionState.STOPPED, stopped=StopReason.UPDATE_REQUIRED)
            )
            deadline = time.monotonic() + 5.0
            while not fake_updater.restarted.is_set() and time.monotonic() < deadline:
                app.processEvents()
                time.sleep(0.01)
            log.notes["updater_restart_into_called"] = fake_updater.restarted.is_set()
            log.notes["stop_during_action"] = list(log.stop)
            QApplication.exit(0)

        on_exec = trigger_forced_update

    elif scenario == "quit_windows_session_end":
        seed()
        tray_available = True

        def end_session(app: QApplication) -> None:
            """Exercise the native adapter in Windows message order.

            A session-end query can still be cancelled by another app.
            Actual session end must finish shutdown before returning.
            """
            session_end = state["session_end"]
            note = data / "running.json"
            commit_receivers = app.receivers("2commitDataRequest(QSessionManager&)")
            save_receivers = app.receivers("2saveStateRequest(QSessionManager&)")
            log.enter_stop()
            session_end.message(WM_QUERYENDSESSION)
            log.notes["after_query"] = {"stop": list(log.stop), "note": note.exists()}
            session_end.message(WM_ENDSESSION, ending=False)
            log.notes["after_cancelled_end"] = {
                "stop": list(log.stop),
                "note": note.exists(),
            }
            session_end.message(WM_ENDSESSION, ending=True)
            log.notes["note_after_end"] = note.exists()
            log.notes["commitDataRequest_receivers"] = commit_receivers
            log.notes["saveStateRequest_receivers"] = save_receivers
            QApplication.exit(0)  # as Qt quits after the end's aboutToQuit

        on_exec = end_session

    elif scenario == "quit_ctrl_c":
        seed()

        def press_ctrl_c(_app: QApplication) -> None:
            log.enter_stop()
            signal.raise_signal(signal.SIGINT)  # as Ctrl+C in the console

        on_exec = press_ctrl_c

    elif scenario in WORDS_RESTART_SCENARIOS:
        from tests.shell.cantonese_words import reopen_in_words, save_from_caption

        if scenario == "cantonese_caption_save":
            seed_data_folder(
                data,
                settings={
                    **base_settings,
                    "window_theme": "light",
                    "history_enabled": True,
                    "kept_session_notice_shown": True,
                    "source_chosen": True,
                    "apps": ["app"],
                },
            )

        def caption_words(_app: QApplication) -> None:
            desktop = state["desktop"]
            interface = state["interface"]
            try:
                if scenario == "cantonese_caption_save":
                    log.notes["words_restart"] = save_from_caption(
                        interface, desktop, data
                    )
                else:
                    log.notes["words_restart"] = reopen_in_words(interface, desktop)
            except Exception:  # noqa: BLE001 - record Qt callback failures before quitting
                log.notes["words_restart_error"] = traceback.format_exc()
            finally:
                desktop.quit.trigger()

        on_exec = caption_words

    elif scenario in RUN_HEALTH_SCENARIOS:
        if not (data / "settings.json").exists():  # the runs before kept theirs
            seed()
        on_exec = _run_health_action(scenario, state, log, data)

    else:
        raise ValueError(f"unknown scenario: {scenario!r}")

    fake_os = _make_os_adapters(
        main_mod,
        log,
        data,
        os_name=os_name,
        lock_held=lock_held,
        signed_in=True,
        with_translocation=with_translocation,
        dictation=dictation,
        list_voices_at_start=False,
    )
    main_mod.boot.os_adapters = lambda system=sys.platform: fake_os

    _install_main_wrappers(
        main_mod,
        log,
        state,
        fake_updater=fake_updater,
        on_linux_override=on_linux_override,
        tray_available=tray_available,
        on_exec=on_exec,
        hang=hang,
        work_dir=work_dir,
    )
    if scenario == "check_install":
        from polyglotic_desktop.main import diagnostics

        # The install check gets its services from the composition root.
        main_mod.os_adapters = main_mod.boot.os_adapters
        main_mod.updater = main_mod.boot.updater
        direct_patch = pytest.MonkeyPatch()
        direct_patch.setattr(diagnostics, "QApplication", main_mod.boot.QApplication)
    if scenario == "linux_start_to_quit":
        # This scenario deliberately replaces the general shell-net refusal
        # with its two observed local transport lanes.
        main_mod._open_pack_url = routed_open
    if pack_endpoint is not None:
        assert direct_patch is not None
        direct_patch.setattr(main_mod, "_open_pack_url", pack_endpoint)
    _install_run_health_wrappers(
        main_mod,
        log,
        state,
        work_dir if record_quit else None,
        short_freeze=scenario == "freeze_traced",
        crash_before_paint=scenario == "crash_before_paint",
        recover_before_paint=scenario == "crash_recoverable_before_paint",
    )

    exit_code: int | str | None = None
    try:
        main_mod.main(argv)
    except SystemExit as ended:
        exit_code = ended.code if isinstance(ended.code, int) else str(ended.code)
        log.record(f"sys.exit({exit_code})", phase="stop")
    finally:
        cleanup_stack.close()
        if direct_patch is not None:
            direct_patch.undo()
        # Close any background worker left open by an early exit so the
        # subprocess exits cleanly without altering the recorded trace.
        updates_obj = state.get("updates")
        if updates_obj is not None and not updates_obj._worker._shutdown:
            updates_obj._worker.shutdown(wait=False, cancel_futures=True)
        ct = state.get("crash_trace")
        if ct is not None and ct._stream is not None:
            ct._stream.close()
            ct._stream = None

    if report_path.is_file():
        report = json.loads(report_path.read_text(encoding="utf-8"))
        log.notes["check_ok"] = report.get("ok")

    result: dict[str, Any] = {
        "scenario": scenario,
        "exit_code": exit_code,
        "start": log.start,
        "stop": log.notes.get("stop_during_action", log.stop),
        # not in the recorded orders: whether this run's note outlived it
        "running_note_left": (data / "running.json").exists(),
    }
    if "connections" in state:
        result["connections"] = state["connections"]
    if log.notes:
        result["notes"] = {
            k: v for k, v in log.notes.items() if k != "stop_during_action"
        }
    return result


RUN_HEALTH_SCENARIOS: tuple[str, ...] = (
    "freeze_traced",
    "crash_fatal",
    "crash_before_paint",
    "crash_recoverable",
    "crash_recoverable_before_paint",
    "crash_offer_send",
    "crash_offer_dont_send",
)
"""These scenarios share a data folder and check persisted state across runs.
They have no recorded event order."""


def plant_lines(run: str) -> None:
    """Lines a run writes in its log: one of the app's own, naming the run;
    one of a library's and a value carried onto a line of its own, each
    with a planted caption; and the home folder in one of the app's."""
    ours = logging.getLogger(APP_LINE)
    ours.info("shell net: run %s", run)
    ours.info("shell net: a file under %s", Path.home() / "private.txt")
    ours.info("shell net: a value over two lines\n%s", PLANTED)
    logging.getLogger(OTHER_LINE).warning("shell net: %s", PLANTED)


def block_interface_thread(seconds: float) -> None:
    """The interface thread stuck, as a hung part would leave it."""
    time.sleep(seconds)


def crash_with_fatal_error() -> None:
    """Trigger an access violation outside Python's exception handling.

    On Windows, raising a signal can run library detach code after other
    threads have stopped and hang during teardown. A null read lets
    Windows end the process immediately.
    """
    faulthandler._read_null()  # type: ignore[attr-defined]


def _run_health_action(
    scenario: str, state: dict[str, Any], log: EventLog, data: Path
) -> Callable[[QApplication], None]:
    """What each of `RUN_HEALTH_SCENARIOS` does once the app is running."""
    trace = data / "logs" / "crash.log"

    def freeze(app: QApplication) -> None:
        plant_lines("A")
        app.processEvents()  # a heartbeat or two first
        block_interface_thread(1.5)  # three times the shortened limit
        text = trace.read_text("utf-8", errors="replace")
        log.notes["trace_has_blocker"] = "in block_interface_thread" in text
        log.notes["trace_names_its_run"] = text.startswith("Polyglotic run ")
        state["desktop"].quit.trigger()

    def crash(_app: QApplication) -> None:
        plant_lines("B")
        crash_with_fatal_error()

    def recoverable(_app: QApplication) -> None:
        error = RuntimeError("synthetic recovered Qt callback")
        sys.excepthook(type(error), error, None)
        state["desktop"].quit.trigger()

    def offered(choice: str) -> Callable[[QApplication], None]:
        def act(app: QApplication) -> None:
            offer = state.get("crash_offer")
            home = state["interface"].hub.home
            report = home.findChild(QPushButton, "home.crash.send")
            log.notes["home_crash_offer_shown"] = report is not None
            submitted = state.setdefault("submitted", [])
            log.notes["offer_shown"] = offer is not None and offer.isVisible()
            log.notes["sent_before_a_choice"] = list(submitted)
            if offer is not None:
                offer.see.click()
                log.notes["preview_shown"] = offer.preview.isVisible()
                log.notes["preview"] = offer.preview.toPlainText()
                (offer.send if choice == "send" else offer.dismiss).click()
                app.processEvents()
            dialogs = [
                w
                for w in QApplication.topLevelWidgets()
                if w.objectName() == "ProblemReportDialog" and w.isVisible()
            ]
            log.notes["report_dialog_shown"] = bool(dialogs)
            if dialogs:
                dialog: Any = dialogs[0]  # a ProblemReportDialog
                dialog.text.setPlainText("It closed while I was watching.")
                app.processEvents()
                dialog.send.click()
                app.processEvents()
            log.notes["submitted"] = list(submitted)
            state["desktop"].quit.trigger()

        return act

    actions: dict[str, Callable[[QApplication], None]] = {
        "freeze_traced": freeze,
        "crash_fatal": crash,
        "crash_before_paint": crash,  # never reached: it faults before the loop
        "crash_recoverable": recoverable,
        "crash_recoverable_before_paint": lambda _app: state["desktop"].quit.trigger(),
        "crash_offer_send": offered("send"),
        "crash_offer_dont_send": offered("dont"),
    }
    return actions[scenario]


ALL_SCENARIOS: tuple[str, ...] = (
    "normal_tray_quit",
    "linux_start_to_quit",
    "normal_with_beside",
    "language_relaunch",
    "early_exit_moved_to_applications",
    "early_exit_restart_for_language",
    "early_exit_not_agreed",
    "check_install",
    "check_capture_non_windows",
    "check_capture_windows",
    "check_parity_non_macos",
    "check_tls",
    "check_release",
    "quit_close_last_window_with_tray",
    "quit_close_last_window_no_tray_quit",
    "quit_close_last_window_no_tray_keep",
    "quit_close_last_window_neither",
    "quit_second_copy_asks_quit",
    "quit_second_copy_second_process_show",
    "quit_second_copy_cli_flag",
    "quit_update_restart_windows",
    "quit_update_restart_linux",
    "quit_update_restart_forced",
    "quit_windows_session_end",
    "quit_ctrl_c",
)


SHARED_FIELDS = ("start", "stop", "connections")


def baseline_json(recorded: dict[str, dict[str, Any]]) -> str:
    """Keep each distinct trace or connection map at its first scenario.

    A later scenario names that scenario only for fields that match exactly.
    Single-scenario probes always carry the full observations.
    """
    rows: dict[str, dict[str, Any]] = {}
    for name, result in recorded.items():
        row = result.copy()
        for field in SHARED_FIELDS:
            if field not in result:
                continue
            for previous, other in rows.items():
                if field in other and result[field] == other[field]:
                    row[field] = previous
                    break
        rows[name] = row
    return json.dumps(rows, indent=2) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Record one shell lifecycle scenario.")
    parser.add_argument(
        "scenario",
        choices=(
            *ALL_SCENARIOS,
            *RUN_HEALTH_SCENARIOS,
            *WORDS_RESTART_SCENARIOS,
            *PACK_REOPEN_SCENARIOS,
            "upgrade_market_refusal",
            "legacy_profile_restart",
            "all",
        ),
    )
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--pack-feed")
    parser.add_argument("--fault", choices=FAULTS, default=None)
    parser.add_argument("--hang", choices=HANGS, default=None)
    parser.add_argument("--record-quit", action="store_true")
    parser.add_argument("--print-b64", action="store_true")
    parsed = parser.parse_args()
    if parsed.scenario == "all":
        import subprocess
        import zlib

        if parsed.out is None:
            parser.error("all requires --out")
        recorded: dict[str, dict[str, Any]] = {}
        for name in ALL_SCENARIOS:
            sub_dir = parsed.work_dir / name
            done = subprocess.run(
                recorder_command(name, sub_dir),
                capture_output=True,
                text=True,
                check=False,
                timeout=120,
            )
            if done.returncode != 0:
                raise SystemExit(
                    f"scenario {name} failed ({done.returncode}):\n"
                    f"STDOUT:\n{done.stdout[-2000:]}\nSTDERR:\n{done.stderr[-2000:]}"
                )
            recorded[name] = read_result(done.stdout)
        payload = baseline_json(recorded)
        parsed.out.parent.mkdir(parents=True, exist_ok=True)
        parsed.out.write_text(payload, encoding="utf-8")
        if parsed.print_b64:
            blob = base64.b64encode(zlib.compress(payload.encode("utf-8"), 9)).decode(
                "ascii"
            )
            print("SHELL_NET_B64_BEGIN")
            for i in range(0, len(blob), 100):
                print(blob[i : i + 100])
            print("SHELL_NET_B64_END")
        return
    with pytest.MonkeyPatch.context() as patch:
        # Crash offers read the preceding run's logs and running note. Hangs
        # also need the real shutdown log after the deadline kills the app.
        if parsed.scenario in ALL_SCENARIOS + RUN_HEALTH_SCENARIOS:
            recording_outputs(
                patch,
                persist_settings=False,
                persist_logs=parsed.hang is not None
                or parsed.scenario in RUN_HEALTH_SCENARIOS,
            )
        elif parsed.scenario in PACK_REOPEN_SCENARIOS:
            recording_outputs(patch, persist_settings=True, persist_logs=False)
        result = run_scenario(
            parsed.scenario,
            parsed.work_dir,
            fault=parsed.fault,
            hang=parsed.hang,
            record_quit=parsed.record_quit or parsed.hang is not None,
            pack_feed=parsed.pack_feed,
        )
    if parsed.out is None:
        send_result(result)
        return
    parsed.out.parent.mkdir(parents=True, exist_ok=True)
    parsed.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
