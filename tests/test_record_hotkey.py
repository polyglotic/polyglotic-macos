"""Unit tests for SessionRecordingCoordinator.toggle_record_hotkey()."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
from polyglotic_desktop.ports.clips import ClipMode


@dataclass
class _FakeRecordButton:
    mode: str | None = None

    def show_mode(self, mode: str | None) -> None:
        self.mode = mode


@dataclass
class _FakeLabel:
    name: str


@dataclass
class _FakeWindow:
    source: str
    visible: bool = True
    hovered: bool = False
    active: bool = False
    record_button: _FakeRecordButton = field(default_factory=_FakeRecordButton)
    updates: int = 0
    notices: list[str] = field(default_factory=list)

    @property
    def label(self) -> _FakeLabel:
        return _FakeLabel(self.source)

    def isVisible(self) -> bool:
        return self.visible

    def isActiveWindow(self) -> bool:
        return self.active

    def update(self) -> None:
        self.updates += 1

    def show_notice_in_window(self, text: str, _seconds: float) -> bool:
        self.notices.append(text)
        return True


class _FakeWindows:
    def __init__(
        self, windows: dict[str, _FakeWindow], *, recording_available: bool = True
    ) -> None:
        self.windows = windows
        self.recording_available = recording_available


class _FakeClips:
    def __init__(self) -> None:
        self.modes: dict[str, ClipMode] = {}
        self.stopped: list[str] = []

    def mode(self, source: str) -> ClipMode | None:
        return self.modes.get(source)

    def stop(self, source: str) -> None:
        self.stopped.append(source)
        self.modes.pop(source, None)


def _coordinator(
    windows: dict[str, _FakeWindow],
    *,
    recording_available: bool = True,
) -> tuple[SessionRecordingCoordinator, _FakeClips, list[str]]:
    clips = _FakeClips()
    started: list[str] = []
    coord = SessionRecordingCoordinator(
        windows=_FakeWindows(windows, recording_available=recording_available),  # type: ignore[arg-type]
        transcripts=object(),  # type: ignore[arg-type]
        clips=clips,  # type: ignore[arg-type]
        history=None,
        session_audio=None,
        sync_mic=lambda: None,
        is_capturing=lambda _source: True,
    )

    def fake_start(window: Any, *, automatic: bool) -> None:
        assert not automatic
        started.append(window.source)
        clips.modes[window.source] = ClipMode.SESSION

    coord.start_session_recording = fake_start  # type: ignore[method-assign]
    return coord, clips, started


def test_toggle_record_hotkey_noop_when_unavailable_or_hidden() -> None:
    w1 = _FakeWindow("browser", visible=True)
    coord, clips, started = _coordinator({"a": w1}, recording_available=False)
    coord.toggle_record_hotkey()
    assert started == [] and clips.stopped == []

    w2 = _FakeWindow("browser", visible=False)
    coord2, clips2, started2 = _coordinator({"a": w2}, recording_available=True)
    coord2.toggle_record_hotkey()
    assert started2 == [] and clips2.stopped == []


def test_toggle_record_hotkey_starts_hovered_or_active_else_all_visible() -> None:
    hovered = _FakeWindow("browser", hovered=True)
    other = _FakeWindow("video", active=True)
    hidden = _FakeWindow("music", visible=False)
    coord, _clips, started = _coordinator({"a": hovered, "b": other, "c": hidden})
    coord.toggle_record_hotkey()
    assert started == ["browser"]

    # When none is hovered, target the active visible window.
    hovered.hovered = False
    coord2, _clips2, started2 = _coordinator({"a": hovered, "b": other, "c": hidden})
    coord2.toggle_record_hotkey()
    assert started2 == ["video"]

    # When none is hovered or active, start every visible window.
    other.active = False
    coord3, _clips3, started3 = _coordinator({"a": hovered, "b": other, "c": hidden})
    coord3.toggle_record_hotkey()
    assert started3 == ["browser", "video"]


def test_toggle_record_hotkey_stops_all_visible_recording_windows() -> None:
    rec1 = _FakeWindow("browser")
    rec2 = _FakeWindow("video")
    idle_hovered = _FakeWindow("call", hovered=True)
    hidden_rec = _FakeWindow("music", visible=False)
    coord, clips, started = _coordinator(
        {"a": rec1, "b": rec2, "c": idle_hovered, "d": hidden_rec}
    )
    clips.modes = {
        "browser": ClipMode.SESSION,
        "video": ClipMode.SESSION,
        "music": ClipMode.SESSION,
    }
    coord.toggle_record_hotkey()
    assert started == []
    assert sorted(clips.stopped) == ["browser", "video"]
    assert clips.mode("music") is ClipMode.SESSION
