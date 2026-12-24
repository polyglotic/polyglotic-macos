"""Tests for collapsible MainWindow sidebar and SessionPage header chrome."""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui.test_main_wiring import ChangingAppList
from tests.ui_next.history_seed import demo_line, demo_session, history_archive

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.main import new_interface
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui.theme import MARGIN, palette
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.main_window import (
    SIDEBAR,
    SIDEBAR_COLLAPSED,
    MainWindow,
)
from polyglotic_desktop.ui_next.session_page import SessionPage


def _make_window() -> MainWindow:
    quit_action = QAction("Quit")
    window = MainWindow(quit_action)
    window.add_page("home", "Home", QWidget())
    window.add_page("words", "Library", QWidget())
    window.add_page("settings", "Settings", QWidget(), place="foot")
    window.resize(1100, 720)
    window.show()
    QApplication.processEvents()
    return window


def test_collapsible_chrome_settings_defaults_roundtrip_and_validation() -> None:
    defaults = AppSettings()
    assert defaults.sidebar_collapsed is False
    assert defaults.session_header_collapsed is False

    stored = AppSettings(
        sidebar_collapsed=True,
        session_header_collapsed=True,
    ).to_stored()
    restored = AppSettings.from_stored(stored)
    assert restored.sidebar_collapsed is True
    assert restored.session_header_collapsed is True

    invalid = AppSettings.from_stored(
        {
            "sidebar_collapsed": "yes",
            "session_header_collapsed": 1,
        }
    )
    assert invalid.sidebar_collapsed is False
    assert invalid.session_header_collapsed is False


