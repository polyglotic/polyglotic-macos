"""Keeping the caption windows above a game that is itself always on top
(platform.windows.on_top): what counts as such a
game, putting windows at the top of Windows' always-on-top band in order,
and the foreground watch. No window is activated, and none is shown on the
user's screen: the ordering test shows its windows on a desktop of its own,
which Windows never displays."""

import ctypes
import sys
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from unittest.mock import patch

import pytest

if sys.platform != "win32":
    pytest.skip("Windows only", allow_module_level=True)

from polyglotic_desktop.platform.windows import on_top as native
from polyglotic_desktop.platform.windows.on_top import (
    ForegroundWatch,
    WindowsOnTop,
    is_game,
)

MONITOR = (0, 0, 2560, 1440)
ROOT = r"C:\Windows"
GAME = r"D:\Games\Some Game\game.exe"


def test_a_game_is_always_on_top_and_covers_its_monitor() -> None:
    assert is_game(True, MONITOR, MONITOR, GAME, ROOT)
    assert is_game(True, (-8, -8, 2568, 1448), MONITOR, GAME, ROOT)  # past the edges
    assert not is_game(False, MONITOR, MONITOR, GAME, ROOT)  # an ordinary window
    assert not is_game(True, (0, 0, 2560, 1392), MONITOR, GAME, ROOT)  # the work area
    assert not is_game(True, (200, 200, 900, 700), MONITOR, GAME, ROOT)  # a small one
    assert not is_game(True, MONITOR, MONITOR, None, ROOT)  # Windows won't say whose


def test_the_shell_is_never_a_game() -> None:
    """The Start menu, search, Task View and Alt+Tab stay above the captions."""
    for shell in (
        r"C:\Windows\explorer.exe",
        r"c:\windows\SystemApps\StartMenuExperienceHost\StartMenuExperienceHost.exe",
        r"C:\Windows\SystemApps\MicrosoftWindows.Client.CBS_cw5n1h2txyewy\SearchHost.exe",
    ):
        assert not is_game(True, MONITOR, MONITOR, shell, ROOT), shell
    assert is_game(True, MONITOR, MONITOR, r"C:\Windows\SystemAppsMore\x.exe", ROOT)


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPVOID,
]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.DestroyWindow.argtypes = [wintypes.HWND]
_user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetWindow.restype = wintypes.HWND
_user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongW.restype = ctypes.c_long
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.GetActiveWindow.restype = wintypes.HWND
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.CreateDesktopW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
]
_user32.CreateDesktopW.restype = wintypes.HANDLE
_user32.SetThreadDesktop.argtypes = [wintypes.HANDLE]
_user32.CloseDesktop.argtypes = [wintypes.HANDLE]
WS_POPUP, GW_HWNDNEXT, GWL_EXSTYLE, WS_EX_TOPMOST = 0x80000000, 2, -20, 0x8
GWL_STYLE, WS_VISIBLE, WS_CHILD = -16, 0x10000000, 0x40000000
SW_SHOWNOACTIVATE, GENERIC_ALL = 4, 0x10000000


def _hidden_window() -> int:
    """A top-level window, not shown."""
    hwnd = _user32.CreateWindowExW(
        0, "STATIC", "146 test", WS_POPUP, 40, 30, 10, 10, None, None, None, None
    )
    assert hwnd
    return int(hwnd)


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    assert _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right, rect.bottom


def _on_a_desktop_of_its_own(work: Callable[[], None]) -> None:
    """Check whether a window stays on top under different Windows launch conditions."""
    name = f"polyglotic-test-{uuid.uuid4().hex}"
    desktop = _user32.CreateDesktopW(name, None, None, 0, GENERIC_ALL, None)
    if not desktop:
        pytest.skip(
            f"Windows wouldn't make a desktop for the test "
            f"(error {ctypes.get_last_error()})"
        )

    def run() -> None:
        if not _user32.SetThreadDesktop(desktop):
            raise ctypes.WinError(ctypes.get_last_error())
        work()

    try:  # a thread of its own: one that owns windows can't change desktop
        with ThreadPoolExecutor(1, thread_name_prefix="test desktop") as pool:
            pool.submit(run).result(timeout=30)
    finally:
        _user32.CloseDesktop(desktop)


def _below(upper: int, lower: int) -> bool:
    """Whether `lower` comes after `upper` in Windows' z-order."""
    hwnd = _user32.GetWindow(upper, GW_HWNDNEXT)
    while hwnd:
        if int(hwnd) == lower:
            return True
        hwnd = _user32.GetWindow(hwnd, GW_HWNDNEXT)
    return False


