"""Regression test ensuring Settings 'Translation size' is actionable."""

from __future__ import annotations

from PySide6.QtWidgets import QApplication, QPushButton

from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView


def test_translation_size_search_result_and_button_emit_open_caption_settings(
    qapp: QApplication,
) -> None:
    page = SettingsPage(look=LookView(CaptionLook()))
    opened: list[bool] = []
    page.open_caption_settings_wanted.connect(lambda: opened.append(True))
    page.resize(900, 700)
    page.show()
    qapp.processEvents()
    try:
        # Direct button inside Appearance > App text size works.
        page.show_section("text_size")
        qapp.processEvents()
        assert page.open_caption_settings.isVisible()
        page.open_caption_settings.click()
        assert opened == [True]

        # Searching "translation" yields an actionable Translation size row.
        page._finder.build_index()
        page._finder.field.setText("translation")
        qapp.processEvents()
        result = page.findChild(QPushButton, "settings.result.translation_size")
        assert result is not None
        result.click()
        assert opened == [True, True]
    finally:
        page.close()
