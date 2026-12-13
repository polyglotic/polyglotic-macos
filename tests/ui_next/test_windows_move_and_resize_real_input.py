"""Real OS input (SendInput) regression tests for moving and resizing windows
on Windows (polyglotic-hq 2863).

Synthetic Qt mouse events bypass Windows' modal `startSystemMove()` / `WM_MOVING`
loop and OS hit-testing, which let the 1382 preset-snap trap ship unnoticed.
This test launches the real app with `QT_QPA_PLATFORM=windows`, drives real
Win32 `SendInput` mouse drags on the interactive desktop for both a normal
start and an auto-reopen start (settings that had a caption window open at
quit), and verifies that:
- dragging the caption window by its bar moves it on drag #1 (escaping its
  starting preset) and on drag #2;
- dragging each of the caption window's four edges and four corners resizes it;
- dragging the main window by its title bar moves it and dragging its right and
  bottom edges resizes it.

Guarded by `@pytest.mark.windows_real_input`: skipped everywhere unless
`POLYGLOTIC_WINDOWS_REAL_INPUT=1` is set on an interactive Windows desktop.
"""

from __future__ import annotations

import argparse
import ctypes
import dataclasses
import json
import os
import subprocess
import sys
import time
import uuid
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Any, ClassVar

import pytest

if sys.platform != "win32":
    pytest.skip(
        "Windows only: real OS input uses Win32 SendInput", allow_module_level=True
    )

ROOT = Path(__file__).resolve().parents[2]

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

WM_NCHITTEST = 0x0084
HTLEFT = 10
HTRIGHT = 11
HTBOTTOM = 15
SW_RESTORE = 9

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _anonymous_ = ("_u",)
    _fields_ = [("type", wintypes.DWORD), ("_u", _INPUT_UNION)]


_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
_user32.SendInput.restype = wintypes.UINT
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.GetWindowRect.restype = wintypes.BOOL
_user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_user32.ClientToScreen.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.ShowWindow.restype = wintypes.BOOL
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.SendMessageW.argtypes = [
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
_user32.SendMessageW.restype = ctypes.c_ssize_t
_user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
_user32.GetCursorPos.restype = wintypes.BOOL
_user32.SetProcessDpiAwarenessContext.argtypes = [wintypes.HANDLE]
_user32.SetProcessDpiAwarenessContext.restype = wintypes.HANDLE


def _norm(x: int, y: int) -> tuple[int, int]:
    vx = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    vh = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return (
        round((x - vx) * 65535 / max(1, vw - 1)),
        round((y - vy) * 65535 / max(1, vh - 1)),
    )


def _send_mouse(x: int, y: int, flags: int) -> None:
    nx, ny = _norm(x, y)
    event = _INPUT(
        type=INPUT_MOUSE,
        mi=_MOUSEINPUT(
            dx=nx,
            dy=ny,
            mouseData=0,
            dwFlags=(
                flags
                | MOUSEEVENTF_MOVE
                | MOUSEEVENTF_ABSOLUTE
                | MOUSEEVENTF_VIRTUALDESK
            ),
            time=0,
            dwExtraInfo=0,
        ),
    )
    if _user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_INPUT)) != 1:
        raise ctypes.WinError(ctypes.get_last_error())


def _move_to(x: int, y: int) -> None:
    _send_mouse(x, y, 0)
    time.sleep(0.03)


def _drag(x1: int, y1: int, x2: int, y2: int, steps: int = 12) -> None:
    _move_to(x1, y1)
    time.sleep(0.06)
    _send_mouse(x1, y1, MOUSEEVENTF_LEFTDOWN)
    time.sleep(0.06)
    for step in range(1, steps + 1):
        ix = round(x1 + (x2 - x1) * step / steps)
        iy = round(y1 + (y2 - y1) * step / steps)
        _send_mouse(ix, iy, 0)
        time.sleep(0.018)
    time.sleep(0.06)
    _send_mouse(x2, y2, MOUSEEVENTF_LEFTUP)
    time.sleep(0.18)


def _rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))


