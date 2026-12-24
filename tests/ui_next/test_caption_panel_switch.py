"""Unit checks for Light <-> Dark caption panel switching."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore, make_app
from tests.ui_next.test_caption_window import APP, MIC, window_of
from tests.ui_next.test_joined_window import THREE, areas

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.main import Panels, caption_look
from polyglotic_desktop.main.settings_projection import SETTLE_MS
from polyglotic_desktop.ui_next.caption.panel_paint import LABEL_CONTRAST
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.contrast import contrast
from polyglotic_desktop.ui_next.views.placement import Rect


def test_panel_flip_defers_settings_save_until_settle(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore()
    desktop = make_app(store, tools=False)
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    panels = Panels(desktop.settings, windows)
    saves: list[str] = []
    desktop.settings.changed.connect(
        lambda: saves.append(desktop.settings.value.caption_panel)
    )
    try:
        assert desktop.settings.value.caption_panel == "dark"
        panels.look.set_panel("light")
        # Immediate preview applied without saving on the click tick.
        assert windows.look.panel == "light"
        assert panels.look_waiting is True
        assert desktop.settings.value.caption_panel == "dark"
        assert saves == []
        assert panels._look_settles.isActive()
        assert panels._look_settles.interval() == SETTLE_MS

        # Must not fire on a 0 ms event-loop tick ahead of paint on Windows.
        qapp.processEvents()
        assert panels.look_waiting is True
        assert saves == []

        panels._look_settles.timeout.emit()
        assert panels.look_waiting is False
        assert desktop.settings.value.caption_panel == "light"
        assert saves == ["light"]

        # Calling save_look() before settle flushes immediately and is idempotent.
        panels.look.set_panel("dark")
        assert panels.look_waiting is True
        assert desktop.settings.value.caption_panel == "light"
        panels.save_look()
        assert panels.look_waiting is False
        assert desktop.settings.value.caption_panel == "dark"
        assert saves == ["light", "dark"]
        qapp.processEvents()
        assert saves == ["light", "dark"]
    finally:
        panels.save_look()
        windows.close()
        desktop.close()


def test_side_panel_skips_redundant_follow_look_and_surface_work(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = MemorySettingsStore()
    desktop = make_app(store, tools=False)
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    transcripts = Transcripts(windows, store, parent=desktop)
    try:
        windows.set_captioned([("Browser", APP)])
        window = windows.windows["Browser"]
        assert transcripts.side_panels.attach(window)
        panel: SidePanel = transcripts.side_panels.shown[window]

        stylesheets: list[str] = []
        refreshes = 0
        glass_calls = 0
        saved_calls = 0
        word_calls = 0

        real_stylesheet = panel.setStyleSheet
        real_refresh = panel.refresh
        real_glass = panel.canvas.set_glass_surface
        real_saved = panel.saved_view.set_surface
        real_words = panel.words.set_surface

        def count_stylesheet(sheet: str) -> None:
            stylesheets.append(sheet)
            real_stylesheet(sheet)

        def count_refresh() -> None:
            nonlocal refreshes
            refreshes += 1
            real_refresh()

        def count_glass(*args: object, **kwargs: object) -> None:
            nonlocal glass_calls
            glass_calls += 1
            real_glass(*args, **kwargs)  # type: ignore[arg-type]

        def count_saved(*args: object, **kwargs: object) -> None:
            nonlocal saved_calls
            saved_calls += 1
            real_saved(*args, **kwargs)  # type: ignore[arg-type]

        def count_words(*args: object, **kwargs: object) -> None:
            nonlocal word_calls
            word_calls += 1
            real_words(*args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(panel, "setStyleSheet", count_stylesheet)
        monkeypatch.setattr(panel, "refresh", count_refresh)
        monkeypatch.setattr(panel.canvas, "set_glass_surface", count_glass)
        monkeypatch.setattr(panel.saved_view, "set_surface", count_saved)
        monkeypatch.setattr(panel.words, "set_surface", count_words)

        same = panel.lifecycle.look
        panel.follow_look(same)
        assert (len(stylesheets), refreshes, glass_calls, saved_calls, word_calls) == (
            0,
            0,
            0,
            0,
            0,
        )

        panel.lifecycle.apply_surface()
        assert (len(stylesheets), glass_calls, saved_calls, word_calls) == (0, 0, 0, 0)

        # Hidden panel defers both surface-only look and theme flips until shown.
        window.show()
        panel.hide()
        qapp.processEvents()
        light = same.with_panel("light", False)
        assert not panel.isVisible()
        panel.follow_look(light)
        panel.set_theme(style.Theme(tokens=dict(style.MARGIN_DARK), dark=True))
        assert (len(stylesheets), refreshes, glass_calls, saved_calls, word_calls) == (
            0,
            0,
            0,
            0,
            0,
        )

        # Showing flushes the deferred surface update once without a full refresh;
        # inactive words tab stays deferred until selected.
        panel.show()
        qapp.processEvents()
        assert (len(stylesheets), glass_calls, saved_calls, word_calls) == (1, 1, 1, 0)
        assert refreshes == 0

        # Repeating the same look or surface is a no-op.
        panel.follow_look(light)
        panel.lifecycle.apply_surface()
        assert (len(stylesheets), glass_calls, saved_calls, word_calls) == (1, 1, 1, 0)
        assert refreshes == 0

        # Visible surface-only polarity flip updates glass immediately, skips refresh.
        panel.follow_look(same)
        assert (len(stylesheets), glass_calls, saved_calls, word_calls) == (2, 2, 2, 0)
        assert refreshes == 0

        # Non-surface look changes still skip re-parsing the stylesheet.
        linked = replace(same, word_links=WordLinks.COLOURS)
        panel.follow_look(linked)
        assert len(stylesheets) == 2
        assert refreshes == 1

        # Switching to the words tab flushes its deferred surface update once.
        panel.select_tab("words")
        assert word_calls == 1
        panel.select_tab("saved")
        panel.select_tab("words")
        assert word_calls == 1
    finally:
        transcripts.close()
        windows.close()
        desktop.close()


def test_caption_windows_set_look_ignores_noop_repeats(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows = CaptionWindows(None, MIC, areas)
    try:
        windows.set_captioned(THREE[:2])
        windows.join()
        assert windows.joined_window is not None
        joined = windows.joined_window

        emitted = 0
        refreshes = 0
        restyles = 0

        def _inc() -> None:
            nonlocal emitted
            emitted += 1

        windows.look_changed.connect(_inc)

        real_refresh = joined.refresh_settings
        real_restyle = joined.restyle

        def count_refresh() -> None:
            nonlocal refreshes
            refreshes += 1
            real_refresh()

        def count_restyle() -> None:
            nonlocal restyles
            restyles += 1
            real_restyle()

        monkeypatch.setattr(joined, "refresh_settings", count_refresh)
        monkeypatch.setattr(joined, "restyle", count_restyle)

        light = CaptionLook().with_panel("light", False)
        windows.set_look(light)
        assert (emitted, refreshes, restyles) == (1, 1, 1)

        # Repeating the exact same look emits nothing and does not touch joined chrome.
        windows.set_look(light)
        assert (emitted, refreshes, restyles) == (1, 1, 1)

        # Per-window opacity override stays respected on a repeat global look.
        first_window = next(iter(windows.windows.values()))
        first_window.opacity_wanted.emit(0.75)
        emitted_before = emitted
        refreshes_before = refreshes
        windows.set_look(light)
        assert first_window.look.opacity == 0.75
        assert emitted == emitted_before
        assert refreshes == refreshes_before
    finally:
        windows.close()


def test_caption_window_recolours_source_labels_on_panel_switch(
    qapp: QApplication,
) -> None:
    window = window_of(qapp, captions=4, look=CaptionLook(show_source=True))
    try:
        window.set_labels({APP: SourceLabel("Browser", "#4dd0e1")}, "You")
        assert (
            contrast("#4dd0e1", window.look.with_panel("light", False).background)
            < LABEL_CONTRAST
        )

        light = window.look.with_panel("light", False)
        window.set_look(light)
        assert window.look.panel == "light"
        display = window.canvas.view._display
        for label in (*display.labels.sources.values(), display.labels.you):
            assert contrast(label.color, light.background) >= LABEL_CONTRAST

        dark = light.with_panel("dark", True)
        window.set_look(dark)
        assert window.look.panel == "dark"
        display = window.canvas.view._display
        for label in (*display.labels.sources.values(), display.labels.you):
            assert contrast(label.color, dark.background) >= LABEL_CONTRAST
    finally:
        window.close()


def test_panel_flip_with_panels_and_windows_keeps_settings_in_sync(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore()
    desktop = make_app(store, tools=False)
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    panels = Panels(desktop.settings, windows)
    desktop.settings.changed.connect(
        lambda: windows.set_look(caption_look(desktop.settings.value, panels.in_use()))
    )
    try:
        emits = 0

        def count_emit() -> None:
            nonlocal emits
            emits += 1

        windows.look_changed.connect(count_emit)
        panels.look.set_panel("light")
        assert emits == 1
        assert panels.look_waiting is True

        # Settle saves settings and triggers follow -> set_look with same look:
        # CaptionWindows early-returns without a duplicate look_changed emit.
        qapp.processEvents()
        assert panels.look_waiting is True
        panels._look_settles.timeout.emit()
        assert panels.look_waiting is False
        assert desktop.settings.value.caption_panel == "light"
        assert emits == 1
    finally:
        panels.save_look()
        windows.close()
        desktop.close()
