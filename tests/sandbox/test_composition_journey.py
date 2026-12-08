"""The caption composer after 0.2.0 cut the Caption Lab (2405, 1663's U3).

The app as `main` builds and wires it, offscreen, starts from an old
settings file that still carries every Lab value: gaps between captions
and lines, a poured fill, run-on, lined-up parts, nearest placing. A burst
of Latin, CJK and right-to-left captions arrives at once. They show
stacked, oldest first, in that one pass of the event loop: no gap is held
between captions or lines (the Lab's Pacing and Reveal went). No Lab
control is left in the caption window or in Settings. A save keeps the
Lab's keys on disk as they were (1663 section 1: no key is ever deleted).
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from importlib.util import find_spec
from itertools import pairwise
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QObject
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList

from polyglotic_desktop import main
from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.recorded_captions import APP, clause, finished
from polyglotic_desktop.ui_next import languages
from polyglotic_desktop.ui_next.caption_window import CaptionWindow

APP_NAME = "Web Browser"

OLD_LAB = {
    "new_for": 6.0,
    "new_fade": "instant",
    "older": 0.5,
    "older_steps": 1,
    "unfinished": "colour",
    "link_px": 5.0,
    "row_gap": 9.0,
    "caption_gap": 30.0,
    "arrival_gap": 1.0,
    "line_gap": 0.4,
    "fill": "paired",
    "join": "space",
    "load": True,
    "load_colours": "orange_blue",
    "flow": True,
    "run_on": True,
    "aligned": True,
    "placing": "nearest",
}
"""An old file's Lab: every retired key at a value other than its default.
With 0.1's Lab, `arrival_gap` alone held each new caption back a second."""

OLD_FILE = {
    "apps": [APP_NAME],
    "whole_system": False,
    "learning": "zh",
    "caption_lab": OLD_LAB,
    "caption_lab_version": 2,
}


@dataclass(frozen=True)
class Said:
    caption_id: str
    language: str
    original: str
    translation: str


BURST = (
    Said("latin-1", "es", "¿Dónde está la estación?", "Where is the station?"),
    Said("cjk-1", "zh", "我们明天去北京。", "We are going to Beijing tomorrow."),
    Said("rtl-1", "ar", "أين محطة القطار؟", "Where is the train station?"),
    Said("latin-2", "fr", "Il fait beau aujourd'hui.", "It is nice today."),
    Said("cjk-2", "ja", "今日は雨が降っています。", "It is raining today."),
    Said("rtl-2", "ar", "شكرا جزيلا لك.", "Thank you very much."),
)
"""Made-up captions, two of each script, oldest first."""

GONE_MODULES = (
    "polyglotic_desktop.ui_next.lab_panel",
    "polyglotic_desktop.ui_next.views.pour",
    "polyglotic_desktop.ui_next.views.pacing",
    "polyglotic_desktop.ui_next.views.reveal",
    "polyglotic_desktop.ui_next.views.placing",
)

GONE_NAMES = (
    "lab.",  # the Lab panel's own controls
    "settings.lab",  # its Settings section
    "settings.former.lab",  # and its button in the section list
    "caption_window.fill",  # the window's Fill the width
    "caption_window.aligned",  # and Line parts up
)


@dataclass
class Running:
    store: JsonSettingsStore
    path: Path
    desktop: DesktopApp
    interface: main.Interface


@pytest.fixture
def running(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Running]:
    monkeypatch.setattr(languages, "own_languages", lambda: ["en"])
    before = set(qapp.topLevelWidgets())
    path = tmp_path / "settings.json"
    path.write_text(json.dumps(OLD_FILE), encoding="utf-8")
    store = JsonSettingsStore(path)
    desktop = DesktopApp(store, None, FakeAppList())
    interface = main.new_interface(desktop, store, None, per_app=True)
    main.wire_caption_windows(interface.windows, desktop, lambda: None)
    interface.windows.set_captioned([(APP_NAME, APP)])
    qapp.processEvents()
    try:
        yield Running(store, path, desktop, interface)
    finally:
        interface.close()
        desktop.close()
        if shiboken6.isValid(interface.hub.window):
            shiboken6.delete(interface.hub.window)
        store.close()
        for left in qapp.topLevelWidgets():  # its menus and popups too
            if shiboken6.isValid(left) and left not in before:
                left.close()
                left.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _window(running: Running) -> CaptionWindow:
    window = running.interface.windows.windows[APP_NAME]
    window.resize(900, 1200)  # room for the whole burst
    return window


