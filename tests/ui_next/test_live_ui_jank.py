"""Regression tests for live-caption UI-thread jank in Hub and CaptionMarks."""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tools.recorded_captions import APP, MIC, clause, finished

import polyglotic_desktop.main.hub as hub_module
from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import DisplayOptions, WordLinks
from polyglotic_desktop.main import Hub, Panels
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.placement import Rect

EN = Language("en")


def _build_hub(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Hub, list[str]]:
    calls: list[str] = []
    original = hub_module.build_learner_home_pulse

    def spy(learner: Any) -> Any:
        calls.append(learner.language)
        return original(learner)

    monkeypatch.setattr(hub_module, "build_learner_home_pulse", spy)
    tools = chinese_tools()
    desktop = DesktopApp(MemorySettingsStore(), tools, FakeAppList())
    windows = CaptionWindows(None, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    panels = Panels(desktop.settings, windows)
    assert desktop.apps is not None
    hub = Hub(desktop, windows, panels, desktop.apps, True)
    return hub, calls


def test_hub_skips_home_exposure_while_hidden_and_coalesces_when_visible(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, calls = _build_hub(monkeypatch)
    tools = hub.desktop.tools
    assert tools is not None
    try:
        # Before the main window is shown, Home is hidden: zero pulse builds.
        assert not hub.home.isVisible()
        assert calls == []
        assert hub._home_exposure_dirty is True

        # Showing Home flushes the pending initial pulse once.
        hub.show()
        qapp.processEvents()
        assert hub.home.isVisible()
        assert len(calls) == 1
        assert hub._home_exposure_dirty is False

        # Switching away from Home stops all exposure pulse rebuilds.
        hub.window.go_to("words")
        qapp.processEvents()
        assert not hub.home.isVisible()
        calls.clear()
        for _ in range(20):
            tools.changed.emit(Changed.EXPOSURES.value)
        qapp.processEvents()
        assert calls == []
        assert hub._home_exposure_dirty is True
        assert hub._home_exposure_timer is not None
        assert not hub._home_exposure_timer.isActive()

        # Returning to Home refreshes exactly once.
        hub.window.go_to("home")
        qapp.processEvents()
        assert hub.home.isVisible()
        assert len(calls) == 1
        assert hub._home_exposure_dirty is False

        # Bursts of EXPOSURES while Home is visible coalesce via the single-shot timer.
        calls.clear()
        for _ in range(10):
            tools.changed.emit(Changed.EXPOSURES.value)
        assert calls == []
        assert hub._home_exposure_dirty is True
        assert hub._home_exposure_timer.isActive()
        assert hub._home_exposure_timer.isSingleShot()
        assert hub._home_exposure_timer.interval() == hub_module.HOME_EXPOSURE_EVERY_MS

        hub._run_home_exposure_refresh()
        assert len(calls) == 1
        assert hub._home_exposure_dirty is False

        # If Home becomes hidden before a pending timer fires, skip the build.
        calls.clear()
        hub._home_exposure_timer.stop()
        tools.changed.emit(Changed.EXPOSURES.value)
        assert hub._home_exposure_timer.isActive()
        hub.window.go_to("progress")
        qapp.processEvents()
        hub._run_home_exposure_refresh()
        assert calls == []
        assert hub._home_exposure_dirty is True

        # Returning to Home flushes the deferred refresh.
        hub.window.go_to("home")
        qapp.processEvents()
        assert len(calls) == 1
        assert hub._home_exposure_dirty is False

        # SENTENCES changes never trigger a pulse rebuild.
        calls.clear()
        tools.changed.emit(Changed.SENTENCES.value)
        assert calls == []
        assert not hub._home_exposure_timer.isActive()

        # STATUSES cancels any pending EXPOSURES debounce and refreshes immediately.
        tools.changed.emit(Changed.EXPOSURES.value)
        assert hub._home_exposure_timer.isActive()
        tools.changed.emit(Changed.STATUSES.value)
        assert not hub._home_exposure_timer.isActive()
        assert len(calls) == 1
        assert hub._home_exposure_dirty is False
    finally:
        hub.close()
        hub.windows.close()
        hub.desktop.close()


def test_hub_flushes_dirty_home_exposure_on_show_after_hidden_burst(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub, calls = _build_hub(monkeypatch)
    tools = hub.desktop.tools
    assert tools is not None
    try:
        hub.show()
        qapp.processEvents()
        assert len(calls) == 1

        # Hide window (e.g., to tray) while staying on the Home tab.
        hub.window.hide()
        qapp.processEvents()
        assert not hub.home.isVisible()
        calls.clear()
        for _ in range(15):
            tools.changed.emit(Changed.EXPOSURES.value)
        qapp.processEvents()
        assert calls == []
        assert hub._home_exposure_dirty is True

        # Re-showing the window flushes the deferred pulse once.
        hub.show()
        qapp.processEvents()
        assert len(calls) == 1
        assert hub._home_exposure_dirty is False
    finally:
        hub.close()
        hub.windows.close()
        hub.desktop.close()


def test_caption_marks_reuses_resolved_words_for_past_known_links(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = chinese_tools()
    entry = tools.lookup("电脑")[0]
    tools.vocabulary.save(
        entry.entry_id,
        entry.headword,
        entry.traditional,
        entry.reading,
        "",
        LookupContext(""),
    )
    view = CaptionLines(
        (APP,),
        EN,
        keep=10,
        options=DisplayOptions(word_links=WordLinks.COLOURS),
    )
    view.apply(
        finished(
            "linked",
            clause("我的电脑又卡了", "My computer froze", (("电脑", "computer"),)),
        )
    )
    line = view.lines[0]

    word_calls: list[tuple[str, str | None, tuple[tuple[int, int, str], ...]]] = []
    original = tools.words_in

    def spy_words_in(
        text: str, language: str | None = None, said: Any = ()
    ) -> list[Any]:
        word_calls.append((text, language, tuple(said)))
        return original(text, language, said)

    monkeypatch.setattr(tools, "words_in", spy_words_in)

    marks = CaptionMarks(tools)
    marks.set_look(WordLinks.COLOURS, coverage=LinkChoice.PAST_KNOWN)
    marks(line, 0)

    assert len(word_calls) == 1
    assert word_calls[0][0] == "我的电脑又卡了"
