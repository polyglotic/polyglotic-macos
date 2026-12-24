"""Player preferences travel with the shared profile, including across hosts."""

from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import numpy as np
import pytest
from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtTest import QTest
from tests.ui.fakes import MemorySettingsStore
from tests.ui_next.conftest import qapp  # noqa: F401 - shared Qt application
from tests.ui_next.history_seed import history_archive
from tests.ui_next.test_recording_playback_everywhere import (
    AREA,
    KEY,
    SOURCE,
    _close_windows,
    _Output,
    add,
    open_panel,
    publish,
    wait,
)

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
from polyglotic_desktop.main.voices import start_voices
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.transcripts import Transcripts


def test_volume_persists_in_settings_with_default_full():
    store = MemorySettingsStore({"other": "keep"})
    assert Settings(store).recording_volume == 1.0
    for invalid in (None, True, False, "0.5", -0.1, 1.01, float("nan"), float("inf")):
        store.values["recording_volume"] = invalid
        assert Settings(store).recording_volume == 1.0
    for level in (0.375, 0.0, 1.0, 0.42):
        settings = Settings(store)
        settings.set_recording_volume(level)
        settings.set_recording_volume(float("nan"))
        settings.set_recording_volume(-1)
        settings.set_recording_volume(2)
        assert settings.recording_volume == level
        settings.update(show_delay=not settings.value.show_delay)
        assert store.values["other"] == "keep"
        assert store.values["recording_volume"] == level
        assert Settings(store).recording_volume == level


@pytest.mark.usefixtures("qapp")
def test_saved_volume_reaches_history_transcript_and_docked_player():
    store = MemorySettingsStore({"recording_volume": 0.25})
    desktop = QObject()
    desktop.settings = Settings(store)
    speaker = _Output()
    recording = RecordedSession(
        (Stretch("demo", 0, 8000, 8000, lambda _, n: np.full(n, 0.5, np.float32)),),
        8000,
        has_history_timing=True,
    )
    audio = MagicMock()
    audio.recorded_session.return_value = recording
    clips = Mock()
    clips.has_active_session.return_value = False
    archive = history_archive()
    refs = {}
    add(archive, refs, SOURCE, "s", [("a", 0, 1000, "Example")])
    page = HistoryPage(archive)
    windows = CaptionWindows(None, areas=lambda: [AREA])
    transcripts = Transcripts(windows, None)
    coordinator = SessionRecordingCoordinator(
        windows=windows,
        transcripts=transcripts,
        clips=clips,
        history=None,
        session_audio=audio,
        sync_mic=lambda: None,
        is_capturing=lambda _: False,
    )
    try:
        start_voices(
            SimpleNamespace(speaker=lambda _: speaker, list_voices_at_start=False),
            desktop,
            SimpleNamespace(
                windows=windows,
                transcripts=transcripts,
                hub=SimpleNamespace(words=None),
                history=None,
                history_page=page,
                history_archive=archive,
            ),
            SimpleNamespace(every=()),
            Mock(),
            clips,
            Mock(),
            coordinator,
            audio,
        )
        assert page.open_session("s")
        history = page.session.playback
        wait(lambda: history.isVisible() and history.volume.width() > 0)
        assert history.volume.value() == 25
        history.play.click()
        assert np.all(np.frombuffer(speaker.clips[0][0][0], "<i2") == 4096)
        before = store.saves
        slider = history.volume
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(slider, left)
        end = QPoint(slider.width() - 1, slider.height() // 2)
        QTest.mouseMove(slider, end)
        speaker.pull()
        assert np.all(np.frombuffer(speaker.clips[0][1][0], "<i2")[40:] == 16384)
        assert store.saves == before
        QTest.mouseRelease(slider, left, pos=end)
        assert store.saves == before + 1
        assert Settings(store).recording_volume == 1.0
        history.play.click()
        desktop.settings.set_recording_volume(0.375)
        assert slider.value() == 38
        assert Settings(store).recording_volume == 0.375
        slider.setValue(60)
        assert Settings(store).recording_volume == 0.6

        windows.line_for = refs.get
        windows.set_labels({SOURCE: SourceLabel("Demo", "#669ce0")}, "You")
        windows.set_captioned([(KEY, SOURCE)])
        transcripts.recording_started(SOURCE, "s")
        publish(windows, transcripts, SOURCE, "a", "Example")
        transcripts.show(KEY)
        window = transcripts.shown[KEY]
        wait(lambda: window.live_player is not None)
        live = window.live_player
        assert live.isVisible() and live.volume.value() == 60
        live.play.click()
        assert np.all(np.frombuffer(speaker.clips[-1][0][0], "<i2") == 9830)
        live.play.click()
        live.mute.click()
        assert Settings(store).recording_volume == 0
        assert history.volume.value() == 0

        panel = open_panel(windows, transcripts)
        wait(lambda: panel.findChild(SessionPlayback) is not None)
        docked = panel.findChild(SessionPlayback)
        assert docked.isVisible() and docked.volume.value() == 0
        docked.play.click()
        assert not any(speaker.clips[-1][0][0])
        docked.mute.click()
        assert docked.volume.value() == 100
        assert Settings(store).recording_volume == 1.0
        docked.stop()
    finally:
        if page.session is not None:
            page.session.close()
        page.close()
        page.deleteLater()
        _close_windows(windows, transcripts)
        archive.close()
