"""Tests for the 2970 History session page redesign."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from PySide6.QtCore import QByteArray, QPoint, Qt, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel, QPushButton

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.transcript_player import (
    SKIP_SILENCE_AFTER_SECONDS,
    SKIP_SILENCE_LEAD_IN_SECONDS,
    RecordedSession,
    Stretch,
    TranscriptPlayer,
    adjacent_caption_start,
    silence_skips,
)
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.history_groups import GroupTranscript
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.session_review_panel import (
    REVIEW_COLUMN_MIN_WIDTH,
    formatted_audio_size,
)


class _SpySpeaker:
    def __init__(self) -> None:
        self.load: LocalPlayback | None = None
        self.sounding: Sounding | None = None
        self.ended: Ended | None = None
        self.said: list[str] = []
        self.stops = 0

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
        self.load, self.sounding, self.ended = load, sounding, ended

    def stop(self) -> None:
        self.stops += 1


def _audio_with_silence(
    duration_ms: int = 30_000, rate: int = 8_000
) -> RecordedSession:
    frames = round(duration_ms * rate / 1000)
    # Encode timestamp linearly in sample amplitude so reads verify exact clock jumps.
    pcm = np.linspace(0.0, 1.0, frames, dtype=np.float32)
    stretch = Stretch(
        "system",
        0.0,
        rate,
        frames,
        lambda offset, count: pcm[offset : offset + count],
    )
    return RecordedSession(
        (stretch,), rate, has_history_timing=True, encoded_bytes=4_600_000
    )


def _seed_session(
    tmp_path: Path,
    *,
    lines: list[tuple[int, str, str, int | None, int | None]] | None = None,
    notes: str = "Review the vocabulary after class.",
    key_words: str = "greeting, market",
) -> tuple[SqliteHistory, SessionHeader]:
    start = datetime(2026, 12, 12, 9, 33, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=start
    )
    header = SessionHeader(
        "s1",
        start.isoformat(),
        (start + timedelta(minutes=34)).isoformat(),
        "video",
        "Video Player",
        "zh, en",
        "Everything the PC plays 23",
        notes,
        True,
        key_words,
    )
    rows = lines or [
        (1, "你好，今天怎么样？", "Hello, how are you today?", 1_000, 3_000),
        (2, "我们去图书馆看书吧。", "Let's go read at the library.", 15_000, 18_000),
        (3, "下午三点见。", "See you at three this afternoon.", 25_000, 27_000),
    ]
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                number,
                (start + timedelta(milliseconds=start_ms or number * 1000)).isoformat(),
                original,
                translation,
                spoken_language="zh",
                start_ms=start_ms,
                end_ms=end_ms,
            )
            for number, original, translation, start_ms, end_ms in rows
        ],
    )
    return archive, header


def test_player_is_hidden_without_audio_and_line_play_reads_aloud(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive, header = _seed_session(tmp_path)
    speaker = _SpySpeaker()
    line_speaker = LineSpeaker(
        speaker, lambda lang: Voice(f"v-{lang}", lang.upper(), lang)
    )
    page = SessionPage(archive, header, line_speaker=line_speaker)
    try:
        page.resize(960, 640)
        page.show()
        qapp.processEvents()

        assert page.playback is None
        assert page._player_host.isHidden()
        assert page.transcript.isVisible()
        assert page.transcript.recorded_listen is None

        # Without a recording, listening to a line reads it aloud via LineSpeaker.
        line = page.transcript._line_at(0)
        assert page.transcript.listen_line(line)
        assert speaker.said == ["你好，今天怎么样？"]
    finally:
        page.close()
        archive.close()


def test_clicking_a_line_time_seeks_and_player_sits_below_header(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive, header = _seed_session(tmp_path)
    speaker = _SpySpeaker()
    playback = SessionPlayback(
        _audio_with_silence(),
        speaker,
        lambda *_: None,
        delete_audio=lambda done: done(True),
    )
    page = SessionPage(archive, header, playback=playback)
    try:
        page.resize(960, 640)
        page.show()
        qapp.processEvents()

        assert playback.isVisible()
        # Player sits directly below header and above transcript body.
        assert (
            playback.mapTo(page, QPoint()).y()
            < page.transcript.mapTo(page, QPoint()).y()
        )
        # No MiB text anywhere in the main view; size appears as MB in the overflow menu.
        for label in page.findChildren(QLabel):
            if label.isVisible():
                assert "MiB" not in label.text()
        menu = page.more_menu()
        delete_audio = next(
            a for a in menu.actions() if a.objectName() == "history.delete_audio"
        )
        assert formatted_audio_size(4_600_000) in delete_audio.text()
        assert "4.6 MB" in delete_audio.text()
        assert any(
            a.objectName() == "session_page.delete_session" for a in menu.actions()
        )

        # Clicking the timestamp on line 2 seeks playback to line 2's start_ms (15000).
        item = page.transcript.item(1)
        assert item is not None
        time_box = page.transcript.time_rect(item)
        assert not time_box.isEmpty()
        QTest.mouseClick(
            page.transcript.viewport(),
            Qt.MouseButton.LeftButton,
            pos=time_box.center(),
        )
        qapp.processEvents()
        assert playback.timeline.value() == 15_000
        assert playback.play.text() == "Pause"
    finally:
        page.close()
        archive.close()


def test_prev_next_caption_buttons_and_keys_work_while_paused(
    qapp: QApplication, tmp_path: Path
) -> None:
    # Pure navigation check across all positions.
    ranges = ((1_000, 3_000), (15_000, 18_000), (25_000, 27_000))
    assert adjacent_caption_start(ranges, 0, 1) == 1_000
    assert adjacent_caption_start(ranges, 0, -1) is None
    assert adjacent_caption_start(ranges, 1_000, 1) == 15_000
    assert adjacent_caption_start(ranges, 15_000, 1) == 25_000
    assert adjacent_caption_start(ranges, 25_000, 1) is None
    assert adjacent_caption_start(ranges, 25_000, -1) == 15_000
    assert adjacent_caption_start(ranges, 15_000, -1) == 1_000
    assert adjacent_caption_start(ranges, 20_000, -1) == 15_000

    archive, header = _seed_session(tmp_path)
    speaker = _SpySpeaker()
    playback = SessionPlayback(_audio_with_silence(), speaker, lambda *_: None)
    page = SessionPage(archive, header, playback=playback)
    try:
        page.resize(960, 640)
        page.show()
        qapp.processEvents()

        assert playback.play.text() == "Play"
        assert not playback.previous_caption.isEnabled()
        assert playback.next_caption.isEnabled()

        # Clicking Next while paused jumps to caption 1 without starting audio.
        QTest.mouseClick(playback.next_caption, Qt.MouseButton.LeftButton)
        assert playback.timeline.value() == 1_000
        assert playback.play.text() == "Play"
        assert speaker.load is None

        # Next again jumps to caption 2 (15_000).
        QTest.mouseClick(playback.next_caption, Qt.MouseButton.LeftButton)
        assert playback.timeline.value() == 15_000
        assert playback.play.text() == "Play"

        # Shortcut Ctrl+] jumps to caption 3 (25_000), Ctrl+[ returns to caption 2 (15_000).
        assert page.jump_next_caption()
        assert playback.timeline.value() == 25_000
        assert not playback.next_caption.isEnabled()
        assert page.jump_previous_caption()
        assert playback.timeline.value() == 15_000
        assert playback.play.text() == "Play"
    finally:
        page.close()
        archive.close()


def test_skip_silences_on_by_default_skips_long_gaps_with_lead_in_and_real_time(
    qapp: QApplication, tmp_path: Path
) -> None:
    ranges = ((1_000, 3_000), (15_000, 18_000), (19_500, 21_000))
    skips = silence_skips(ranges)
    # 3_000..15_000 is 12 s > SKIP_SILENCE_AFTER_SECONDS -> jumps to 15_000 - lead_in.
    # 18_000..19_500 is 1.5 s <= 2.0 s -> NOT skipped.
    expected_target = 15_000 - SKIP_SILENCE_LEAD_IN_SECONDS.value * 1000.0
    assert SKIP_SILENCE_AFTER_SECONDS.value == 2.0
    assert skips == ((3_000.0, expected_target),)

    audio = _audio_with_silence(duration_ms=22_000)
    player_skip = TranscriptPlayer(
        audio.stretches, audio.output_rate, skip_ranges=skips
    )
    player_full = TranscriptPlayer(audio.stretches, audio.output_rate)
    # Read full playback with skip vs without skip and check real-time clock progression.
    positions: list[int] = []
    chunks_skip = list(
        audio.playback(
            0, __import__("threading").Event(), positions.append, skip_ranges=skips
        )
    )
    chunks_full = list(
        audio.playback(
            0, __import__("threading").Event(), lambda _: None, skip_ranges=()
        )
    )
    assert (
        sum(len(b) for b, _ in chunks_skip) < sum(len(b) for b, _ in chunks_full) * 0.6
    )
    # Real-time clock still reaches the end of the recording (22_000 ms).
    assert positions[-1] >= 21_500
    assert player_skip.seek(5_000) == expected_target
    assert player_full.seek(5_000) == 5_000

    # UI toggle defaults to ON (RULES #58).
    archive, header = _seed_session(tmp_path)
    playback = SessionPlayback(audio, _SpySpeaker(), lambda *_: None)
    page = SessionPage(archive, header, playback=playback)
    try:
        assert playback.skip_silences.isChecked()
    finally:
        page.close()
        archive.close()


def test_responsive_review_column_and_collapsible_drawer_and_keyword_chips(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive, header = _seed_session(tmp_path)
    page = SessionPage(archive, header, review_seen=True)
    try:
        # Below REVIEW_COLUMN_MIN_WIDTH (~860 px): Transcript / Review tabs below header/player.
        page.resize(REVIEW_COLUMN_MIN_WIDTH.value - 40, 640)
        page.show()
        qapp.processEvents()
        assert page._narrow_tabs.isVisible()
        assert page.narrow_transcript_tab.isChecked()
        assert not page._saved_rail.isVisible()
        assert page.transcript.isVisible()
        assert (
            page._narrow_tabs.mapTo(page, QPoint()).y()
            < page.transcript.mapTo(page, QPoint()).y()
        )

        # Switching to the Review tab shows the full-height Review pane.
        page.narrow_review_tab.click()
        qapp.processEvents()
        assert page._saved_rail.isVisible()
        assert not page.transcript.isVisible()
        assert page._saved_rail.height() >= 200

        # Key-word chips add and remove cleanly and persist to SQLite.
        assert page.key_words.words() == ("greeting", "market")
        page.key_words.add_input.setText("library")
        page.key_words.add_button.click()
        assert page.key_words.words() == ("greeting", "market", "library")
        stored = archive.get_session(header.id)
        assert stored is not None and stored.key_words == "greeting, market, library"
        assert page.key_words.remove_word("market")
        assert page.key_words.words() == ("greeting", "library")
        stored = archive.get_session(header.id)
        assert stored is not None and stored.key_words == "greeting, library"

        # At >= REVIEW_COLUMN_MIN_WIDTH (~860 px): Review sits beside the transcript.
        page.resize(REVIEW_COLUMN_MIN_WIDTH.value + 100, 720)
        qapp.processEvents()
        assert not page._narrow_tabs.isVisible()
        assert page._saved_rail.isVisible()
        assert page.transcript.isVisible()
        assert (
            page._review_drawer.mapTo(page, QPoint()).x()
            >= page._transcript_pane.mapTo(page, QPoint()).x()
            + page._transcript_pane.width()
            - 2
        )
    finally:
        page.close()
        archive.close()


def test_nothing_clips_at_200_percent_text_size_geometry_check(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Geometry check: at 200 % Windows text scale, controls and review rows do not clip."""
    previous_scale = style.windows_text_scale()
    previous_app = style.app_text_size()
    style.use_text_scale(2.0)
    style.use_app_text_size("smaller")
    archive, header = _seed_session(
        tmp_path,
        notes="A long note explaining every idiom heard during this lesson.",
        key_words="greeting, library, afternoon",
    )
    second_header = SessionHeader(
        "s2",
        header.started_at,
        header.ended_at,
        "microphone",
        "You",
        "zh",
        header.title,
        "",
        True,
    )
    archive.add_lines(
        second_header,
        [
            SessionLine(
                "s2",
                1,
                header.started_at,
                "我也很高兴见到你。",
                "Nice to meet you too.",
                spoken_language="zh",
                start_ms=4_000,
                end_ms=6_000,
            )
        ],
    )
    group = GroupTranscript(
        archive, [header, second_header], {"s1": "Video Player", "s2": "You"}
    )
    now = datetime(2026, 12, 12, 10, 0, tzinfo=UTC)
    sentences = [
        SavedSentence(
            "sent-1",
            "我们明天下午去图书馆看书，然后一起去吃晚饭。",
            "We are going to the library tomorrow afternoon to read, then eat dinner together.",
            (),
            now,
            session_id="s1",
            line_number=1,
        )
    ]
    words = [
        SavedWord(EntryId("w1"), "图书馆", "", "túshūguǎn", "library", "", "", now),
        SavedWord(EntryId("w2"), "下午", "", "xiàwǔ", "afternoon", "", "", now),
    ]
    playback = SessionPlayback(_audio_with_silence(), _SpySpeaker(), lambda *_: None)
    page = SessionPage(
        archive,
        header,
        group=group,
        playback=playback,
        saved_sentences=sentences,
        new_words=words,
        open_saved=True,
        zone=QTimeZone(QByteArray(b"UTC")),
    )
    try:
        for width, height in ((960, 760), (1240, 800)):
            page.resize(width, height)
            page.show()
            qapp.processEvents()
            page_rect = page.rect()

            # Key header, player, and toolbar controls stay inside the window without clipping.
            for widget in (
                page.back,
                page.save_button,
                page.more_button,
                page.title,
                page.status,
                playback.previous_caption,
                playback.play,
                playback.next_caption,
                playback.timeline,
                playback.skip_silences,
                playback.speed,
                page.transcript_tab,
                page.saved_tab,
                page.find_box,
                page.links_button,
                page.transcript,
            ):
                assert widget.isVisible(), (
                    f"{widget.objectName()} should be visible at {width}x{height}"
                )
                top_left = widget.mapTo(page, QPoint(0, 0))
                assert top_left.x() >= -1 and top_left.y() >= -1
                assert top_left.x() + widget.width() <= page_rect.width() + 1
                assert top_left.y() + widget.height() <= page_rect.height() + 1
                if isinstance(widget, QPushButton) and widget.text():
                    needed = widget.fontMetrics().horizontalAdvance(widget.text())
                    assert widget.width() >= needed, (
                        f"Button {widget.text()!r} clipped at {width}x{height}: "
                        f"width={widget.width()} < text={needed}"
                    )

            # Review lists size to full wrapped row height so translations & words never clip.
            assert page.saved.count() == 1
            saved_item = page.saved.item(0)
            assert saved_item is not None
            saved_hint = saved_item.sizeHint().height()
            assert page.saved.height() >= saved_hint
            assert saved_hint >= page.saved.fontMetrics().lineSpacing() * 2

            assert page.new_words.count() == 2
            assert page.new_words.height() >= sum(
                page.new_words.item(i).sizeHint().height() for i in range(2)
            )
            # No horizontal scrollbar appears in the review scroll area.
            assert page._saved_rail.scroll_area.horizontalScrollBar().maximum() == 0
    finally:
        page.close()
        archive.close()
        style.use_text_scale(previous_scale)
        app_name = next(
            (
                k
                for k, v in style.APP_TEXT_SIZES.items()
                if abs(v - previous_app) < 0.01
            ),
            "normal",
        )
        style.use_app_text_size(app_name)
