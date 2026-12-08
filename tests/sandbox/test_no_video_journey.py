"""A learner whose settings chose Video starts the app after Video was
retired (polyglotic-hq 2401, 0.2.0's A10): the real app, offscreen, starts
from a made-up 0.1.x-shaped settings file that names Video and its options,
a caption still shows in the caption window, and no Video entry point, menu
or drawer is left in the app's windows. Synthetic settings and captions only.
"""

from collections.abc import Iterator

import pytest
from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QWidget
from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main import (
    Interface,
    QtListener,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.recorded_captions import clause, finished
from polyglotic_desktop.ui.settings import EVERYDAY, RETIRED_VIDEO_KEYS

PLAYER = SourceId("made-up-player")
APP = "Media Player"

VIDEO_SETTINGS: dict[str, object] = {
    "apps": [APP],
    "targets": ["en"],
    "built_ins": 7,
    "preset": "video",
    "caption_mode_chosen": "scrolling",
    "changed": ["opacity", "word_links", "caption_edge"],
    "opacity": 0.0,
    "caption_edge": "outline",
    "word_links": "off",
    "subtitles": True,
    "subtitle_size": 0.06,
    "subtitle_width": 0.7,
    "video_lines_shown": 2,
    "video_layout": 2,
    "video_timing_explained": {"steady": "live"},
    "preset_values": {
        "video": {"caption_mode_chosen": "scrolling", "subtitles": True},
        "learning": {"opacity": 0.4},
        "everyday": {"opacity": 0.66},
    },
    "preset_names": {"video": "Films"},
}
"""A file as 0.1.x left it with Video, film & TV chosen: made up."""

NAMES = (".video", "video.", "_video", "scrolling", "timings.show.")
"""Object names Video's rows had: its preset, its timing, its sides."""
WORDS = (
    "video, film",
    "film & tv",
    "film && tv",
    "films",  # the made-up file's own name for Video
    "subtitles along",
    "subtitles:",
    "lines shown",
    "scrolling",
    "back where you put it",
)
"""What Video's chip, menus, notices and settings said."""


class _Apps:
    """One made-up app with sound, named for nothing Video ever said."""

    def playing_apps(self) -> list[PlayingApp]:
        return [PlayingApp(10, APP, True, SourceCategory.OTHER)]


@pytest.fixture
def started(
    qapp: QApplication,
) -> Iterator[tuple[MemorySettingsStore, DesktopApp, Interface, QtListener]]:
    store = MemorySettingsStore(VIDEO_SETTINGS)
    desktop = DesktopApp(store, None, _Apps())
    interface = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(interface.windows, desktop, lambda: None)
    wire_transcripts(interface.transcripts, desktop)
    listener = QtListener(desktop, None)
    desktop.show_window()
    interface.windows.set_captioned([(APP, PLAYER)])
    qapp.processEvents()
    try:
        yield store, desktop, interface, listener
    finally:
        interface.close()
        desktop.close()
        qapp.processEvents()


def _named(widget: QWidget) -> str:
    return widget.objectName().casefold()


def _said(widget: QWidget) -> str:
    text = widget.text() if isinstance(widget, QLabel | QAbstractButton) else ""
    return f"{text} {widget.toolTip()} {widget.accessibleName()}".casefold()


def test_the_app_starts_on_everyday_instant_and_a_caption_shows(
    qapp: QApplication,
    started: tuple[MemorySettingsStore, DesktopApp, Interface, QtListener],
) -> None:
    store, desktop, interface, listener = started
    value = desktop.settings.value
    assert not hasattr(value, "caption_mode")
    assert value.opacity == 0.66  # Everyday's as saved, not Video's no-box

    window = interface.windows.windows[APP]
    listener.caption_updated(
        finished("made-up-1", clause("我们走吧。", "Let's go."), source=PLAYER)
    )
    qapp.processEvents()
    window.grab()
    assert window.isVisible()
    assert [str(line.caption_id) for line in window.view.lines] == ["made-up-1"]
    painted = [str(line.caption_id) for line, _, _ in window.canvas.placed]
    assert painted == ["made-up-1"]

    desktop.settings.update(
        opacity=0.5
    )  # any save: Video's old keys stay on disk, unread
    kept = RETIRED_VIDEO_KEYS & set(VIDEO_SETTINGS)
    assert {k: store.values.get(k) for k in kept} == {
        k: VIDEO_SETTINGS[k] for k in kept
    }
    assert store.values.get("preset") == EVERYDAY
    assert store.values["preset_values"] == VIDEO_SETTINGS["preset_values"]


def test_no_video_entry_point_menu_or_drawer_is_left(
    qapp: QApplication,
    started: tuple[MemorySettingsStore, DesktopApp, Interface, QtListener],
) -> None:
    _store, _desktop, interface, _listener = started
    windows = interface.windows
    window = windows.windows[APP]
    assert not hasattr(window, "timing")
    for gone in ("set_video", "video_enabled", "video_lines_wanted"):
        assert not hasattr(window, gone), gone
    for gone in ("set_subtitles", "subtitles", "subtitles_changed"):
        assert not hasattr(windows, gone), gone
    assert not hasattr(interface.panels, "set_subtitles")

    roots: list[QWidget] = [interface.hub.window, *windows.windows.values()]
    window.toggle_settings()  # the gear's menu
    qapp.processEvents()
    assert window.popover is not None
    roots.append(window.popover)

    seen = {each for root in roots for each in (root, *root.findChildren(QWidget))}
    left = sorted(
        f"{type(widget).__name__} {widget.objectName()!r}: {_said(widget)[:80]}"
        for widget in seen
        if any(name in _named(widget) for name in NAMES)
        or any(word in _said(widget) for word in WORDS)
    )
    assert left == []
