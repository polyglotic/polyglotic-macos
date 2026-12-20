"""Focused regressions for the packed tour's native save-dialog route."""

import ctypes
import json
import os
import subprocess
import sys
import time
from argparse import Namespace
from dataclasses import dataclass
from itertools import count
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

import pytest

from tools import linux_packed_tour as tour

LIBRARY = {"pressed": "Library", "on_screen": True}
EXPORT = {"pressed": "Export to Anki…", "on_screen": True, "rect": [100, 50, 81, 33]}
DECK = {"pressed": "Anki deck (.apkg)", "on_screen": True}
MISS = {"pressed": None, "optional": True}
HOME = {"id": "0x12", "shown": True, "name": "Polyglotic", "width": 900}
MENU = {
    "id": "0x20",
    "shown": True,
    "name": "",
    "override_redirect": True,
    "width": 80,
    "height": 40,
}


@dataclass
class _Run:
    commands: list[list[str]]
    checks: list[bool]
    facts: dict[str, Any]
    targets: list[int]


def _dialogs(
    tmp_path: Path,
    stdout: str,
    *,
    portal_after: int | None = None,
    owner: str = "xdg-desktop-portal-gtk",
    status: int = 0,
    display: bool = True,
    home: bool = True,
    popup: bool = True,
    tray: bool = False,
) -> _Run:
    # The tour exchanges files with dbus-monitor and records the driver's output.
    args = Namespace(out=tmp_path, tray="yes" if tray else "no")
    bus = Mock()
    commands: list[list[str]] = []
    targets: list[int] = []
    stale = {**MENU, "id": "0x19"}
    hidden = {**MENU, "shown": False}
    windows = [stale, hidden]
    if home:
        windows.append(HOME)
    if tray:
        windows.append({**HOME, "id": "0x11", "name": "Transcript"})

    def save(title: str) -> None:
        monitor = bus.Popen.call_args.kwargs["stdout"]
        monitor.write(f'member=SaveFile\nstring "{title}"\n'.encode())
        monitor.flush()
        windows.append({"id": "0x13", "shown": True, "name": title})

    def run(command: list[str], *, timeout: int, **kwargs: object) -> Mock:
        commands.append(command)
        assert timeout > 0
        if command[0] == "xdotool":
            raise FileNotFoundError("xdotool")
        assert Path(command[1]).name == "linux_atspi_press.py"
        if "visible:Export to Anki…" not in command:
            save("Save transcript")
            return Mock(stdout=_output({"pressed": "Save transcript as…"}), stderr="")
        if popup:
            windows[windows.index(hidden)] = MENU
        windows.remove(stale)
        # More recent windows, none of them the menu.
        windows.extend(
            [
                {**MENU, "id": "0x21", "width": 79},
                {**MENU, "id": "0x22", "height": 39},
                {**MENU, "id": "0x23", "shown": False},
                {**MENU, "id": "0x24", "override_redirect": False},
                stale,
            ]
        )
        if portal_after == 0:
            save("Export an Anki deck")
        return Mock(stdout=stdout, stderr="", returncode=status)

    x11 = Mock()
    x11.XOpenDisplay.return_value = 7 if display else None
    x11.XDefaultRootWindow.return_value = 1
    x11.XInternAtom.return_value = 42
    x11.XKeysymToKeycode.side_effect = lambda dpy, sym: {0xFF54: 116, 0xFF0D: 36}[sym]
    keys: list[tuple[int, int, int, int]] = []

    def send(dpy: int, target: int, propagate: bool, mask: int, pointer: Any) -> int:
        assert dpy == 7 and not propagate
        event = pointer._obj
        if target == 1:
            x11.XInternAtom.assert_called_once_with(7, b"_NET_ACTIVE_WINDOW", False)
            client = event.xclient
            assert (client.type, client.window, client.message_type, client.format) == (
                33,
                0x12,
                42,
                32,
            )
            assert mask == (1 << 19) | (1 << 20)
            assert not commands or tray
            return 1
        key = event.xkey
        assert key.window == target and key.root == 1 and key.same_screen
        keys.append((target, key.type, mask, key.keycode))
        if len(keys) == 4:
            assert keys == [
                (target, 2, 1, 116),
                (target, 3, 2, 116),
                (target, 2, 1, 36),
                (target, 3, 2, 36),
            ]
            keys.clear()
            targets.append(target)
            if len(targets) == portal_after:
                save("Export an Anki deck")
        return 1

    x11.XSendEvent.side_effect = send
    bus.run.side_effect = run
    with (
        patch.object(tour, "subprocess", bus),
        patch.object(tour, "Packed"),
        patch.object(tour, "returning_learner"),
        patch.object(tour, "tray_menu"),
        patch.object(tour, "x_windows", side_effect=windows.copy),
        patch.object(tour, "window_class", return_value=owner),
        patch.object(tour, "time", monotonic=count(step=31).__next__),
        patch.object(tour, "RESULTS", {"checks": [], "facts": {}}),
        patch.object(ctypes, "CDLL", return_value=x11) as load,
    ):
        try:
            tour.the_dialogs(args, Path("Polyglotic"), Mock(), Mock())
        finally:
            bus.Popen.call_args.kwargs["stdout"].close()
        load.assert_called_with("libX11.so.6")
        assert not keys
        opened = int(home) + len(targets) if display else 0
        assert x11.XCloseDisplay.call_count == opened
        assert x11.XFlush.call_count == opened + len(targets)
        if display and home:
            x11.XInternAtom.assert_called_once()
        return _Run(
            commands,
            [check["ok"] for check in tour.RESULTS["checks"]],
            tour.RESULTS["facts"],
            targets,
        )


