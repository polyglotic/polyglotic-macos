"""Public-API behaviour tests for MainWindow, SettingsPage, AppSettings, and dictation setup."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtGui import QAction, QFont
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from tests.ui.fakes import FakeAppList, MemorySettingsStore

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.listening.dictation import Said
from polyglotic_desktop.core.listening.sources import MIC
from polyglotic_desktop.main.dictation_setup import start_dictation
from polyglotic_desktop.ui import theme as ui_theme
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView


def _theme(*, dark: bool = True) -> style.Theme:
    palette = ui_theme.palette("dark" if dark else "light", ui_theme.current_theme)
    return style.Theme(asdict(palette), ui_theme.HEADING_FAMILY, dark=dark)


# -- AppSettings.second_languages_for -------------------------------------------------


def test_second_languages_for_combines_configured_and_requested_targets() -> None:
    """Combines stored choices, presets, and requested targets while dropping None."""
    settings = AppSettings(
        second_languages={"ja": "fr", "en": "en"},
        preset_second_languages={"es": "pt", "de": "de"},
        no_second_language=("ko",),
    )

    result = settings.second_languages_for(["zh", "ja", "en", "ko"])

    assert result == {
        "ja": "fr",
        "es": "pt",
        "zh": "en",
    }


def test_second_languages_for_prefers_preset_over_stored_and_deduplicates() -> None:
    """Preset second languages win over stored choices and order stays unique."""
    settings = AppSettings(
        second_languages={"ja": "fr", "zh": "de"},
        preset_second_languages={"ja": "en"},
    )

    result = settings.second_languages_for(["ja", "zh", "ja"])

    assert list(result.items()) == [("ja", "en"), ("zh", "de")]


# -- MainWindow.set_active_live_source ------------------------------------------------


def test_main_window_set_active_live_source_checks_only_matching_strip(
    qapp: QApplication,
) -> None:
    """Only the matching live strip is checked while on Study; None falls back to first."""
    style.use(_theme())
    window = MainWindow(QAction("Quit"))
    try:
        window.add_page("home", "Home", QWidget())
        window.add_page("study", "Study", QWidget())
        window.set_live_sessions(
            [("app:browser", "Browser", "Browser"), ("app:player", "Player", "Player")]
        )
        window.go_to("study")

        window.set_active_live_source("app:player")
        assert [strip.isChecked() for strip in window.live_strips[:2]] == [False, True]

        window.set_active_live_source("app:browser")
        assert [strip.isChecked() for strip in window.live_strips[:2]] == [True, False]

        # Clearing active key falls back to checking the first visible strip on Study.
        window.set_active_live_source(None)
        assert [strip.isChecked() for strip in window.live_strips[:2]] == [True, False]

        # Leaving Study unchecks all live strips even with an active source set.
        window.set_active_live_source("app:player")
        window.go_to("home")
        assert [strip.isChecked() for strip in window.live_strips[:2]] == [False, False]
    finally:
        window.close()
        window.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# -- MainWindow.follow_text_size ------------------------------------------------------


def test_main_window_follow_text_size_emits_only_when_scale_changes(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No-op when OS scale is unchanged; updates scale, restyles, and emits on change."""
    prior = style.windows_text_scale()
    style.use(_theme())
    style.use_text_scale(1.0)
    window = MainWindow(QAction("Quit"))
    emitted: list[float] = []
    window.text_size_changed.connect(lambda: emitted.append(style.windows_text_scale()))
    try:
        current = [1.0]
        monkeypatch.setattr(style, "text_scale_of", lambda _font: current[0])

        window.follow_text_size()
        assert emitted == []
        assert style.windows_text_scale() == 1.0

        current[0] = 1.25
        window.follow_text_size()
        assert emitted == [1.25]
        assert style.windows_text_scale() == 1.25

        # Calling again with the same OS font scale does not re-emit.
        window.follow_text_size()
        assert emitted == [1.25]

        # Real QFont argument type is passed through unchanged.
        seen_fonts: list[QFont] = []

        def fake_scale(font: QFont) -> float:
            seen_fonts.append(font)
            return 1.0

        monkeypatch.setattr(style, "text_scale_of", fake_scale)
        window.follow_text_size()
        assert len(seen_fonts) == 1
        assert isinstance(seen_fonts[0], QFont)
        assert emitted == [1.25, 1.0]
    finally:
        style.use_text_scale(prior)
        window.close()
        window.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# -- SettingsPage public display helpers ----------------------------------------------


