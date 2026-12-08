"""The caption-window recording control and local recording settings."""

import pytest
from PySide6.QtCore import QLocale
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QToolButton
from tests.ui_next.test_caption_window import Clock, _faded, _settle, window_of

from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next import caption_window as caption_window_module
from polyglotic_desktop.ui_next.audio_clips import ClipSettings


def test_no_record_control_shows_while_recording_is_hidden(qapp: QApplication) -> None:
    window = window_of(qapp, captions=0)
    try:
        assert window.record_button.isHidden()
        assert not any(
            button.isVisible()
            for button in window.findChildren(QToolButton, "caption_window.band.record")
        )
    finally:
        window.close()


def test_source_dot_and_recent_action(qapp: QApplication) -> None:
    window = window_of(qapp, captions=0, recording_available=True)
    try:
        button = window.record_button
        assert not button.isHidden()
        assert not button.isChecked() and button.text() == "○"
        assert button.popupMode() is QToolButton.ToolButtonPopupMode.DelayedPopup
        button.click()
        assert button.isChecked() and button.text() == "●"
        button.show_mode(ClipMode.RECENT)
        assert button.popupMode() is QToolButton.ToolButtonPopupMode.MenuButtonPopup
        recent = []
        button.recent.connect(lambda: recent.append(True))
        button.menu().actions()[0].trigger()
        assert recent == [True]
        button.show_mode(None)
        assert not button.isChecked() and button.menu() is None
        assert button.popupMode() is QToolButton.ToolButtonPopupMode.DelayedPopup
    finally:
        window.close()


def test_recording_dot_remains_visible_after_quiet(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock()
    monkeypatch.setattr(caption_window_module, "time", clock)
    window = _faded(qapp, clock, recording_available=True)
    try:
        window.record_button.show_mode(ClipMode.SENTENCE)
        _settle(window, clock)
        assert window.alpha == 1.0 and not window.band_shown
        window.record_button.show_mode(None)
        _settle(window, clock)
        assert window.alpha == 0.0
    finally:
        window.close()


def test_settings_show_three_modes_and_recording_size(qapp: QApplication) -> None:
    settings = ClipSettings()
    try:
        assert (
            settings.mode.currentData()
            == AppSettings().audio_clip_mode
            == ClipMode.SENTENCE
        )
        assert [settings.mode.itemData(i) for i in range(3)] == list(ClipMode)
        settings.recordings = lambda: [
            Recording("key", "group", 0, ClipMode.SESSION, "Public fixture", 31415)
        ]
        settings._fill()
        group = settings.menu.actions()[0].menu()
        assert isinstance(group, QMenu)
        action = group.actions()[-1]
        assert "Public fixture" in action.text()
        assert QLocale().formattedDataSize(31415) in action.text()
        played: list[str] = []
        settings.play_wanted.connect(played.append)
        action.trigger()
        assert played == ["key"]
    finally:
        settings.close()


def test_audio_deletion_asks_plain_questions(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    questions: list[str] = []

    def answer(
        _parent: object, _title: str, question: str
    ) -> QMessageBox.StandardButton:
        questions.append(question)
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(
        QMessageBox,
        "question",
        answer,
    )
    settings = ClipSettings()
    try:
        settings._delete("session")
        settings._delete(None)
        assert questions == [
            "Delete this session's audio?",
            "Delete all saved audio?",
        ]
    finally:
        settings.close()
