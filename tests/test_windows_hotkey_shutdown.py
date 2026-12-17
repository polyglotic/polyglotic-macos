"""Windows session-end teardown with real registrations, without typing anything."""

import ctypes
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes

import pytest
from tools.pytest_budgets_not_judged import budgets_not_judged

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from polyglotic_desktop.adapters.run_health import CleanShutdown
from polyglotic_desktop.adapters.windows_session import WM_ENDSESSION, WindowsSessionEnd
from polyglotic_desktop.platform.windows.hotkeys import (
    WM_APP_HOOK_HOTKEY,
    WM_HOTKEY,
    WM_QUIT,
    GlobalHotkeys,
    HoldKey,
)

CHORD = "ctrl+alt+shift+q"
HOLD = "ctrl+alt+shift+pause"

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.PostThreadMessageW.restype = wintypes.BOOL
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD


@contextmanager
def owner() -> Iterator[tuple[GlobalHotkeys, threading.Event]]:
    pressed = threading.Event()
    first = GlobalHotkeys({CHORD: pressed.set})
    try:
        if first.start():
            pytest.skip("Windows refused the first registration")
        yield first, pressed
    finally:
        first.stop()


@pytest.mark.timing
def test_session_end_stops_the_second_copys_hook_and_held_key() -> None:
    with owner() as (first, pressed):
        fired, down, up = threading.Event(), threading.Event(), threading.Event()
        second = GlobalHotkeys({CHORD: fired.set})
        held = HoldKey(HOLD, down.set, up.set, key_down=lambda _vk: True)
        before = set(threading.enumerate())
        try:
            assert second.start() == second.hooked == [CHORD]
            assert held.start()
            second.post(CHORD)
            held.post()
            assert fired.wait(5) and down.wait(5)
            workers = [
                t
                for t in threading.enumerate()
                if t not in before and t.name in {"hotkeys", "hold-key"}
            ]
            assert len(workers) == 2
            overdue: list[str] = []
            end = WindowsSessionEnd(
                CleanShutdown(
                    [("hotkeys", second.stop), ("dictation", held.stop)],
                    timed_out=overdue.append,
                    force_exit=lambda _: None,
                )
            )
            start = time.perf_counter()
            end.message(WM_ENDSESSION)
            elapsed = time.perf_counter() - start
            assert not overdue
            assert up.is_set()
            assert not any(t.is_alive() for t in workers)
            assert second._hook_handle is None
            first.post(CHORD)
            assert pressed.wait(5)
            if not budgets_not_judged():
                assert elapsed < 1
        finally:
            second.stop()
            held.stop()


def test_stop_discards_hotkeys_queued_behind_a_running_callback() -> None:
    entered = threading.Event()
    saw_stop = threading.Event()
    calls = 0

    def callback() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            if kernel32.WaitForSingleObject(hotkeys._worker._stop, 5000) == 0:
                saw_stop.set()

    hotkeys = GlobalHotkeys({CHORD: callback})
    try:
        hotkeys.start()
        hotkeys.post(CHORD)
        assert entered.wait(5)
        for message in (WM_HOTKEY, WM_APP_HOOK_HOTKEY):
            assert user32.PostThreadMessageW(hotkeys._thread_id, message, 1, 0)
        hotkeys.stop()
        assert saw_stop.is_set()
        assert calls == 1
    finally:
        hotkeys.stop()


@pytest.mark.parametrize("held", [False, True], ids=["fallback", "hold"])
def test_stop_survives_a_full_windows_message_queue(held: bool) -> None:
    full = threading.Event()
    saw_stop = threading.Event()
    workers: list[threading.Thread] = []
    errors: list[int] = []

    def fill_queue() -> None:
        workers.append(threading.current_thread())
        # WM_NULL is harmless. A full queue refuses even a posted WM_QUIT.
        while user32.PostThreadMessageW(threading.get_native_id(), 0, 0, 0):
            pass
        errors.append(ctypes.get_last_error())
        full.set()
        if kernel32.WaitForSingleObject(worker._worker._stop, 5000) == 0:
            saw_stop.set()

    with owner():
        worker: GlobalHotkeys | HoldKey
        if held:
            worker = HoldKey(HOLD, fill_queue, lambda: None, key_down=lambda _vk: True)
        else:
            worker = GlobalHotkeys({CHORD: fill_queue})
        try:
            if isinstance(worker, HoldKey):
                assert worker.start()
                worker.post()
            else:
                assert worker.start() == worker.hooked == [CHORD]
                worker.post(CHORD)
            assert full.wait(5)
            assert errors == [1816]  # ERROR_NOT_ENOUGH_QUOTA
            (thread,) = workers
            worker.stop()
            assert not thread.is_alive()
            assert saw_stop.is_set()
        finally:
            # Rescue a regressed worker once its queue has drained.
            for thread in workers:
                if thread.is_alive():
                    user32.PostThreadMessageW(thread.native_id, WM_QUIT, 0, 0)
            worker.stop()