def _output(*rows: object) -> str:
    return "".join(json.dumps(row) + "\n" for row in rows)


def test_anki_export_route_opens_the_counted_saved_words_tab(tmp_path: Path) -> None:
    stdout = _output(LIBRARY, EXPORT, DECK)
    result = _dialogs(tmp_path, stdout)
    # A successful driver alone cannot stand in for the portal call.
    assert result.checks[0] is False

    command = result.commands[-1]
    assert Path(command[1]).name == "linux_atspi_press.py"
    assert command[2:] == [
        "visible:Library",
        "visible:Export to Anki…",
        "?visible:menu:Anki deck (.apkg)",
    ]
    assert (tmp_path / "dialogs/anki-export-press.txt").read_text() == stdout


@pytest.mark.parametrize(
    ("portal_after", "owner", "checks"),
    [
        (1, "xdg-desktop-portal-gtk", [True, True]),
        (2, "xdg-desktop-portal-kde", [True, True]),
        (None, "", [False, True]),
        (1, "Polyglotic", [True, False]),
    ],
)
def test_anki_export_falls_back_to_keyboard_when_qmenu_hidden_from_atspi(
    tmp_path: Path, portal_after: int | None, owner: str, checks: list[bool]
) -> None:
    result = _dialogs(
        tmp_path, _output(LIBRARY, EXPORT, MISS), portal_after=portal_after, owner=owner
    )
    assert len(result.commands) == 1
    assert Path(result.commands[0][1]).name == "linux_atspi_press.py"
    assert result.targets == ([0x20] if portal_after == 1 else [0x20, 0x12])
    assert [
        int(a["target"], 16) for a in result.facts["anki_export_x11"]
    ] == result.targets
    assert result.checks == checks


@pytest.mark.parametrize("rect", [None, [100, 50, 0, 33]])
def test_anki_export_does_not_retry_without_button_area(
    tmp_path: Path, rect: object
) -> None:
    result = _dialogs(tmp_path, _output(LIBRARY, {**EXPORT, "rect": rect}), popup=False)
    assert result.targets == [0x12]
    assert result.checks[0] is False


@pytest.mark.parametrize(
    ("stdout", "status"),
    [
        (_output({"pressed": None}), 1),
        (_output(LIBRARY, {"pressed": None}), 1),
        (_output(EXPORT, MISS), 0),
        (_output(LIBRARY, MISS), 0),
        (_output(LIBRARY, {**EXPORT, "on_screen": False}, MISS), 0),
    ],
)
def test_anki_export_fails_when_library_or_export_button_not_pressed(
    tmp_path: Path, stdout: str, status: int
) -> None:
    result = _dialogs(tmp_path, stdout, status=status, portal_after=0)
    assert result.checks[0] is False
    assert not result.targets
    assert all(cmd[0] != "xdotool" for cmd in result.commands)


