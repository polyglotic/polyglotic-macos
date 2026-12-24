"""Measure and bound Light <-> Dark caption panel switch latency.

Drives the real `SettingsPopover` panel toggle through `Panels`,
`CaptionWindows`, `CaptionWindow`, a docked `SidePanel`, and an open
`SettingsPopover`, measuring offscreen on CPU with in-memory stores.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication
from tests.budget_judge import Sampled, within
from tests.ui.fakes import MemorySettingsStore, make_app
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_caption_window import APP, MIC

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.main import Panels, caption_look
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.settings_popover import SettingsPopover
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect

PANEL_SWITCH = Budget(
    "caption_panel_switch",
    80.0,
    "a Light <-> Dark caption panel toggle across window, side panel, and popover",
)
_SAMPLE_PAIRS = 5


@contextmanager
def _wired_panel_scene(
    qapp: QApplication,
    *,
    extra_subscribers: int = 20,
    captions: int = 25,
) -> Iterator[
    tuple[
        Panels,
        CaptionWindows,
        CaptionWindow,
        SidePanel,
        SettingsPopover,
        MemorySettingsStore,
    ]
]:
    store = MemorySettingsStore()
    desktop = make_app(store, tools=False)
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    transcripts = Transcripts(windows, store, parent=desktop)
    panels = Panels(desktop.settings, windows, transcripts)
    popover: SettingsPopover | None = None
    try:
        windows.panel_wanted.connect(panels.look.set_panel)
        desktop.settings.changed.connect(
            lambda: windows.set_look(
                caption_look(desktop.settings.value, panels.in_use())
            )
        )
        # Mirror the app's settings subscribers so any synchronous save shows up.
        for _ in range(extra_subscribers):
            desktop.settings.changed.connect(lambda: None)
        windows.set_labels({APP: SourceLabel("Browser", "#4dd0e1")}, "You")
        windows.set_captioned([("Browser", APP)])
        window = windows.windows["Browser"]
        window.resize(720, 320)
        for update in finished_updates(captions, source=APP):
            window.receive(update)
            transcripts.apply(update)
        window.show()
        assert transcripts.side_panels.attach(window)
        panel = transcripts.side_panels.shown[window]
        panel.show()
        window.toggle_settings()
        popover = window._popovers.popover
        assert popover is not None and popover.isVisible()
        qapp.processEvents()
        yield panels, windows, window, panel, popover, store
    finally:
        panels.save_look()
        if popover is not None and shiboken6.isValid(popover):
            popover.close()
        transcripts.close()
        windows.close()
        desktop.close()


def _click_panel(popover: SettingsPopover, target: str) -> None:
    index = popover.panel._values.index(target)
    popover.panel.buttons[index].click()


@pytest.mark.timing
def test_light_dark_panel_switch_latency(qapp: QApplication) -> None:
    with _wired_panel_scene(qapp) as (
        panels,
        _windows,
        window,
        panel,
        popover,
        _store,
    ):
        assert window.look.panel == "dark"
        # Warm up both directions once before measuring.
        for target in ("light", "dark"):
            _click_panel(popover, target)
            window.canvas.repaint()
            panel.repaint()
            qapp.processEvents()
            panels.save_look()
            qapp.processEvents()

        click_ms: list[float] = []
        paint_ms: list[float] = []

        def take() -> Sampled:
            runs: list[float] = []
            for _ in range(_SAMPLE_PAIRS):
                for target in ("light", "dark"):
                    start = perf_counter()
                    _click_panel(popover, target)
                    after_click = perf_counter()
                    window.canvas.repaint()
                    panel.repaint()
                    popover.repaint()
                    end = perf_counter()
                    click_ms.append((after_click - start) * 1000.0)
                    paint_ms.append((end - after_click) * 1000.0)
                    runs.append((end - start) * 1000.0)
                    qapp.processEvents()
                    panels.save_look()
                    qapp.processEvents()
            return Sampled(tuple(runs))

        try:
            within(PANEL_SWITCH, take)
        finally:
            if click_ms:
                click_ms_s = sorted(click_ms)
                paint_ms_s = sorted(paint_ms)
                total_ms_s = sorted(
                    c + p for c, p in zip(click_ms, paint_ms, strict=True)
                )
                mid = len(total_ms_s) // 2
                print(
                    f"panel switch median: total={total_ms_s[mid]:.2f} ms "
                    f"(click={click_ms_s[mid]:.2f} ms, paint={paint_ms_s[mid]:.2f} ms), "
                    f"max={total_ms_s[-1]:.2f} ms"
                )
        assert window.look.panel == "dark"
        assert panel.lifecycle.look.panel == "dark"
        assert popover.panel.buttons[popover.panel._values.index("dark")].isChecked()