def _burst(qapp: QApplication, running: Running) -> None:
    """Every caption received before the app gets one pass of its loop."""
    for said in BURST:
        running.desktop.feed.worker_ingress(
            finished(
                said.caption_id,
                clause(said.original, said.translation),
                language=Language(said.language),
            )
        )
    qapp.processEvents()


def _held(window: CaptionWindow) -> str:
    """The originals in the window's lines, oldest first."""
    return "\n".join(
        row.text
        for line in window.view.lines
        for row in line.rows
        if row.kind is RowKind.ORIGINAL
    )


def _in_order(text: str, said: Sequence[Said]) -> bool:
    at = -1
    for each in said:
        found = text.find(each.original, at + 1)
        if found <= at:
            return False
        at = found
    return True


def test_a_burst_shows_stacked_in_order_at_once(
    qapp: QApplication, running: Running, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = _window(running)
    failed: list[Exception] = []  # the canvas logs a paint's error, not raises it
    monkeypatch.setattr(window.canvas, "_log_paint_failure", failed.append)
    window.show()
    _burst(qapp, running)
    window.grab()  # the app's own picture of it, offscreen
    window.canvas.repaint()  # and its paint, now
    qapp.processEvents()
    assert not failed, failed

    held = _held(window)
    placed, measured = window.canvas._measure_positions()  # as the paint lays it
    drawn = "\n".join(
        laid_row.row.text
        for item in placed
        for laid_row in measured[item.line.key].rows
        if laid_row.row.kind is RowKind.ORIGINAL
    )
    seen = (
        f"window {window.size().toTuple()}; lines {held!r}; laid out {drawn!r};"
        f" painted {len(window.canvas.placed)}"
    )
    # every caption is in at once, oldest first: nothing held back
    assert _in_order(held, BURST), seen
    # shown: the newest, none skipped, in order (older ones may scroll away)
    shown = [said for said in BURST if said.original in drawn]
    assert shown and shown == list(BURST[len(BURST) - len(shown) :]), seen
    assert _in_order(drawn, shown), seen

    # and painted, once any card's fade-in is over: those are motion, not
    # a wait for text (the window's own clock, 10 s on)
    later = window.clock() + 10.0
    window.clock = lambda: later
    window.canvas.repaint()
    assert not failed, failed
    painted = [line.key for line, _, _ in window.canvas.placed]
    assert painted == [item.line.key for item in placed], (
        f"{seen}; painted keys {painted!r}; laid-out keys "
        f"{[item.line.key for item in placed]!r}"
    )

    for above, below in pairwise(placed):  # one under another
        tall = measured[above.line.key].height
        assert below.top >= above.top + tall - 1.0, seen
    for item in placed:  # and in each, its rows one under another
        tops = [laid_row.top for laid_row in measured[item.line.key].rows]
        assert tops == sorted(tops), seen


def test_no_lab_control_is_left(qapp: QApplication, running: Running) -> None:
    window = _window(running)
    _burst(qapp, running)
    hub = running.interface.hub
    hub.window.go_to("settings")
    qapp.processEvents()

    assert all(find_spec(name) is None for name in GONE_MODULES)
    assert "lab" not in hub.settings.rows  # Settings' rows (2406) have none
    hub.settings.show_section("lab")  # an old way in lands on the rows
    qapp.processEvents()
    named = [
        found.objectName()
        for root in (window, hub.window)
        for found in root.findChildren(QObject)
    ]
    left = [name for name in named if name.startswith(GONE_NAMES)]
    assert not left, left


def test_the_old_files_lab_keys_stay_through_a_save(
    qapp: QApplication, running: Running
) -> None:
    _burst(qapp, running)
    running.desktop.settings.update(whole_system=True)  # a change to save
    running.store.flush()

    saved = json.loads(running.path.read_text(encoding="utf-8"))
    assert saved["whole_system"] is True  # it was saved
    assert saved["caption_lab"] == OLD_LAB
    assert saved["caption_lab_version"] == 2