def test_anki_export_needs_no_keys_when_menu_item_pressed(tmp_path: Path) -> None:
    result = _dialogs(tmp_path, _output(LIBRARY, EXPORT, DECK), portal_after=0)
    assert result.checks == [True, True]
    assert not result.targets
    assert all(cmd[0] != "xdotool" for cmd in result.commands)


def test_anki_export_does_not_send_keys_after_focus_timeout(tmp_path: Path) -> None:
    result = _dialogs(tmp_path, _output(LIBRARY, EXPORT, MISS), display=False)
    assert not result.targets
    assert all(cmd[0] != "xdotool" for cmd in result.commands)
    assert result.checks[0] is False
    assert result.facts["anki_export_home_activated"] is False
    attempts = result.facts["anki_export_x11"]
    assert [a["target"] for a in attempts] == ["0x20", "0x12"]
    assert all(not a["sent"] and a["error"] for a in attempts)


def test_popup_works_without_a_home_window(tmp_path: Path) -> None:
    result = _dialogs(
        tmp_path, _output(LIBRARY, EXPORT, MISS), home=False, portal_after=1
    )
    assert result.targets == [0x20]
    assert result.checks == [True, True]


def test_portal_check_fails_without_the_expected_save_file_call() -> None:
    title = "Export an Anki deck"

    assert not tour.portal_save_file_called(f'string "{title}"', title)
    assert not tour.portal_save_file_called("member=SaveFile", title)
    assert tour.portal_save_file_called(f'member=SaveFile\nstring "{title}"', title)


def test_x11_mock_targets_only_newly_shown_menu(tmp_path: Path) -> None:
    with patch.object(tour, "_send_x11_keys", wraps=tour._send_x11_keys) as send:
        result = _dialogs(tmp_path, _output(LIBRARY, EXPORT, MISS), portal_after=1)
    send.assert_called_once_with("0x20", (0xFF54, 0xFF0D))
    assert result.facts["anki_export_menu_window"] == MENU
    assert result.facts["anki_export_x11"] == [
        {"target": "0x20", "keycodes": [116, 36], "sent": True}
    ]
    assert result.checks == [True, True]


def test_missing_xdotool_only_affects_transcript_resize(tmp_path: Path) -> None:
    result = _dialogs(
        tmp_path, _output(LIBRARY, EXPORT, MISS), tray=True, popup=False, portal_after=1
    )
    assert [cmd for cmd in result.commands if cmd[0] == "xdotool"] == [
        ["xdotool", "windowsize", "17", "1200", "800"]
    ]
    assert result.facts["anki_export_menu_window"] is None
    assert result.targets == [0x12]
    assert result.checks == [True, True, True, True]


@pytest.mark.skipif(
    sys.platform != "linux" or not os.getenv("DISPLAY"), reason="needs an X display"
)
def test_linux_xcb_selects_first_enabled_qmenu_action() -> None:
    try:
        ctypes.CDLL("libX11.so.6")
    except OSError:
        pytest.skip("libX11 unavailable")
    # The suite may already have an offscreen QApplication. Start a fresh XCB client.
    subprocess.run(
        [sys.executable, "-m", "tests.tools.test_linux_packed_tour_dialogs"],
        env={**os.environ, "QT_QPA_PLATFORM": "xcb"},
        timeout=5,
        check=True,
    )


if __name__ == "__main__":
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QMenu, QWidget

    app = QApplication([])
    assert app.platformName() == "xcb"
    parent = QWidget()
    parent.show()
    app.sync()
    menu = QMenu(parent)
    menu.addAction("Scope").setEnabled(False)
    menu.addSeparator()
    menu.addAction("Anki deck (.apkg)")
    menu.addAction("CSV")
    triggered: list[str] = []
    menu.triggered.connect(lambda action: triggered.append(action.text()))
    try:
        menu.popup(parent.mapToGlobal(QPoint(10, 10)))
        app.sync()
        facts = tour._send_x11_keys(
            hex(int(menu.winId())), (tour.XK_Down, tour.XK_Return)
        )
        deadline = time.monotonic() + 2
        while not triggered and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        assert triggered == ["Anki deck (.apkg)"], (triggered, facts)
    finally:
        menu.close()
        parent.close()