def test_settings_page_show_keep_for_and_sessions_extras(qapp: QApplication) -> None:
    """show_keep_for selects or falls back to FOREVER; session helpers update controls."""
    style.use(_theme())
    page = SettingsPage(look=LookView(CaptionLook()))
    try:
        page.show_keep_for(KeepFor.ASK.value)
        assert page.keep_for.currentData() is KeepFor.ASK
        sessions_summary = page._sections["sessions"].header.findChild(
            QLabel, "settings.group.summary"
        )
        assert sessions_summary is not None
        assert page.keep_for.currentText() in (
            sessions_summary.toolTip() or sessions_summary.text()
        )

        # Unknown retention value falls back safely to KeepFor.FOREVER.
        page.show_keep_for(999)
        assert page.keep_for.currentData() is KeepFor.FOREVER

        page.show_side_panel_tab("words")
        assert page.sessions_extras.side_panel_tab.currentData() == "words"

        page.show_side_panel_tab("transcript")
        assert page.sessions_extras.side_panel_tab.currentData() == "transcript"

        page.show_open_transcript_on_close(False)
        assert not page.sessions_extras.open_transcript_on_close.switch.isChecked()

        page.show_open_transcript_on_close(True)
        assert page.sessions_extras.open_transcript_on_close.switch.isChecked()
    finally:
        page.close()
        page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# -- main.dictation_setup.start_dictation ---------------------------------------------


class _FakeHoldKey:
    def __init__(self, *, starts: bool = True) -> None:
        self.starts = starts
        self.started = False
        self.stopped = False

    def start(self) -> bool:
        self.started = self.starts
        return self.starts

    def stop(self) -> None:
        self.stopped = True


class _FakeMicCapture:
    def __init__(self) -> None:
        self.stopped = False

    def start(self, _on_audio: Callable[..., None]) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True


class _FakeTypingPermission:
    def __init__(self, *, allowed: bool) -> None:
        self._allowed = allowed
        self.opened = 0

    def allowed(self) -> bool:
        return self._allowed

    def open_settings(self) -> None:
        self.opened += 1


def _build_dictation_fakes(
    qapp: QApplication,
    *,
    store: MemorySettingsStore,
    dictation_supported: bool = True,
    hold_starts: bool = True,
    typing_allowed: bool = True,
) -> tuple[DesktopApp, SettingsPage, Any, Any, Any, Any, list[_FakeHoldKey]]:
    desktop = DesktopApp(store, None, FakeAppList())
    desktop.set_connection(ConnectionState.LISTENING)
    settings_page = SettingsPage(look=LookView(CaptionLook()))
    hotkeys_opened: list[int] = []
    hub = SimpleNamespace(
        settings=settings_page,
        open_hotkeys_settings=lambda: hotkeys_opened.append(1),
    )
    held_keys: list[_FakeHoldKey] = []

    def hold_key(
        _key: str,
        _down: Callable[[], None],
        _up: Callable[[], None],
        _other: Callable[[], None],
    ) -> _FakeHoldKey:
        handle = _FakeHoldKey(starts=hold_starts)
        held_keys.append(handle)
        return handle

    permission = _FakeTypingPermission(allowed=typing_allowed)
    system = SimpleNamespace(
        dictation=dictation_supported,
        mic_capture=lambda _device: _FakeMicCapture(),
        window_is_ours=lambda _window: False,
        type_text=lambda _text: True,
        keyboard_window=lambda: 0,
        keys=lambda _key: False,
        hold_key=hold_key,
        typing_permission=permission,
    )
    watched: list[tuple[object, float]] = []

    def watch_captions(source: object, start: float) -> None:
        watched.append((source, start))

    pipeline = SimpleNamespace(
        watch_captions=watch_captions,
        finished_captions=lambda _span, _end: None,
        unwatch_captions=lambda _span: None,
        caption_level=lambda _source: 0.0,
    )
    listener = SimpleNamespace(dictated=None)
    speech_queue = SimpleNamespace(
        dictation_send=lambda _req, _audio: None,
        dictation_forget=lambda: None,
    )
    return (
        desktop,
        settings_page,
        hub,
        system,
        pipeline,
        SimpleNamespace(
            listener=listener,
            speech_queue=speech_queue,
            watched=watched,
            permission=permission,
            hotkeys_opened=hotkeys_opened,
        ),
        held_keys,
    )


