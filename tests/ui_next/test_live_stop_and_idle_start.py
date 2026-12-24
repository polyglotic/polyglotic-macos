"""Stopping captions and returning to idle."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QFont, QFontMetrics
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.lexicon.sample import chinese_sample
from tests.ui.fakes import MemorySettingsStore, tools_for
from tests.ui.test_main_wiring import ChangingAppList

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM, SourceId
from polyglotic_desktop.main import (
    Interface,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.study_page import StudyPage


@pytest.fixture
def live_interface(
    qapp: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Interface]:
    for name in ("LOCALAPPDATA", "XDG_DATA_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
            "caption_mic": True,
            "mic_device": "{mic-preserved}",
        }
    )
    tools = tools_for(ChineseDictionary(chinese_sample()), "hsk-2025")
    desktop = DesktopApp(store, tools, ChangingAppList())
    built = new_interface(
        desktop, store, tools, per_app=True, history_start=KeepFor.FOREVER
    )
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    built.hub.window.show()
    qapp.processEvents()
    try:
        yield built
    finally:
        built.hub.window.keep_in_tray = False
        desktop.close()
        built.close()
        qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_idle_sidebar_shows_start_captions_and_starts_everything_pc_plays(
    live_interface: Interface, qapp: QApplication
) -> None:
    window = live_interface.hub.window
    desktop = live_interface.hub.desktop
    # Whole-system capture defaults to on. The click must turn it on itself.
    desktop.settings.update(whole_system=False)
    assert not desktop.settings.value.whole_system

    start_btn = window.start_captions_button
    assert start_btn.objectName() == "sidebar.start_captions"
    assert start_btn.isVisible()
    assert not window.live_strips[0].isVisible()
    assert start_btn.text() == "Start captions"
    everything = pc_or_mac("Everything the PC plays", "Everything the Mac plays")
    assert everything in start_btn.accessibleName()
    assert everything in start_btn.toolTip()
    assert (
        start_btn.mapTo(window, QPoint(0, 0)).y()
        < window.nav_buttons["home"].mapTo(window, QPoint(0, 0)).y()
    )

    QTest.mouseClick(start_btn, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert desktop.settings.value.whole_system is True
    assert desktop.settings.value.caption_mic is True
    assert desktop.settings.value.mic_device == "{mic-preserved}"

    live_interface.windows.set_captioned([("system", WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    qapp.processEvents()

    assert not start_btn.isVisible()
    assert window.live_strips[0].isVisible()
    assert window.live_strips[0].stop_button.isVisible()


def test_sidebar_live_strip_stop_button_stops_single_and_multi_source(
    live_interface: Interface, qapp: QApplication
) -> None:
    window = live_interface.hub.window
    desktop = live_interface.hub.desktop

    # 1. Single source: clicking Stop stops captioning without entering Study.
    desktop.settings.update(whole_system=True)
    live_interface.windows.set_captioned([("system", WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    window.go_to("settings")
    qapp.processEvents()

    strip = window.live_strips[0]
    assert strip.isVisible() and strip.stop_button.isVisible()
    assert strip.stop_button.objectName() == "sidebar.live_strip.stop"
    assert "Stop captioning" in strip.stop_button.accessibleName()
    assert "Stop captioning" in strip.stop_button.toolTip()

    QTest.mouseClick(strip.stop_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert desktop.settings.value.whole_system is False
    assert window.current == "settings"
    assert not strip.isVisible()
    assert window.start_captions_button.isVisible()

    # 2. Multi-source separate: clicking one Stop removes only that source.
    desktop.settings.update(
        whole_system=False,
        apps=("Discord", "Browser"),
    )
    live_interface.windows.set_captioned(
        [("Discord", SourceId("app-1")), ("Browser", SourceId("app-2"))]
    )
    live_interface.windows.separate()
    qapp.processEvents()

    visible = [s for s in window.live_strips if s.isVisible()]
    assert len(visible) == 2
    QTest.mouseClick(visible[1].stop_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert desktop.settings.value.apps == ("Discord",)

    # 3. Multi-source joined: clicking Stop stops all joined sources.
    desktop.settings.update(
        whole_system=False,
        apps=("Discord", "Browser"),
    )
    live_interface.windows.set_captioned(
        [("Discord", SourceId("app-1")), ("Browser", SourceId("app-2"))]
    )
    live_interface.windows.join()
    qapp.processEvents()

    joined = [s for s in window.live_strips if s.isVisible()]
    assert len(joined) == 1
    QTest.mouseClick(joined[0].stop_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert desktop.settings.value.apps == ()
    assert not desktop.settings.value.whole_system


def test_live_session_bar_stop_button_stops_captioning_from_any_page(
    live_interface: Interface, qapp: QApplication
) -> None:
    window = live_interface.hub.window
    desktop = live_interface.hub.desktop

    desktop.settings.update(whole_system=True)
    live_interface.windows.set_captioned([("system", WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    window.go_to("settings")
    qapp.processEvents()

    bar = window.live_bar
    assert bar.isVisible()
    assert bar.stop_button.isVisible()
    assert bar.stop_button.objectName() == "main_window.live_bar.stop"
    assert bar.stop_button.text() == "Stop"
    assert "Stop captioning" in bar.stop_button.accessibleName()
    font = QFont(bar.font())
    font.setPixelSize(style.px(13))
    font.setWeight(QFont.Weight.DemiBold)
    status_width = QFontMetrics(font).horizontalAdvance(bar.text().replace("&&", "&"))
    left = style.px(16) + style.px(7) + style.px(12)
    assert bar.stop_button.x() == left + status_width + style.px(8)
    assert bar.stop_button.geometry().right() < bar.return_pill_rect.left()
    assert bar.return_pill_rect.right() == bar.width() - style.px(12)

    bar.setFixedWidth(style.px(320))
    bar.set_entries(((WHOLE_SYSTEM, "A long session name " * 10),))
    qapp.processEvents()
    pill = bar.return_pill_rect
    stop = bar.stop_button.geometry()
    assert stop.left() > left
    assert stop.width() == bar.stop_button.sizeHint().width()
    assert stop.right() < pill.left() < pill.right() == bar.width() - style.px(12)
    assert bar.childAt(stop.center()) is bar.stop_button
    assert bar.childAt(pill.center().toPoint()) is None
    from tools.ui_lab import checks

    painted = "".join(p.text or "" for p in checks.record_text(bar) if p.widget is bar)
    assert bar.return_cue_text in painted
    cue_font = bar._bar_font(12)
    for sample in (bar.return_cue_text, "Volver a los subtítulos", "返回字幕"):
        assert bar._cue_text_width(cue_font, sample) >= (
            QFontMetrics(cue_font).horizontalAdvance(sample) + 2
        )
    QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=pill.center().toPoint())
    qapp.processEvents()
    assert window.current == "study"
    assert desktop.settings.value.whole_system is True
    window.go_to("settings")
    qapp.processEvents()

    QTest.mouseClick(bar.stop_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert desktop.settings.value.whole_system is False
    assert window.current == "settings"
    assert not bar.isVisible()
    assert window.start_captions_button.isVisible()


def test_study_page_header_stop_button_stops_across_layouts_and_hides_on_ended(
    live_interface: Interface, qapp: QApplication
) -> None:
    window = live_interface.hub.window
    desktop = live_interface.hub.desktop

    desktop.settings.update(whole_system=True)
    live_interface.windows.set_captioned([("system", WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    qapp.processEvents()

    QTest.mouseClick(window.live_strips[0], Qt.MouseButton.LeftButton)
    qapp.processEvents()

    study = window.pages["study"]
    assert isinstance(study, StudyPage)
    assert study.stop_button.objectName() == "study.stop"
    assert study.stop_button.isVisible()
    assert study.stop_button.text() == "Stop"

    def check_header(*, ended: bool = False) -> None:
        assert study.live_dot.isVisible() == (not ended)
        assert study.stop_button.isVisible() == (not ended)
        items: list[QWidget] = [study.live_badge, study.title_label]
        if not ended:
            items = [study.live_dot, *items, study.stop_button]
        previous = None
        for item in items:
            assert item.isVisible()
            assert study.header.rect().contains(item.geometry())
            assert item.width() >= item.sizeHint().width()
            if previous is not None:
                assert item.x() - previous.geometry().right() - 1 == 8
            previous = item

    check_header()

    # Remains visible across Captions only, Panel only, Show both, and Detached.
    for btn_name in ("study.expand_captions", "study.expand_panel", "study.both"):
        btn = study.findChild(type(study._return), btn_name) or next(
            b for b in study._choice.buttons if b.objectName() == btn_name
        )
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        check_header()

    study.detach()
    qapp.processEvents()
    check_header()
    study._return_captions()
    qapp.processEvents()
    check_header()

    QTest.mouseClick(study.stop_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    live_interface.windows.set_captioned([])
    desktop.set_connection(ConnectionState.STOPPED)
    live_interface.hub.follow()
    qapp.processEvents()

    assert desktop.settings.value.whole_system is False
    assert study.live_badge.text() == "Ended"
    check_header(ended=True)


def test_study_stop_stops_active_sample_session(
    live_interface: Interface, qapp: QApplication
) -> None:
    from polyglotic_desktop.ui.settings import SOURCE_KEY_SAMPLE

    window = live_interface.hub.window
    sample_calls: list[bool] = []
    live_interface.hub.sample = sample_calls.append
    live_interface.windows.set_captioned([("sample", SourceId(SOURCE_KEY_SAMPLE))])
    qapp.processEvents()

    live_interface.hub._open_live_session(SOURCE_KEY_SAMPLE)
    qapp.processEvents()

    study = window.pages["study"]
    assert isinstance(study, StudyPage)
    QTest.mouseClick(study.stop_button, Qt.MouseButton.LeftButton)
    qapp.processEvents()

    assert sample_calls == [False]