def test_windows_go_on_top_in_order_without_being_activated_or_moved() -> None:
    foreground = _user32.GetForegroundWindow()

    def work() -> None:
        first, second = _hidden_window(), _hidden_window()
        try:
            for hwnd in (first, second):
                _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                assert _user32.GetWindowLongW(hwnd, GWL_STYLE) & WS_VISIBLE
            active, rects = _user32.GetActiveWindow(), [_rect(first), _rect(second)]
            on_top = WindowsOnTop()
            on_top.put_on_top([first, second])  # bottom first
            for hwnd in (first, second):
                assert _user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST
            assert _below(second, first)
            on_top.put_on_top([second, first])
            assert _below(first, second)
            assert _user32.GetActiveWindow() == active
            assert [_rect(first), _rect(second)] == rects
        finally:
            _user32.DestroyWindow(first)
            _user32.DestroyWindow(second)

    _on_a_desktop_of_its_own(work)
    assert _user32.GetForegroundWindow() == foreground


def test_a_hidden_window_put_on_top_stays_hidden() -> None:
    hwnd = _hidden_window()
    try:
        with patch.object(
            native._user32, "SetWindowPos", wraps=native._user32.SetWindowPos
        ) as position:
            WindowsOnTop().put_on_top([hwnd])
            position.assert_not_called()
        assert not _user32.IsWindowVisible(hwnd)
        assert not _user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST
    finally:
        _user32.DestroyWindow(hwnd)


def test_a_visible_child_is_never_raised() -> None:
    def work() -> None:
        parent = _hidden_window()
        try:
            _user32.ShowWindow(parent, SW_SHOWNOACTIVATE)
            child = _user32.CreateWindowExW(
                0,
                "STATIC",
                "",
                WS_CHILD | WS_VISIBLE,
                0,
                0,
                1,
                1,
                parent,
                None,
                None,
                None,
            )
            assert child
            assert _user32.GetWindowLongW(child, GWL_STYLE) & WS_VISIBLE
            with patch.object(native._user32, "SetWindowPos") as position:
                WindowsOnTop().put_on_top([], [child])
                position.assert_not_called()
        finally:
            _user32.DestroyWindow(parent)

    _on_a_desktop_of_its_own(work)


def test_the_window_in_front_is_read_without_failing() -> None:
    assert isinstance(WindowsOnTop().game_in_front(), bool)


def test_the_foreground_watch_starts_calls_and_stops() -> None:
    called = threading.Event()
    watch = ForegroundWatch(called.set)
    assert watch.start()
    try:
        with pytest.raises(RuntimeError):
            watch.start()
        watch._event(0, 3, 0, 0, 0, 0, 0)  # as Windows calls it
        assert called.is_set()
    finally:
        watch.stop()
    watch.stop()  # twice: nothing more


def test_a_failing_call_doesnt_end_the_watch() -> None:
    def fails() -> None:
        raise RuntimeError("boom")

    watch = ForegroundWatch(fails)
    watch._event(0, 3, 0, 0, 0, 0, 0)  # logged, not raised


def test_set_normal_level_drops_topmost_only_for_visible_top_level_windows() -> None:
    def work() -> None:
        hwnd = _hidden_window()
        hidden = _hidden_window()
        try:
            _user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
            child = _user32.CreateWindowExW(
                0,
                "STATIC",
                "",
                WS_CHILD | WS_VISIBLE,
                0,
                0,
                1,
                1,
                hwnd,
                None,
                None,
                None,
            )
            assert child
            on_top = WindowsOnTop()
            on_top.put_on_top([hwnd])
            assert _user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST
            active, rect = _user32.GetActiveWindow(), _rect(hwnd)
            with patch.object(
                native._user32, "SetWindowPos", wraps=native._user32.SetWindowPos
            ) as position:
                on_top.set_normal_level([hwnd, hidden, child])
                assert position.call_count == 1
                assert position.call_args.args[0] == hwnd
                assert position.call_args.args[1].value == native.HWND_NOTOPMOST.value
            assert not (_user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOPMOST)
            assert _user32.GetActiveWindow() == active
            assert _rect(hwnd) == rect
        finally:
            _user32.DestroyWindow(hwnd)
            _user32.DestroyWindow(hidden)

    _on_a_desktop_of_its_own(work)
