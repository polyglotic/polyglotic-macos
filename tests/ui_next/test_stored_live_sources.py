"""Live source selection after reopening older settings (desktop #2123)."""

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore
from tests.ui.test_main_wiring import ChangingAppList, FakePipeline, sources_with

from polyglotic_desktop.main import (
    follow_settings,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.ports.capture import PlayingApp, SourceCategory
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.study_page import StudyPage


@pytest.mark.parametrize(
    ("apps", "expected"),
    [
        (["Demo", ""], ("Demo",)),
        (["Demo", "", "Player"], ("Demo", "Player")),
    ],
)
def test_each_stored_live_strip_opens_its_own_caption_window(
    qapp: QApplication, apps: list[str], expected: tuple[str, ...]
) -> None:
    store = MemorySettingsStore({"apps": apps, "source_names": {"": "source A"}})
    playing = ChangingAppList(
        *(
            PlayingApp(i, key, True, SourceCategory.VIDEO)
            for i, key in enumerate(apps, 1)
        )
    )
    desktop = DesktopApp(store, None, playing)
    built = new_interface(desktop, store, None, per_app=True)
    try:
        wire_caption_windows(built.windows, desktop, lambda: None)
        wire_transcripts(built.transcripts, desktop)
        sources = sources_with(FakePipeline(), playing)
        follow_settings(built.windows, desktop, sources)
        sources.follow(desktop.settings.value)
        built.windows.separate()
        desktop.set_connection(ConnectionState.LISTENING)
        window = built.hub.window
        window.show()
        qapp.processEvents()
        assert built.windows.joined_window is None
        strips = [strip for strip in window.live_strips if strip.isVisible()]
        for strip in strips:
            key = strip.source_key
            window.go_to("home")
            QTest.mouseClick(strip, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert window.current == "study"
            study = window.pages["study"]
            assert isinstance(study, StudyPage)
            assert study.host is built.windows.windows[key], strip.text()
            assert study.title_label.text() == key
            assert key in strip.accessibleName()

            window.go_to("home")
            button = built.hub.home.picker_card.rows[key].transcript
            assert button.isVisible()
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert window.current == "study"
            assert study.host is built.windows.windows[key]
        assert tuple(strip.source_key for strip in strips) == expected
        assert tuple(built.windows.windows) == expected
        assert tuple(built.hub.home.picker_card.rows) == expected
    finally:
        desktop.close()
        built.close()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_empty_app_keys_preserve_other_source_choices_on_reopen() -> None:
    names = {"": "source A", "Demo": "Films", "mic": "Me"}
    colors = {"": "#112233", "Demo": "#4dd0e1", "Player": "#ff6e9c"}
    settings = AppSettings.from_stored(
        {
            "apps": ["", "Demo", ""],
            "source_names": names.copy(),
            "source_colors": colors.copy(),
            "everything_else": True,
        }
    )
    for value in (settings, AppSettings.from_stored(settings.to_stored())):
        assert value.apps == ("Demo",)
        assert not value.whole_system and not value.captions_everything_else
        assert value.source_names == names
        assert value.source_colors == colors


@pytest.mark.parametrize("stored", [{"apps": [""]}, {"app_name": ""}])
def test_an_empty_app_alone_never_enables_system_audio(
    stored: dict[str, object],
) -> None:
    settings = AppSettings.from_stored(stored)
    assert not settings.source_chosen
    assert not AppSettings.from_stored(settings.to_stored()).source_chosen