def _delta(
    before: tuple[int, int, int, int], after: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    return (
        after[0] - before[0],
        after[1] - before[1],
        (after[2] - after[0]) - (before[2] - before[0]),
        (after[3] - after[1]) - (before[3] - before[1]),
    )


def _nchittest(hwnd: int, x: int, y: int) -> int:
    lparam = ((y & 0xFFFF) << 16) | (x & 0xFFFF)
    return int(_user32.SendMessageW(hwnd, WM_NCHITTEST, 0, lparam))


def _wait_json(path: Path, timeout: float, log_path: Path) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            tail = (
                log_path.read_text(encoding="utf-8", errors="replace")[-2500:]
                if log_path.exists()
                else "(no log)"
            )
            raise AssertionError(f"Timed out waiting for {path.name}:\n{tail}")
        time.sleep(0.1)
    result: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return result


def _request(out: Path, name: str, log_path: Path) -> dict[str, Any]:
    reply = out / f"{name}.json"
    if reply.exists():
        reply.unlink()
    (out / f"{name}.req").touch()
    return _wait_json(reply, 20.0, log_path)


def _find_edge_point(hwnd: int, want_ht: int) -> tuple[int, int]:
    left, top, right, bottom = _rect(hwnd)
    if want_ht == HTRIGHT:
        y = (top + bottom) // 2
        for x in range(right - 12, right + 4):
            if _nchittest(hwnd, x, y) == HTRIGHT:
                return x, y
        return right - 4, y
    if want_ht == HTLEFT:
        y = (top + bottom) // 2
        for x in range(left - 4, left + 12):
            if _nchittest(hwnd, x, y) == HTLEFT:
                return x, y
        return left + 4, y
    if want_ht == HTBOTTOM:
        x = (left + right) // 2
        for y in range(bottom - 12, bottom + 4):
            if _nchittest(hwnd, x, y) == HTBOTTOM:
                return x, y
        return x, bottom - 4
    raise ValueError(f"Unsupported hit-test target: {want_ht}")


def _run_child(out_dir: str, start_mode: str, main_args: list[str]) -> None:
    """Launch the real app in a child process with OS-only adapters swapped."""
    from PySide6.QtWidgets import QApplication, QDialog

    from polyglotic_desktop import main as app
    from polyglotic_desktop.core.listening.captions import (
        CaptionKind,
        CaptionUpdate,
        Clause,
        Language,
    )
    from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
    from polyglotic_desktop.core.listening.timing import CaptionId
    from polyglotic_desktop.ports.capture import PlayingApp
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.main_window import MainWindow

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    class _NoHotkeys:
        def __init__(self, keys: object) -> None:
            self.keys = keys

        def start(self) -> list[str]:
            return []

        def stop(self) -> None:
            pass

    class _UnavailableHoldKey:
        def start(self) -> bool:
            return False

        def stop(self) -> None:
            pass

    class _NoApps:
        def playing_apps(self) -> list[PlayingApp]:
            return []

    class _Recorded(DesktopApp):
        made: ClassVar[list[DesktopApp]] = []

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            _Recorded.made.append(self)

    def write(name: str, payload: object) -> None:
        tmp = out / f"{name}.part"
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(out / name)

    class _Driver(QApplication):
        def __init__(self, argv: list[str]) -> None:
            super().__init__(argv)
            self.began = time.monotonic()
            self.quiet_since: float | None = None
            self.ready = False
            self.opened_normal = False
            self.quitting = False
            self.startTimer(100)

        def _main(self) -> MainWindow | None:
            for widget in self.topLevelWidgets():
                if isinstance(widget, MainWindow) and widget.isVisible():
                    return widget
            return None

        def _captions(self) -> CaptionWindows | None:
            if not _Recorded.made:
                return None
            return _Recorded.made[0].findChild(CaptionWindows)

        def _state(self) -> dict[str, Any]:
            main = self._main()
            cw = self._captions()
            caps = (
                [
                    {
                        "key": key,
                        "hwnd": int(w.winId()),
                        "geom": [w.x(), w.y(), w.width(), w.height()],
                    }
                    for key, w in cw.windows.items()
                    if w.isVisible()
                ]
                if cw is not None
                else []
            )
            return {
                "main": int(main.winId()) if main is not None else 0,
                "captions": caps,
            }

        def timerEvent(self, _: object) -> None:
            modal = self.activeModalWidget()
            if isinstance(modal, QDialog):
                self.quiet_since = None
                name = type(modal).__name__
                if name == "ConsentDialog":
                    agree = getattr(modal, "agree", None)
                    if agree is not None:
                        agree.setChecked(True)
                if name in ("LanguagePicker", "LevelPicker", "ConsentDialog"):
                    modal.accept()
                else:
                    modal.reject()
                return

            if (out / "quit").exists() or time.monotonic() - self.began > 120.0:
                if not self.quitting and _Recorded.made:
                    self.quitting = True
                    _Recorded.made[0].quit.trigger()
                return

            if (out / "hide_captions.req").exists():
                (out / "hide_captions.req").unlink()
                _Recorded.made[0].hide_windows.setChecked(True)
                write("hide_captions.json", self._state())
                return

            main = self._main()
            cw = self._captions()
            if main is None or cw is None or self.ready:
                return
            now = time.monotonic()
            self.quiet_since = self.quiet_since or now
            if now - self.quiet_since < 1.5:
                return

            if start_mode == "normal" and not self.opened_normal:
                self.opened_normal = True
                desktop = _Recorded.made[0]
                desktop.settings.update(tray_note_shown=True)
                cw.set_connection(None, None)
                desktop.settings.update(source_chosen=True, whole_system=True)
                return

            if start_mode == "auto_reopen":
                cw.set_connection(None, None)

            visible = [w for w in cw.windows.values() if w.isVisible()]
            if visible:
                for window in visible:
                    if window.set_up is not None:
                        window.finish_set_up()
                cw.apply(
                    CaptionUpdate(
                        caption_id=CaptionId("1"),
                        source_id=WHOLE_SYSTEM,
                        kind=CaptionKind.FINISHED,
                        clauses=(Clause(original="Real OS input check"),),
                        language=Language("en"),
                    )
                )
                self.ready = True
                write("ready.json", self._state())

    real_adapters = app.os_adapters

    def patched_adapters(system: str = sys.platform) -> app.OsAdapters:
        real = real_adapters(system)
        return dataclasses.replace(
            real,
            hotkeys=_NoHotkeys,
            hold_key=lambda *_: _UnavailableHoldKey(),
            app_list=_NoApps,
        )

    app.os_adapters = patched_adapters
    vars(app)["QApplication"] = _Driver
    app.DesktopApp = _Recorded  # type: ignore[misc]
    app.main(main_args)


@pytest.mark.windows_real_input
@pytest.mark.parametrize("start_mode", ["normal", "auto_reopen"])
def test_caption_and_main_windows_move_and_resize_with_real_os_input(
    tmp_path: Path, start_mode: str
) -> None:
    """Real Win32 SendInput moves and resizes both the caption window (bar drag
    off preset, second drag, all 4 edges and 4 corners) and the main window
    (title bar drag, right and bottom edge resize) across normal and
    post-update auto-reopen starts (polyglotic-hq 2863)."""
    from tests.ui.test_check_install import sample_dictionaries

    _user32.SetProcessDpiAwarenessContext(wintypes.HANDLE(-4))
    saved_cursor = wintypes.POINT()
    had_cursor = bool(_user32.GetCursorPos(ctypes.byref(saved_cursor)))

    out = tmp_path / "out"
    data = tmp_path / "data"
    updates = tmp_path / "updates"
    for folder in (out, data, updates):
        folder.mkdir()

    if start_mode == "auto_reopen":
        (data / "settings.json").write_text(
            json.dumps(
                {
                    "settings_version": 1,
                    "first_run_step": "done",
                    "consent_given": True,
                    "tray_note_shown": True,
                    "whats_new_seen": "0.2.0-preview.17",
                    "source_chosen": True,
                    "whole_system": True,
                    "locked": False,
                }
            ),
            encoding="utf-8",
        )

    dicts = sample_dictionaries(tmp_path / "dictionaries")
    log_path = tmp_path / "app.log"
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--child",
        str(out),
        "--mode",
        start_mode,
        "--",
        "--data",
        str(data),
        "--server",
        "http://127.0.0.1:9",
        "--dictionaries",
        str(dicts),
        "--updates",
        str(updates),
        "--credentials",
        f"Polyglotic-test-2863-{uuid.uuid4().hex}",
    ]
    env = dict(os.environ, QT_QPA_PLATFORM="windows")
    with log_path.open("wb") as log_file:
        proc = subprocess.Popen(
            command, cwd=str(ROOT), env=env, stdout=log_file, stderr=log_file
        )
    try:
        ready = _wait_json(out / "ready.json", 60.0, log_path)
        time.sleep(0.25)
        cap_hwnd = int(ready["captions"][0]["hwnd"])
        main_hwnd = int(ready["main"])

        # Reveal the caption window's hover bar.
        left, top, right, _bottom = _rect(cap_hwnd)
        _move_to((left + right) // 2, top + 18)
        time.sleep(0.25)

        # 1) Caption window: first bar drag off starting preset (fails on 1382 bug).
        before = _rect(cap_hwnd)
        mid_x, bar_y = (before[0] + before[2]) // 2, before[1] + 18
        _drag(mid_x, bar_y, mid_x + 80, bar_y - 60)
        dx, dy, dw, dh = _delta(before, _rect(cap_hwnd))
        assert dx >= 40 and dy <= -30 and dw == 0 and dh == 0, (
            f"{start_mode}: first caption bar drag failed to move: {(dx, dy, dw, dh)}"
        )

        # 2) Caption window: second bar drag (verifies native move state resets).
        before = _rect(cap_hwnd)
        mid_x, bar_y = (before[0] + before[2]) // 2, before[1] + 18
        _drag(mid_x, bar_y, mid_x - 80, bar_y - 60)
        dx, dy, dw, dh = _delta(before, _rect(cap_hwnd))
        assert dx <= -40 and dy <= -30 and dw == 0 and dh == 0, (
            f"{start_mode}: second caption bar drag failed: {(dx, dy, dw, dh)}"
        )

        # 3) Caption window: resize by all 4 edges and all 4 corners.
        edge_cases: list[
            tuple[
                str,
                Callable[[int, int, int, int], tuple[int, int, int, int]],
                Callable[[tuple[int, int, int, int]], bool],
            ]
        ] = [
            (
                "LEFT",
                lambda l, t, r, b: (l + 3, (t + b) // 2, l - 50, (t + b) // 2),
                lambda d: d[0] < -20 and d[2] > 20,
            ),
            (
                "RIGHT",
                lambda l, t, r, b: (r - 3, (t + b) // 2, r + 50, (t + b) // 2),
                lambda d: d[2] > 20,
            ),
            (
                "TOP",
                lambda l, t, r, b: ((l + r) // 2, t + 3, (l + r) // 2, t - 40),
                lambda d: d[1] < -15 and d[3] > 15,
            ),
            (
                "BOTTOM",
                lambda l, t, r, b: ((l + r) // 2, b - 3, (l + r) // 2, b + 40),
                lambda d: d[3] > 15,
            ),
            (
                "TOP-LEFT",
                lambda l, t, r, b: (l + 4, t + 4, l - 40, t - 30),
                lambda d: d[0] < -15 and d[1] < -10 and d[2] > 15 and d[3] > 10,
            ),
            (
                "TOP-RIGHT",
                lambda l, t, r, b: (r - 4, t + 4, r + 40, t - 30),
                lambda d: d[1] < -10 and d[2] > 15 and d[3] > 10,
            ),
            (
                "BOTTOM-LEFT",
                lambda l, t, r, b: (l + 4, b - 4, l - 40, b + 30),
                lambda d: d[0] < -15 and d[2] > 15 and d[3] > 10,
            ),
            (
                "BOTTOM-RIGHT",
                lambda l, t, r, b: (r - 4, b - 4, r + 40, b + 30),
                lambda d: d[2] > 15 and d[3] > 10,
            ),
        ]
        for edge_name, coords, check in edge_cases:
            before = _rect(cap_hwnd)
            x1, y1, x2, y2 = coords(*before)
            _drag(x1, y1, x2, y2)
            delta = _delta(before, _rect(cap_hwnd))
            assert check(delta), f"{start_mode}: caption resize {edge_name}: {delta}"

        # 4) Main window: hide topmost caption window, then drag title bar and
        #    resize by right and bottom edges.
        _request(out, "hide_captions", log_path)
        time.sleep(0.2)
        _user32.ShowWindow(main_hwnd, SW_RESTORE)
        _user32.SetForegroundWindow(main_hwnd)
        time.sleep(0.25)

        before = _rect(main_hwnd)
        origin = wintypes.POINT(0, 0)
        _user32.ClientToScreen(main_hwnd, ctypes.byref(origin))
        title_x = (before[0] + before[2]) // 2
        title_y = before[1] + max(16, origin.y - before[1]) // 2
        _drag(title_x, title_y, title_x + 60, title_y + 40)
        dx, dy, dw, dh = _delta(before, _rect(main_hwnd))
        assert dx >= 30 and dy >= 20 and dw == 0 and dh == 0, (
            f"{start_mode}: main title bar drag failed: {(dx, dy, dw, dh)}"
        )

        before = _rect(main_hwnd)
        ex, ey = _find_edge_point(main_hwnd, HTRIGHT)
        _drag(ex, ey, ex - 80, ey)
        delta = _delta(before, _rect(main_hwnd))
        assert delta[2] <= -40, f"{start_mode}: main right resize failed: {delta}"

        before = _rect(main_hwnd)
        ex, ey = _find_edge_point(main_hwnd, HTBOTTOM)
        _drag(ex, ey, ex, ey - 60)
        delta = _delta(before, _rect(main_hwnd))
        assert delta[3] <= -30, f"{start_mode}: main bottom resize failed: {delta}"
    finally:
        (out / "quit").touch()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        if had_cursor:
            _move_to(saved_cursor.x, saved_cursor.y)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", required=True)
    parser.add_argument("--mode", choices=("normal", "auto_reopen"), required=True)
    parser.add_argument("rest", nargs=argparse.REMAINDER)
    parsed = parser.parse_args()
    rest = parsed.rest[1:] if parsed.rest[:1] == ["--"] else parsed.rest
    _run_child(parsed.child, parsed.mode, rest)