def test_main_window_sidebar_collapse_expand_and_live_strip(qapp: QApplication) -> None:
    window = _make_window()
    try:
        events: list[bool] = []
        window.sidebar_collapsed_changed.connect(events.append)

        assert window.sidebar_collapsed is False
        assert window.sidebar.width() == style.px(SIDEBAR)
        assert not window.brand_label.isHidden()
        assert not window.logo.isHidden()
        assert not window.machine_made_label.isHidden()
        assert window.sidebar_toggle.toolTip().startswith("Collapse sidebar")
        assert window.nav_buttons["home"].text() == "Home"

        # Collapse via toggle button.
        window.sidebar_toggle.click()
        QApplication.processEvents()

        assert window.sidebar_collapsed is True
        assert events == [True]
        assert window.sidebar.width() == style.px(SIDEBAR_COLLAPSED)
        assert window.brand_label.isHidden()
        assert window.logo.isHidden()
        assert window.machine_made_label.isHidden()
        assert window.sidebar_toggle.toolTip().startswith("Expand sidebar")
        assert window.sidebar_toggle.glyph is glyphs.Glyph.CHEVRON_RIGHT

        for key, title in (
            ("home", "Home"),
            ("words", "Library"),
            ("settings", "Settings"),
        ):
            btn = window.nav_buttons[key]
            assert btn.text() == ""
            assert btn.accessibleName() == title
            assert btn.toolTip() == title

        assert window.start_captions_button.text() == ""
        assert window.quit_button.accessibleName() == "Quit"
        assert window.quit_button.toolTip() == "Quit"
        assert window.quit_button.height() >= 24

        # Redundant call does not emit again.
        window.set_sidebar_collapsed(True)
        assert events == [True]

        # Live strip compacts cleanly while keeping tooltip and accessible name.
        window.set_live_sessions([("src:1", "YouTube", "Chrome")])
        QApplication.processEvents()
        strip = window.live_strips[0]
        assert not strip.isHidden()
        assert strip.text() == ""
        assert strip.stop_button.isHidden()
        assert "YouTube" in strip.accessibleName()
        assert "YouTube" in strip.toolTip()

        # Light <-> Dark theme switch while collapsed preserves state.
        dark = style.Theme(dict(style.MARGIN_DARK), MARGIN.heading_family, dark=True)
        light = style.Theme(asdict(palette("light")), MARGIN.heading_family, dark=False)
        window.set_theme(light)
        QApplication.processEvents()
        assert window.sidebar_collapsed is True
        assert window.sidebar.width() == style.px(SIDEBAR_COLLAPSED)
        window.set_theme(dark)
        QApplication.processEvents()
        assert window.sidebar_collapsed is True

        # Keyboard shortcut (Ctrl+B) toggles back to expanded.
        window._sidebar_shortcut.activated.emit()
        QApplication.processEvents()
        assert window.sidebar_collapsed is False
        assert events == [True, False]
        assert window.sidebar.width() == style.px(SIDEBAR)
        assert not window.brand_label.isHidden()
        assert not window.machine_made_label.isHidden()
        assert window.nav_buttons["home"].text() == "Home"
        assert window.nav_buttons["home"].toolTip() == ""
        assert window.start_captions_button.text() != ""
        assert window.quit_button.toolTip() == ""
        assert strip.text() != ""
        assert not strip.stop_button.isHidden()

        # Light <-> Dark theme switch while expanded preserves state.
        window.set_theme(light)
        QApplication.processEvents()
        assert window.sidebar_collapsed is False
        assert window.sidebar.width() == style.px(SIDEBAR)
        window.set_theme(dark)
        QApplication.processEvents()
    finally:
        window.keep_in_tray = False
        window.close()
        window.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_hub_persists_sidebar_collapsed_setting(qapp: QApplication) -> None:
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": False,
            "history_keep_for": KeepFor.FOREVER.value,
            "sidebar_collapsed": True,
        }
    )
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    desktop = DesktopApp(store, tools, ChangingAppList())
    built = new_interface(
        desktop,
        store,
        tools,
        per_app=True,
        archive_path=None,
        history_start=None,
    )
    try:
        window = built.hub.window
        assert window.sidebar_collapsed is True
        window.set_sidebar_collapsed(False)
        assert desktop.settings.value.sidebar_collapsed is False
        window.set_sidebar_collapsed(True)
        assert desktop.settings.value.sidebar_collapsed is True
    finally:
        built.hub.window.keep_in_tray = False
        built.close()
        desktop.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_session_page_header_collapse_embedded_and_popped_out(
    qapp: QApplication,
) -> None:
    header = demo_session("s1")
    with closing(history_archive()) as archive:
        archive.add_session(header)
        archive.add_lines(header, [demo_line(header, 1, "Hello world", 0, 1000)])
        host = QWidget()
        page = SessionPage(archive, header, as_window=False)
        events: list[bool] = []
        page.header_collapsed_changed.connect(events.append)
        page.setParent(host)
        host.resize(900, 600)
        page.resize(900, 600)
        host.show()
        page.show()
        QApplication.processEvents()

        try:
            details = page._header_bar.details_block
            assert page.header_collapsed is False
            assert not details.isHidden()
            assert page.collapse_header_button.toolTip() == "Collapse header"

            page.collapse_header_button.click()
            QApplication.processEvents()

            assert page.header_collapsed is True
            assert events == [True]
            assert details.isHidden()
            assert page.collapse_header_button.toolTip() == "Expand header"
            assert page.collapse_header_button.glyph is glyphs.Glyph.CHEVRON_DOWN
            assert not page.back.isHidden()
            assert not page.pop_out_button.isHidden()
            assert not page.save_button.isHidden()
            assert not page.more_button.isHidden()
            assert not page.find_box.isHidden()

            # Redundant set_header_collapsed does not re-emit.
            page.set_header_collapsed(True)
            assert events == [True]

            # Theme switch while collapsed preserves collapsed state.
            page._header_bar.refresh_theme()
            QApplication.processEvents()
            assert page.header_collapsed is True
            assert details.isHidden()

            # Pop out preserves collapsed state and still toggles cleanly.
            page.pop_out()
            QApplication.processEvents()
            assert page.header_collapsed is True
            assert details.isHidden()
            assert not page.back.isHidden()

            page.collapse_header_button.click()
            QApplication.processEvents()
            assert page.header_collapsed is False
            assert events == [True, False]
            assert not details.isHidden()
            assert page.collapse_header_button.toolTip() == "Collapse header"

            # Theme switch while expanded keeps details visible.
            page._header_bar.refresh_theme()
            QApplication.processEvents()
            assert page.header_collapsed is False
            assert not details.isHidden()
        finally:
            page.close()
            host.close()
            page.deleteLater()
            host.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_history_page_forwards_and_persists_session_header_collapsed(
    qapp: QApplication,
) -> None:
    header = demo_session("s1")
    with closing(history_archive()) as archive:
        archive.add_session(header)
        archive.add_lines(header, [demo_line(header, 1, "Hello world", 0, 1000)])
        history = HistoryPage(archive, session_header_collapsed=True)
        events: list[bool] = []
        history.session_header_collapsed_changed.connect(events.append)
        history.refresh()
        history.show()
        QApplication.processEvents()

        try:
            assert history.session_header_collapsed is True
            assert history.open_session("s1")
            QApplication.processEvents()
            assert history.session is not None
            assert history.session.header_collapsed is True
            assert history.session._header_bar.details_block.isHidden()

            # Toggle via button inside the opened SessionPage.
            history.session.collapse_header_button.click()
            QApplication.processEvents()
            assert history.session_header_collapsed is False
            assert events == [False]

            # Reopening a session honors the updated state.
            assert history.open_session("s1")
            QApplication.processEvents()
            assert history.session is not None
            assert history.session.header_collapsed is False
        finally:
            history._close_session()
            history.close()
            history.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_sidebar_toggle_is_capped_at_large_text_scale(qapp: QApplication) -> None:
    from PySide6.QtCore import QRect

    from polyglotic_desktop.ui_next.main_window import FLOOR, FRAME

    prev_scale = style.windows_text_scale()
    prev_app = next(
        k for k, v in style.APP_TEXT_SIZES.items() if v == style.app_text_size()
    )
    style.use_text_scale(2.0)
    style.use_app_text_size("normal")
    window = _make_window()
    try:
        window.fit_to(QRect(0, 0, FLOOR[0] + FRAME, FLOOR[1] + FRAME))
        window.show()
        window.restyle()
        QApplication.processEvents()
        assert window.sidebar_toggle.width() <= 36
        assert window.sidebar_toggle.height() <= 36
        assert window.stack.width() >= 420
    finally:
        window.close()
        window.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        style.use_text_scale(prev_scale)
        style.use_app_text_size(prev_app)


def test_session_theme_and_meta_chips_skip_redundant_rebuilds(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtWidgets import QFrame

    header = demo_session("s1")
    with closing(history_archive()) as archive:
        archive.add_session(header)
        archive.add_lines(header, [demo_line(header, 1, "Hello world", 0, 1000)])
        page = SessionPage(archive, header)
        try:
            sheet_calls: list[str] = []
            orig_sheet = page.setStyleSheet

            def _record_sheet(text: str) -> None:
                sheet_calls.append(text)
                orig_sheet(text)

            monkeypatch.setattr(page, "setStyleSheet", _record_sheet)
            page.set_theme(page.theme)
            assert sheet_calls == []

            chips_widget = page._header_bar.status
            before = [
                c
                for c in chips_widget.findChildren(QFrame)
                if c.property("metaChip") and not c.isHidden()
            ]
            QApplication.sendEvent(chips_widget, QEvent(QEvent.Type.StyleChange))
            after = [
                c
                for c in chips_widget.findChildren(QFrame)
                if c.property("metaChip") and not c.isHidden()
            ]
            assert before and after == before
        finally:
            page.close()
            page.deleteLater()
            QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
