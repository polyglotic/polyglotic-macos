"""Tests for Track 1: player speech/silence activity map, saved markers, and smart 750
ms navigation."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import MemorySettingsStore, chinese_tools
from tests.ui_next.history_seed import history_archive

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.transcript_player import (
    SMART_BACK_THRESHOLD_MS,
    RecordedSession,
    Stretch,
    adjacent_caption_start,
    caption_activity_segments,
)
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.session_timeline import caption_density
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.placement import Rect


class _SpySpeaker:
    def __init__(self) -> None:
        self.load: LocalPlayback | None = None
        self.said: list[str] = []

    def voices(self) -> tuple[Voice, ...]:
        return (Voice("v1", "English", "en"),)

    def say(
        self,
        text: str,
        voice: Voice,
        rate: float,
        sounding: Sounding,
        ended: Ended,
    ) -> None:
        self.said.append(text)
        ended(True)

    def play_clip(
        self,
        load: LocalPlayback,
        sounding: Sounding,
        ended: Ended,
        fallback: tuple[str, Voice] | None = None,
    ) -> None:
        self.load = load

    def stop(self) -> None:
        pass


def _recorded_audio(
    stretches: tuple[tuple[int, int], ...] = ((0, 30_000),), rate: int = 8_000
) -> RecordedSession:
    parts = []
    for start_ms, end_ms in stretches:
        frames = round((end_ms - start_ms) * rate / 1000)
        pcm = np.zeros(frames, dtype=np.float32)

        def _read(offset: int, count: int, buf: np.ndarray = pcm) -> np.ndarray:
            return buf[offset : offset + count]

        parts.append(Stretch("system", float(start_ms), rate, frames, _read))
    return RecordedSession(tuple(parts), rate, has_history_timing=True)


def _seed_session() -> tuple[SqliteHistory, SessionHeader]:
    start = datetime(2026, 12, 12, 9, 33, tzinfo=UTC)
    archive = history_archive()
    header = SessionHeader(
        "s1",
        start.isoformat(),
        (start + timedelta(minutes=2)).isoformat(),
        "video",
        "Video Player",
        "zh, en",
        "Demo session",
        "",
        True,
    )
    rows = [
        (1, "First line", "First trans", 1_000, 4_000),
        (2, "Second line", "Second trans", 10_000, 14_000),
        (3, "Third line", "Third trans", 22_000, 26_000),
    ]
    archive.add_lines(
        header,
        [
            SessionLine(
                "s1",
                number,
                (start + timedelta(seconds=number)).isoformat(),
                original,
                translation,
                spoken_language="zh",
                start_ms=s_ms,
                end_ms=e_ms,
            )
            for number, original, translation, s_ms, e_ms in rows
        ],
    )
    return archive, header


@contextmanager
def _docked_panel_with_recording(
    qapp: QApplication,
) -> Iterator[tuple[SidePanel, SessionPlayback, SqliteHistory]]:
    start = datetime(2026, 12, 12, 9, 33, tzinfo=UTC)
    archive = history_archive()
    header = SessionHeader(
        "sess-3420",
        start.isoformat(),
        (start + timedelta(minutes=1)).isoformat(),
        "video",
        "Video Player",
        "en",
        "Live demo",
        "",
        True,
    )
    rows = [
        SessionLine(
            "sess-3420",
            1,
            start.isoformat(),
            "Alpha",
            "",
            spoken_language="en",
            start_ms=1_000,
            end_ms=4_000,
            source_id="video",
        ),
        SessionLine(
            "sess-3420",
            2,
            (start + timedelta(seconds=8)).isoformat(),
            "Bravo",
            "",
            spoken_language="en",
            start_ms=8_000,
            end_ms=12_000,
            source_id="video",
        ),
        SessionLine(
            "sess-3420",
            3,
            (start + timedelta(seconds=15)).isoformat(),
            "Charlie",
            "",
            spoken_language="en",
            start_ms=15_000,
            end_ms=18_000,
            source_id="video",
        ),
    ]
    archive.add_lines(header, rows)
    rec = _recorded_audio(((0, 20_000),))
    speaker = _SpySpeaker()
    line_speaker = LineSpeaker(speaker, lambda _lang: Voice("v1", "English", "en"))
    learner = chinese_tools()
    windows = CaptionWindows(
        MemorySettingsStore(),
        areas=lambda: [Rect(0, 0, 1920, 1040)],
        learner=learner,
    )
    windows.line_speaker = line_speaker
    source = SourceId("video")
    refs: dict[object, LineRef] = {
        CaptionId(f"c-{i}"): LineRef("sess-3420", i) for i in (1, 2, 3)
    }
    windows.line_for = lambda cid: refs.get(cid)
    windows.set_labels({source: SourceLabel("Video", "#669ce0")}, "You")
    transcripts = Transcripts(windows, MemorySettingsStore(), learner=learner)
    transcripts.line_speaker = line_speaker
    transcripts.use_live_recordings(
        archive,
        lambda sid, src: rec if sid == "sess-3420" and src == source else None,
        speaker,
        lambda *_: None,
    )
    transcripts.recording_started(source, "sess-3420")
    windows.set_captioned([("win-1", source)])
    try:
        shown = windows.windows["win-1"]
        for i, text in ((1, "Alpha"), (2, "Bravo"), (3, "Charlie")):
            upd = CaptionUpdate(
                CaptionId(f"c-{i}"),
                source,
                CaptionKind.FINISHED,
                clauses=(Clause(text, {}),),
                language=Language("en"),
            )
            windows.apply(upd)
            transcripts.apply(upd)
        shown.controls["transcript"].trigger()
        panel = transcripts.side_panels.shown[shown]
        panel.tabs["transcript"].click()
        player: SessionPlayback | None = None
        for _ in range(100):
            QTest.qWait(10)
            player = panel.findChild(SessionPlayback)
            if player is not None and player.isVisible():
                break
        assert player is not None and player.isVisible()
        yield panel, player, archive
    finally:
        line_speaker.stop()
        transcripts.close()
        windows.close()
        archive.close()


def test_adjacent_caption_start_smart_750ms_threshold() -> None:
    assert SMART_BACK_THRESHOLD_MS == 750
    ranges = ((1_000, 4_000), (10_000, 14_000), (22_000, 26_000))

    # > 750 ms past active caption start -> rewind to current caption start.
    assert adjacent_caption_start(ranges, 10_751, -1) == 10_000
    assert adjacent_caption_start(ranges, 13_500, -1) == 10_000

    # <= 750 ms from active caption start -> jump to previous caption.
    assert adjacent_caption_start(ranges, 10_750, -1) == 1_000
    assert adjacent_caption_start(ranges, 10_500, -1) == 1_000
    assert adjacent_caption_start(ranges, 10_000, -1) == 1_000

    # In silence after a caption -> jump to that preceding caption.
    assert adjacent_caption_start(ranges, 18_000, -1) == 10_000
    # In silence before the first caption -> None.
    assert adjacent_caption_start(ranges, 500, -1) is None

    # On first caption: both go to first caption start when past start.
    assert adjacent_caption_start(ranges, 2_000, -1) == 1_000
    assert adjacent_caption_start(ranges, 1_500, -1) == 1_000
    assert adjacent_caption_start(ranges, 1_000, -1) is None

    # Forward always steps to next distinct caption start.
    assert adjacent_caption_start(ranges, 0, 1) == 1_000
    assert adjacent_caption_start(ranges, 11_000, 1) == 22_000
    assert adjacent_caption_start(ranges, 22_500, 1) is None


def test_caption_activity_segments_merge_and_clip_to_recorded_ranges() -> None:
    captions = ((1_000, 3_000), (2_500, 5_000), (8_000, 12_000), (16_000, 18_000))
    recorded = ((0.0, 4_000.0), (9_000.0, 15_000.0))
    assert caption_activity_segments(captions, recorded) == (
        (1_000.0, 4_000.0),
        (9_000.0, 12_000.0),
    )


def test_caption_density_counts_overlaps_and_separate_captions_per_bucket() -> None:
    spans = ((0, 100), (200, 300), (200, 250), (220, 250), (310, 320), (350, 370))
    assert caption_density(spans, 400, 4) == (1, 0, 3, 2)
    assert caption_density((), 400, 4) == (0, 0, 0, 0)


def test_caption_density_clamps_and_keeps_exact_boundaries_half_open() -> None:
    spans = ((-50, 100), (100, 100), (150, 120), (299.5, 600), (400, 500))
    assert caption_density(spans, 400, 4) == (1, 0, 1, 1)
    assert caption_density(spans, 0, 2) == (0, 0)
    assert caption_density(spans, 400, 0) == ()


def test_history_session_page_smart_left_right_and_buttons(qapp: QApplication) -> None:
    archive, header = _seed_session()
    learner = chinese_tools()
    vocab = learner.vocabulary

    def save(text: str, line: int) -> None:
        vocab.save_sentence(
            [SentencePart(text)], text, "", session_id=header.id, line_number=line
        )

    save("Second line", 2)
    speaker = _SpySpeaker()
    playback = SessionPlayback(_recorded_audio(), speaker, lambda *_: None)
    page = SessionPage(
        archive,
        header,
        playback=playback,
        learner=learner,
        saved_sentences=vocab.sentences_saved_in(header.id),
        saved_sentences_for=vocab.sentences_saved_in,
    )
    try:
        page.resize(960, 640)
        page.show()
        qapp.processEvents()

        # Saved marker from line 2 (10_000 ms) propagated to timeline.
        assert playback.timeline._saved_markers == (10_000,)
        assert playback.timeline._caption_activity == (
            (1_000.0, 4_000.0),
            (10_000.0, 14_000.0),
            (22_000.0, 26_000.0),
        )

        # Unmodified Key_Right from page jumps to caption 1 (1_000), then caption 2 (10_000).
        page.transcript.setFocus()
        qapp.processEvents()
        QTest.keyClick(page.transcript, Qt.Key.Key_Right)
        assert playback.timeline.value() == 1_000
        QTest.keyClick(page.transcript, Qt.Key.Key_Right)
        assert playback.timeline.value() == 10_000

        # Also works when timeline itself has focus.
        playback.timeline.setFocus()
        qapp.processEvents()
        QTest.keyClick(playback.timeline, Qt.Key.Key_Right)
        assert playback.timeline.value() == 22_000
        QTest.keyClick(playback.timeline, Qt.Key.Key_Left)
        assert playback.timeline.value() == 10_000

        # Smart 750 ms back threshold via Left key and |< button:
        playback.timeline.setValue(11_200)
        assert playback.timeline.value() == 11_200
        QTest.keyClick(playback.timeline, Qt.Key.Key_Left)
        assert playback.timeline.value() == 10_000  # rewound to start of caption 2

        playback.timeline.setValue(10_600)
        QTest.mouseClick(playback.previous_caption, Qt.MouseButton.LeftButton)
        assert playback.timeline.value() == 1_000  # <= 750 ms -> stepped to caption 1

        # Typing inputs keep Key_Left / Key_Right for editing.
        page.find_box.show()
        page.find_box.setText("abc")
        page.find_box.setFocus()
        page.find_box.setCursorPosition(3)
        qapp.processEvents()
        QTest.keyClick(page.find_box, Qt.Key.Key_Left)
        assert playback.timeline.value() == 1_000
        assert page.find_box.cursorPosition() == 2

        # Speed QComboBox also keeps Key_Right if focused.
        playback.speed.setFocus()
        qapp.processEvents()
        QTest.keyClick(playback.speed, Qt.Key.Key_Right)
        assert playback.timeline.value() == 1_000

        save("Third line", 3)
        assert playback.timeline._saved_markers == (10_000, 22_000)
    finally:
        page.close()
        archive.close()


def test_side_panel_smart_left_right_and_saved_markers(qapp: QApplication) -> None:
    with _docked_panel_with_recording(qapp) as (panel, player, _archive):
        assert player.timeline._caption_activity == (
            (1_000.0, 4_000.0),
            (8_000.0, 12_000.0),
            (15_000.0, 18_000.0),
        )
        assert player.timeline._saved_markers == ()

        # Focus canvas: Key_Right steps Alpha (1_000) -> Bravo (8_000).
        panel.canvas.setFocus()
        qapp.processEvents()
        QTest.keyClick(panel.canvas, Qt.Key.Key_Right)
        assert player.timeline.value() == 1_000
        QTest.keyClick(panel.canvas, Qt.Key.Key_Right)
        assert player.timeline.value() == 8_000

        # Smart 750 ms rule from timeline focus & panel focus.
        player.timeline.setValue(9_100)
        player.timeline.setFocus()
        qapp.processEvents()
        QTest.keyClick(player.timeline, Qt.Key.Key_Left)
        assert player.timeline.value() == 8_000

        player.timeline.setValue(8_400)
        QTest.keyClick(player.timeline, Qt.Key.Key_Left)
        assert player.timeline.value() == 1_000

        # Search bar keeps Left/Right cursor navigation.
        panel.search.setText("Bravo")
        panel.search.setFocus()
        panel.search.setCursorPosition(5)
        qapp.processEvents()
        QTest.keyClick(panel.search, Qt.Key.Key_Left)
        assert player.timeline.value() == 1_000
        assert panel.search.cursorPosition() == 4
        panel.search.clear()
        qapp.processEvents()

        # Bookmarking a line updates saved markers on SidePanel timeline.
        target_line = panel.model.lines[1]
        assert panel.canvas._actions.toggle_sentence_save(target_line.key)
        panel.refresh()
        assert 8_000 in player.timeline._saved_markers


@pytest.mark.parametrize("mode", ["app_light", "app_dark", "glass_light", "glass_dark"])
def test_timeline_renders_activity_gaps_and_saved_markers_across_themes(
    qapp: QApplication, mode: str
) -> None:
    previous_theme = style.current()
    if mode.endswith("dark"):
        style.use(style.Theme())
    else:
        style.use(
            style.Theme(
                tokens={
                    "BG": "#f5f7fa",
                    "SURFACE_3": "#d9dee8",
                    "ACCENT": "#2563eb",
                    "TEXT_FAINT": "#6b7280",
                },
                dark=False,
            )
        )

    speaker = _SpySpeaker()
    audio = _recorded_audio(((0, 8_000), (12_000, 20_000)))
    player = SessionPlayback(audio, speaker, lambda *_: None)
    try:
        if mode.startswith("glass_"):
            look = (
                CaptionLook(
                    background="#f2f4f8", original="#141820", translation="#404756"
                )
                if mode == "glass_light"
                else CaptionLook(
                    background="#141820", original="#f5f7fa", translation="#9ea7b8"
                )
            )
            from polyglotic_desktop.ui_next.panel_glass import apply_player_surface

            player.use_panel_transport()
            apply_player_surface(player, look, docked=True)
        player.set_caption_ranges(((1_000, 5_000), (14_000, 18_000)))
        player.set_saved_positions((14_000,))
        player.timeline.setValue(3_000)
        player.resize(780, 72)
        player.show()
        qapp.processEvents()

        img: QImage = player.timeline.grab().toImage()
        assert img.width() >= 100 and img.height() >= 12
        # Verify painted timeline differs across speech (x ~ 15%), silence, and saved marker.
        left, right = player.timeline._track()
        span = max(1, right - left)
        cy = player.timeline._handle_rect(player.timeline.sliderPosition()).center().y()

        def bar_x(ms: int) -> int:
            return left + 3 * round(span * ms / 20_000 / 3)

        def logical_pixel(image: QImage, lx: int, ly: int) -> QColor:
            dpr = image.devicePixelRatio()
            px = min(image.width() - 1, max(0, int((lx + 0.5) * dpr)))
            py = min(image.height() - 1, max(0, int((ly + 0.5) * dpr)))
            return image.pixelColor(px, py)

        speech_px = logical_pixel(img, bar_x(2_000), cy)
        silence_px = logical_pixel(img, bar_x(6_500), cy)
        marker_x = round(left + span * 14_000 / 20_000)
        marker_y = max(1, cy - 7) + 2
        marker_px = logical_pixel(img, marker_x, marker_y)
        bg_px = logical_pixel(img, marker_x, 0)
        assert isinstance(speech_px, QColor)
        assert speech_px.rgba() != silence_px.rgba()
        assert marker_px.rgba() != bg_px.rgba()

        player.set_caption_ranges(
            ((1_000, 5_000), (9_000, 18_000), (14_000, 18_000), (14_000, 18_000))
        )
        player.set_saved_positions((15_000,))
        player.timeline.setValue(500)
        timeline = player.timeline
        image = QImage(timeline.size(), QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.transparent)
        timeline.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)
        y = timeline._handle_rect(500).center().y()
        sparse, dense = bar_x(3_000), bar_x(16_000)
        assert (
            0
            < image.pixelColor(sparse, y + 2).alpha()
            < image.pixelColor(dense, y + 2).alpha()
        )
        assert image.pixelColor(sparse, y + 3).alpha() == 0
        assert image.pixelColor(dense, y + 4).alpha() > 0
        assert image.pixelColor(dense + 1, y + 4) == image.pixelColor(dense, y + 4)
        assert image.pixelColor(dense + 2, y + 4).alpha() == 0
        for ms in (6_500, 10_000):
            assert image.pixelColor(bar_x(ms), y + 2).alpha() == 0
        assert image.pixelColor(bar_x(6_500), y).alpha() > 0
        tick = round(left + span * 0.75)
        gold = QColor("#d97706" if mode.endswith("light") else "#fbbf24")
        assert all(image.pixelColor(tick, row) == gold for row in range(y - 5, y - 1))
        assert image.pixelColor(tick - 1, y - 3) != gold
        assert image.pixelColor(tick + 2, y - 3) != gold

        timeline.setSliderPosition(19_000)
        unplayed = image.pixelColor(dense, y + 2)
        image.fill(Qt.GlobalColor.transparent)
        timeline.render(image, renderFlags=QWidget.RenderFlag.DrawChildren)
        played = image.pixelColor(dense, y + 2)
        assert played.alpha() == unplayed.alpha() and played != unplayed
        assert image.pixelColor(tick, y - 3) == gold

        retina = QImage(timeline.size() * 2, QImage.Format.Format_ARGB32)
        retina.setDevicePixelRatio(2.0)
        retina.fill(Qt.GlobalColor.transparent)
        timeline.render(retina, renderFlags=QWidget.RenderFlag.DrawChildren)
        assert logical_pixel(retina, sparse, y + 2).alpha() > 0
        assert logical_pixel(retina, bar_x(6_500), y + 2).alpha() == 0
        assert logical_pixel(retina, tick, y - 3) == gold
    finally:
        player.close()
        style.use(previous_theme)
