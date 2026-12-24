"""Headless live transcript routing, tray menu, and line-retention tests."""

from collections.abc import Iterator

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import finished_updates

from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main import wire_caption_windows, wire_transcripts
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect

KEY = "video"
APP_1 = SourceId("app-1")
AREA = Rect(0, 0, 1920, 1040)


@pytest.fixture
def profile_store(request: pytest.FixtureRequest) -> MemorySettingsStore:
    extra = getattr(request, "param", None) or {}
    return MemorySettingsStore({"apps": [KEY], "targets": ["en"], **extra})


@pytest.fixture
def switched(
    qapp: QApplication, request: pytest.FixtureRequest
) -> Iterator[tuple[DesktopApp, Transcripts]]:
    extra = getattr(request, "param", None) or {}
    store = MemorySettingsStore({"apps": [KEY], "targets": ["en"], **extra})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, SourceId("mic"), lambda: [AREA])
    transcripts = Transcripts(windows, store, areas=lambda: [AREA])
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    desktop.set_app_sources({APP_1: (KEY, KEY)})
    qapp.processEvents()
    try:
        yield desktop, transcripts
    finally:
        transcripts.close()
        windows.close()
        desktop.close()


def test_the_tray_has_a_transcript_per_app_captioned(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    menu = desktop.tray_menu
    entries = [a.menu() for a in menu.actions() if a.menu() is not None]
    assert entries == [transcripts.menu]
    names = [a.text() for a in transcripts.menu.actions()]
    assert names == [KEY]
    transcripts.menu.actions()[0].trigger()
    assert transcripts.is_open(KEY)
    order = [a.text() for a in menu.actions()]
    assert order.index("Transcript") < order.index("Report a problem…")


def test_the_tray_and_transcript_take_the_apps_name_once_its_source_is_found(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    transcripts.show(KEY)
    desktop.set_app_sources({APP_1: (KEY, "Browser")})
    assert [a.text() for a in transcripts.menu.actions()] == ["Browser"]


def test_captions_reach_its_transcript_with_the_panel_closed(
    switched: tuple[DesktopApp, Transcripts],
) -> None:
    desktop, transcripts = switched
    for update in finished_updates(3, source=APP_1):
        desktop.feed.apply(update)
    assert len(transcripts.transcripts[KEY].lines) == 3


@pytest.mark.parametrize(
    "profile_store",
    [{"transcript_length": "session", "transcript_ask_at_quit": False}],
    indirect=True,
)
def test_a_transcripts_list_is_the_newest_1000_lines_whatever_the_file_says(
    qapp: QApplication,
    profile_store: MemorySettingsStore,
) -> None:
    store = profile_store
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, SourceId("mic"), lambda: [AREA])
    transcripts = Transcripts(windows, store, areas=lambda: [AREA])
    wire_caption_windows(windows, desktop, lambda: None)
    wire_transcripts(transcripts, desktop)
    windows.set_captioned([(KEY, APP_1)])
    desktop.set_app_sources({APP_1: (KEY, KEY)})
    try:
        desktop.settings.update(locked=True)
        for update in finished_updates(1_030, source=APP_1):
            desktop.feed.apply(update)
        found = transcripts.transcripts[KEY]
        assert len(found.lines) == 1_000
        assert store.values["transcript_length"] == "session"
        assert store.values["transcript_ask_at_quit"] is False
    finally:
        transcripts.close()
        windows.close()
        desktop.close()
