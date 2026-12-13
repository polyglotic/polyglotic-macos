"""2472: an old pace preference cannot bring WPM back into wired windows."""

import re
from dataclasses import replace

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.made_up import finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.main import Interface, new_interface, wire_caption_windows
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.views.caption_window import STORED_KEY


def _open(store: MemorySettingsStore) -> tuple[DesktopApp, Interface]:
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    built.windows.set_captioned([("Synthetic browser", APP)])
    return desktop, built


def test_old_pace_enabled_settings_open_without_pace_in_the_wired_windows(
    qapp: QApplication,
) -> None:
    old_window = {
        "show_pace": True,
        "show_mic": True,
        "show_caption_info": True,
        "translate_into": "en",
    }
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "targets": ["en"],
            STORED_KEY: {
                "windows": {"Synthetic browser": old_window},
                "last": old_window,
            },
        }
    )
    desktop, built = _open(store)
    try:
        window = built.windows.windows["Synthetic browser"]
        built.hub.window.resize(960, 680)
        built.hub.window.show()
        window.resize(700, 260)
        window.show()

        app_updates = finished_updates(5, source=window.source)
        desktop.feed.apply(app_updates[0])
        desktop.feed.apply(replace(app_updates[1], source_id=MIC))
        for update in app_updates[2:]:
            desktop.feed.apply(update)
        qapp.processEvents()
        window.grab()

        assert not built.hub.window.grab().isNull()
        picture = window.grab()
        assert not picture.isNull() and picture.size() == window.size()
        assert not window.findChildren(QWidget, "caption_window.pace")
        assert window.canvas.clear_top < window.height()
        assert window.canvas.placed
        labels = [line.label for line in window.view.lines]
        assert all("wpm" not in label.lower() for label in labels)
        assert any("You" in label for label in labels)
        assert not any(re.search(r"\b\d{2}:\d{2}\b", label) for label in labels)
        assert any("Mandarin" in label for label in labels)

        window.toggle_settings()
        assert window.popover is not None
        assert "show_pace" not in window.popover.rows
        assert not hasattr(window.popover, "pace_switch")
        window.close_settings()

        window.canvas.scroll_by(300)
        window.grab()
        assert not window.view.scroll.following
        QTest.keyClick(window, Qt.Key.Key_End)
        window.grab()
        assert window.view.scroll.following

        built.windows.save_now()
        saved = store.values[STORED_KEY]
        assert isinstance(saved, dict)
        windows = saved["windows"]
        assert isinstance(windows, dict)
        assert windows["Synthetic browser"]["show_pace"] is True
    finally:
        built.close()
        desktop.close()

    reopened_desktop, reopened = _open(store)
    try:
        window = reopened.windows.windows["Synthetic browser"]
        assert not window.choices.show_pace
        assert not window.findChildren(QWidget, "caption_window.pace")
        reopened.windows.save_now()
        saved = store.values[STORED_KEY]
        assert isinstance(saved, dict)
        windows = saved["windows"]
        assert isinstance(windows, dict)
        assert windows["Synthetic browser"]["show_pace"] is True
    finally:
        reopened.close()
        reopened_desktop.close()
