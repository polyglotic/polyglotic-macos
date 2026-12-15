"""Settings in the main window with a Languages destination for search results."""

from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget
from tests.window_sweep import kept_widgets

from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage


def show_settings(qapp: QApplication, page: SettingsPage, home: QWidget) -> MainWindow:
    window = MainWindow(QAction("Quit"))
    kept_widgets.append(window)
    window.add_page("home", "Home", home)
    window.add_page("learning", "Languages", QWidget())
    window.add_page("settings", "Settings", page, "foot")
    window.resize(1100, 740)
    window.show()
    window.go_to("settings")
    qapp.processEvents()
    return window


def search(page: SettingsPage, text: str) -> QLineEdit:
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    field.setFocus()
    field.clear()
    QTest.keyClicks(field, text)
    return field
