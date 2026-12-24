"""Regression test for Home retention chip population when CaptionWindows opens."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QToolButton
from tests.ui.fakes import MemorySettingsStore
from tests.ui_next.test_home import Commands

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.main.session_retention import wire_session_retention
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.views.home import AppRow, AppStatus, Picker, PickerView
from polyglotic_desktop.ui_next.views.placement import Rect


def test_retention_chip_updates_when_caption_windows_open_after_wiring(
    qapp: QApplication,
) -> None:
    app_key = "player.exe"
    source_id = SourceId("app-1")
    settings = Settings(MemorySettingsStore({"history_never_keep_from": [app_key]}))
    windows = CaptionWindows(None, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    picker = PickerView(
        Picker(captioned=(AppRow(app_key, "Player", "#669ce0", AppStatus.PLAYING),)),
        Commands(),  # type: ignore[arg-type]
    )
    home = HomePage(
        picker,
        QAction("Pause"),
        QAction("Lock"),
        QAction("Hide"),
        ["#669ce0"],
    )
    settings_page: Any = SimpleNamespace(use_never_keep_editor=lambda _factory: None)
    archive: Any = SimpleNamespace(
        live_keep_choice=lambda source: (
            KeepFor.NEVER if source == source_id else KeepFor.FOREVER
        ),
        live_is_excluded=lambda source: source == source_id,
        describe=lambda _source: SimpleNamespace(app=SimpleNamespace(names=(app_key,))),
    )

    try:
        # Match startup order: Home already has the row while CaptionWindows is empty.
        assert app_key in home.picker_card.rows
        assert not windows.windows

        wire_session_retention(
            home,
            settings_page,
            settings,
            picker,
            windows,
            archive,
        )
        row = home.picker_card.rows[app_key]
        pill = row.findChild(QToolButton, "picker.keep_session")
        assert pill is not None
        assert pill.text() == ""

        # Opening the caption window emits languages_changed without waiting for apps.look().
        windows.set_captioned([(app_key, source_id)])
        assert pill.text() == "Not kept"
        assert not pill.isHidden()
    finally:
        home.close()
        windows.close()
