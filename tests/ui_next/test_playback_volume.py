"""Exercise recording controls through the docked transcript and its speaker."""

from itertools import combinations

import numpy as np
import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from tests.ui_next import test_recording_playback_everywhere as playback
from tests.ui_next.hand_clock import wheel

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.ui_next.kit.glyphs import Glyph

recorded_panel = playback.recorded_panel


def _check_block(player, speaker, position, sample):
    pcm, rate = speaker.clips[0][-1]
    assert rate == 8000 and len(pcm) == 3200
    values = np.frombuffer(pcm, "<i2")
    # Allow the gain ramp only on audible changes.
    assert np.all(values[40 if sample else 0 :] == sample)
    assert player.timeline.value() == position
    assert len(speaker.clips) == 1


def _pause_mid_block(player, speaker):
    start = player.timeline.value()
    speaker.clock.now += 0.1
    playback.wait(lambda: player.timeline.value() > start)
    paused = player.timeline.value()
    assert start < paused < start + 200
    player.play.click()
    speaker.clock.now += 1
    QTest.qWait(60)
    assert player.timeline.value() == paused


def test_volume_scales_playback_pcm_live_without_restart(recorded_panel):
    _, player, speaker = recorded_panel
    volume = player.volume
    assert volume.isVisible() and volume.accessibleName() == "Recording volume"
    assert (volume.minimum(), volume.maximum(), volume.value()) == (0, 100, 100)
    player.timeline.setValue(5400)
    player.play.click()
    generation, stops = player._generation, speaker.stops
    _check_block(player, speaker, 5400, -8192)

    volume.setValue(25)
    assert "25%" in volume.toolTip()
    speaker.pull()
    _check_block(player, speaker, 5600, -2048)
    volume.setValue(75)
    speaker.pull()
    _check_block(player, speaker, 5800, -6144)

    # The original six-second recording is exhausted. The live snapshot
    # now contains one more stretch with a different amplitude.
    extra = Stretch("last", 6000, 8000, 3200, lambda _, n: np.full(n, 0.5, np.float32))
    player.update_audio(RecordedSession((extra,), 8000, has_history_timing=True))
    speaker.pull()
    _check_block(player, speaker, 6000, 12288)
    volume.setFocus()
    QTest.keyClick(volume, Qt.Key.Key_Left)
    assert volume.value() == 74
    speaker.pull()
    _check_block(player, speaker, 6200, 12124)
    assert (player._generation, speaker.stops) == (generation, stops)
    _pause_mid_block(player, speaker)


def test_mute_toggle_silences_output_and_restores_previous_volume(recorded_panel):
    _, player, speaker = recorded_panel
    volume, mute = player.volume, player.mute
    assert mute.isVisible() and mute.accessibleName() == "Mute recording"
    volume.setValue(50)
    player.play.click()
    generation, stops = player._generation, speaker.stops
    _check_block(player, speaker, 0, 4096)
    QTest.mouseClick(mute, Qt.MouseButton.LeftButton)
    assert mute.glyph == Glyph.NO_VOICE and volume.value() == 0
    assert mute.accessibleName() == "Unmute recording"
    speaker.pull()
    _check_block(player, speaker, 200, 0)
    speaker.pull()
    _check_block(player, speaker, 400, 0)
    QTest.mouseClick(mute, Qt.MouseButton.LeftButton)
    assert mute.glyph == Glyph.SPEAKER and volume.value() == 50
    speaker.pull()
    _check_block(player, speaker, 600, 4096)
    left = Qt.MouseButton.LeftButton
    QTest.mousePress(volume, left)
    QTest.mouseMove(volume, QPoint(volume.width() // 4, volume.height() // 2))
    zero = QPoint(0, volume.height() // 2)
    QTest.mouseMove(volume, zero)
    QTest.mouseRelease(volume, left, pos=zero)
    assert volume.value() == 0
    speaker.pull()
    _check_block(player, speaker, 800, 0)
    mute.click()
    speaker.pull()
    _check_block(player, speaker, 1000, 4096)
    assert (player._generation, speaker.stops) == (generation, stops)
    _pause_mid_block(player, speaker)


@pytest.mark.parametrize("width", [320, 360])
def test_narrow_session_playback_keeps_minimum_seek_width(qapp, recorded_panel, width):
    panel, player, _ = recorded_panel
    panel.window().set_panel_width(width)
    panel.canvas.scroll_by(420)
    qapp.processEvents()
    assert panel.width() == width
    assert player.timeline.width() >= 104
    assert player.speed.geometry().top() > player.timeline.geometry().bottom()
    assert player.mute.width() >= player.mute.sizeHint().width()
    assert player.volume.width() >= player.volume.sizeHint().width()
    controls = (
        player.previous_caption,
        player.play,
        player.next_caption,
        panel.live,
        player.elapsed,
        player.timeline,
        player.duration_label,
        player.speed,
        player.mute,
        player.volume,
    )
    # A pending layout request can clear the layout's cached geometry.
    content = player.contentsRect().marginsRemoved(player.layout().contentsMargins())
    assert content.isValid()
    for widget in controls:
        assert widget.isVisible() and widget.parentWidget() is player
        assert widget.width() > 0 and widget.height() > 0
        assert player.rect().contains(widget.geometry()), widget.objectName()
        assert content.contains(widget.geometry()), widget.objectName()
    for first, second in combinations(controls, 2):
        assert not first.geometry().intersects(second.geometry())
    for widget in (player.volume, player.speed, player.mute):
        assert widget.isEnabled() and widget.focusPolicy() != Qt.FocusPolicy.NoFocus
    slider = player.volume
    left = Qt.MouseButton.LeftButton
    QTest.mouseClick(slider, left)
    assert 45 <= slider.value() <= 55
    QTest.mousePress(slider, left)
    destination = QPoint(slider.width() // 4, slider.height() // 2)
    QTest.mouseMove(slider, destination)
    assert 0 < slider.sliderPosition() < 35
    QTest.mouseRelease(slider, left, pos=destination)
    assert 0 < slider.value() < 35
    before = slider.value()
    wheel(slider, 1)
    assert slider.value() > before
