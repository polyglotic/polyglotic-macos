"""The Linux desktop shortcut command reaches Hotkey settings after Help retires it."""

import sys

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.main import shortcut_command
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView


def test_on_linux_set_up_has_the_desktop_s_own_shortcuts(qapp: QApplication) -> None:
    page = SettingsPage(look=LookView(CaptionLook()))
    command = "/home/me/Polyglotic.AppImage"
    page.show_command(command)
    page.show_hotkeys({}, (), unavailable=True)
    assert page.hotkeys_card.subtitle is not None
    assert command in page.hotkeys_card.subtitle.text()
    assert "--lock" in page.hotkeys_card.subtitle.text()


def test_the_command_is_the_appimage_s_own_path() -> None:
    assert shortcut_command({"APPIMAGE": "/home/me/Polyglotic.AppImage"}) == (
        "/home/me/Polyglotic.AppImage"
    )
    spaced = shortcut_command({"APPIMAGE": "/home/me/My Apps/Polyglotic.AppImage"})
    assert spaced == '"/home/me/My Apps/Polyglotic.AppImage"'
    assert shortcut_command({}) == f"{sys.executable} -m polyglotic_desktop.main"