def test_start_dictation_wires_signed_out_caption_mic_and_key_refusal(
    qapp: QApplication,
) -> None:
    """Signed-out holds never request a session, caption_mic=False skips watching,
    and refused keys surface a warning on SettingsPage."""
    store = MemorySettingsStore(
        {
            "dictation": True,
            "dictation_key": "right_ctrl",
            "caption_mic": False,
        }
    )
    desktop, settings_page, hub, system, pipeline, refs, held_keys = (
        _build_dictation_fakes(qapp, store=store, typing_allowed=False)
    )
    sources = SimpleNamespace(sample_on=False)
    demand_calls: list[tuple[bool, bool]] = []
    signed_in = [False]
    dictation = start_dictation(
        sources,  # type: ignore[arg-type]
        app=qapp,
        desktop=desktop,
        hub=hub,
        system=system,
        pipeline=pipeline,
        listener=refs.listener,
        speech_queue=refs.speech_queue,
        mic_held=lambda _held, _tail: None,
        signed_in=lambda: signed_in[0],
        follow_demand=lambda sample_on, wanted: demand_calls.append(
            (sample_on, wanted)
        ),
    )
    signs: list[str] = []
    dictation.controller.sign_changed.connect(lambda state, _lvl: signs.append(state))
    try:
        assert refs.listener.dictated == dictation.controller.answered
        assert held_keys and held_keys[0].started

        # Signed-out hold must not call follow_demand.
        dictation.controller.key_down()
        QApplication.processEvents()
        assert demand_calls == []
        assert Said.SIGN_IN.value in signs
        dictation.controller.key_up()
        QApplication.processEvents()

        # Signed-in hold requests the listening session and respects caption_mic=False.
        signed_in[0] = True
        dictation.controller.key_down()
        QApplication.processEvents()
        assert demand_calls == [(False, True)]
        assert refs.watched == []
        dictation.controller.stop()
        QApplication.processEvents()

        # Key box listening pauses the global hold key; leaving restores it.
        dictation.key_box(True)
        assert held_keys[0].stopped
        dictation.key_box(False)
        assert len(held_keys) >= 2 and held_keys[-1].started

        # Typing permission denied shows Settings warning and opens OS settings.
        dictation.controller.sign_changed.emit(Said.NOT_ALLOWED.value, 0.0)
        assert not settings_page.typing_not_allowed.isHidden()
        settings_page.typing_settings_wanted.emit()
        assert refs.permission.opened == 1

        # Hotkeys settings request routes through hub.
        desktop.hotkeys_settings_wanted.emit()
        assert refs.hotkeys_opened == [1]

        # Refused new key keeps prior saved key and alerts SettingsPage.
        system.hold_key = lambda _k, _d, _u, _o: _FakeHoldKey(starts=False)
        settings_page.dictation_key_wanted.emit("f12")
        assert desktop.settings.value.dictation_key == "right_ctrl"

        # Enabling caption_mic=True allows watch_captions during a hold.
        desktop.settings.update(caption_mic=True)
        dictation.controller.key_down()
        QApplication.processEvents()
        assert refs.watched and refs.watched[0][0] is MIC
        dictation.controller.stop()
        QApplication.processEvents()
    finally:
        dictation.controller.stop()
        dictation.mic.stop()
        dictation.key.stop()
        desktop.close()
        settings_page.close()
        settings_page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def test_start_dictation_hides_offer_when_platform_unsupported(
    qapp: QApplication,
) -> None:
    """When system.dictation is False, DesktopApp hides dictation and binds no key."""
    store = MemorySettingsStore({"dictation": True, "dictation_key": "right_ctrl"})
    desktop, settings_page, hub, system, pipeline, refs, held_keys = (
        _build_dictation_fakes(qapp, store=store, dictation_supported=False)
    )
    dictation = start_dictation(
        SimpleNamespace(sample_on=False),  # type: ignore[arg-type]
        app=qapp,
        desktop=desktop,
        hub=hub,
        system=system,
        pipeline=pipeline,
        listener=refs.listener,
        speech_queue=refs.speech_queue,
        mic_held=lambda _held, _tail: None,
        signed_in=lambda: True,
        follow_demand=lambda _sample_on, _wanted: None,
    )
    try:
        assert not desktop.dictation.isVisible()
        assert held_keys == []
    finally:
        dictation.controller.stop()
        dictation.mic.stop()
        dictation.key.stop()
        desktop.close()
        settings_page.close()
        settings_page.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
