"""Regression tests for CaptionWindow Light/Dark switching, live OS theme sync,
and theme-matched popup menus."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QMenu
from tests.ui.fakes import MemorySettingsStore, make_app
from tests.ui_next.test_caption_window import APP, MIC, window_of

from polyglotic_desktop.main import Panels
from polyglotic_desktop.ui import theme
from polyglotic_desktop.ui_next.caption import mark_menu
from polyglotic_desktop.ui_next.caption.view_menu import (
    ViewingModePopover,
    menu_style,
    popover_style,
)
from polyglotic_desktop.ui_next.caption_window import band_style
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_TEXT,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplayMode


def _open_and_close_view_menu(window: object) -> ViewingModePopover:
    local_view = window.local_view  # type: ignore[attr-defined]
    local_view._open()
    menu = local_view._menu
    assert isinstance(menu, ViewingModePopover)
    local_view.dismiss()
    return menu


def test_caption_window_dark_light_round_trip_with_and_without_local_override(
    qapp: QApplication,
) -> None:
    dark = CaptionLook().with_panel("dark", True)
    light = CaptionLook().with_panel("light", False)
    window = window_of(qapp, captions=2, look=dark)
    try:
        for mode in (None, SurfaceDisplayMode.UNKNOWN_WORDS):
            display = window.local_view._display.choose(mode)
            window.local_view._install(display)
            window._apply_view(window.local_view.look)
            window.show_band(True)
            qapp.processEvents()

            # Start dark: panel, ink, band, and LocalView menu are all dark.
            window.set_look(dark)
            qapp.processEvents()
            menu = _open_and_close_view_menu(window)
            assert window.look.background == dark.background
            assert window.bar.light is False
            assert window.canvas.ink.original == QColor(dark.original)
            assert menu.styleSheet() == popover_style(dark.background)
            assert "background: #ffffff" not in menu.styleSheet()

            # Switch to light: panel, ink, band, and LocalView menu all flip light.
            window.set_look(light)
            qapp.processEvents()
            menu = _open_and_close_view_menu(window)
            assert window.look.background == LIGHT_PANEL
            assert window.bar.light is True
            assert window.canvas.ink.original == QColor(LIGHT_TEXT)
            assert menu.styleSheet() == popover_style(LIGHT_PANEL)
            assert "background: #ffffff" in menu.styleSheet()

            # Switch back to dark: nothing stays stuck light.
            window.set_look(dark)
            qapp.processEvents()
            menu = _open_and_close_view_menu(window)
            assert window.look.background == dark.background
            assert window.bar.light is False
            assert window.canvas.ink.original == QColor(dark.original)
            assert menu.styleSheet() == popover_style(dark.background)
            assert "background: #ffffff" not in menu.styleSheet()
    finally:
        window.close()


def test_mark_menu_popup_matches_caption_panel_theme(qapp: QApplication) -> None:
    dark = CaptionLook().with_panel("dark", True)
    light = CaptionLook().with_panel("light", False)
    window = window_of(qapp, captions=1, look=dark)
    try:
        target = SimpleNamespace(
            actions=SimpleNamespace(learner=None),
            count=1,
            mark=lambda _v, _s, _st: True,
        )
        for look in (dark, light, dark):
            window.set_look(look)
            menu = QMenu(window)
            mark_menu._popup(window, target, menu, window.rect().center())  # type: ignore[arg-type]
            assert menu.styleSheet() == menu_style(look.background)
            if look.background == LIGHT_PANEL:
                assert "background: #ffffff" in menu.styleSheet()
            else:
                assert "background: #ffffff" not in menu.styleSheet()
            menu.close()
    finally:
        window.close()


def test_panels_follow_theme_updates_style_before_restyling_windows(
    qapp: QApplication, monkeypatch: object
) -> None:
    os_choice = "dark"
    previous_os_mode = theme.os_mode
    theme.os_mode = lambda: os_choice
    store = MemorySettingsStore()
    desktop = make_app(store, tools=False)
    desktop.settings.update(window_theme="system", caption_panel="app")
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    panels = Panels(desktop.settings, windows)
    desktop.themed.connect(panels.follow_theme)
    seen_style_dark: list[bool] = []
    try:
        windows.set_captioned([("Browser", APP)])
        window = windows.windows["Browser"]
        real_restyle = window.restyle

        def record_restyle() -> None:
            seen_style_dark.append(style.current().dark)
            real_restyle()

        monkeypatch.setattr(window, "restyle", record_restyle)  # type: ignore[attr-defined]

        # Flip OS theme to light while app is in "system" ("Like this PC") mode.
        os_choice = "light"
        desktop._system_theme()
        qapp.processEvents()
        assert theme.current == "light"
        assert style.current().dark is False
        assert panels.look.app_dark is False
        assert window.look.background == LIGHT_PANEL
        assert seen_style_dark == [False]
        menu = _open_and_close_view_menu(window)
        assert menu.styleSheet() == popover_style(LIGHT_PANEL)

        # Flip OS theme back to dark: style.current() must already be dark on restyle.
        os_choice = "dark"
        desktop._system_theme()
        qapp.processEvents()
        assert theme.current == "dark"
        assert style.current().dark is True
        assert panels.look.app_dark is True
        assert window.look.background == CaptionLook().background
        assert seen_style_dark == [False, True]
        menu = _open_and_close_view_menu(window)
        assert menu.styleSheet() == popover_style(CaptionLook().background)

        # Qt's colorSchemeChanged signal drives _system_theme live too.
        os_choice = "light"
        QApplication.styleHints().colorSchemeChanged.emit(Qt.ColorScheme.Light)
        qapp.processEvents()
        assert window.look.background == LIGHT_PANEL
        assert seen_style_dark == [False, True, False]
    finally:
        theme.os_mode = previous_os_mode
        windows.close()
        desktop.close()


def test_dark_light_flip_restyles_once_and_keeps_polarity_in_sync(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dark <-> Light flips run restyle() and _place_overlays() once atomically
    and keep band + canvas polarity synchronized."""
    dark = CaptionLook().with_panel("dark", True)
    light = CaptionLook().with_panel("light", False)
    window = window_of(qapp, captions=2, look=dark)
    try:
        window.show()
        window.show_band(True)
        qapp.processEvents()

        restyles: list[bool] = []
        placements: list[bool] = []
        orig_restyle = window.restyle
        orig_place = window._layout.place_overlays

        def count_restyle() -> None:
            restyles.append(window.updatesEnabled())
            orig_restyle()

        def count_place() -> None:
            placements.append(window.updatesEnabled())
            orig_place()

        monkeypatch.setattr(window, "restyle", count_restyle)
        monkeypatch.setattr(window._layout, "place_overlays", count_place)

        window.set_look(light)
        assert restyles == [False]
        assert placements and all(not enabled for enabled in placements)
        qapp.processEvents()
        assert window.updatesEnabled()
        assert window.bar.light is True
        assert window.canvas.ink.panel == LIGHT_PANEL
        assert window.band.styleSheet() == band_style(window.bar)
        assert window.bar.danger in window.band.styleSheet().lower()

        restyles.clear()
        placements.clear()
        window.set_look(dark)
        assert restyles == [False]
        assert placements and all(not enabled for enabled in placements)
        qapp.processEvents()
        assert window.updatesEnabled()
        assert window.bar.light is False
        assert window.canvas.ink.panel == dark.background
    finally:
        window.close()
        window.deleteLater()
