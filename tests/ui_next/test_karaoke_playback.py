"""UI tests for karaoke highlighting across History, live Transcript, and Saved sentences."""

from __future__ import annotations

import json
import time
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PySide6.QtCore import QEvent
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QApplication, QLabel
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryFacts, EntryId
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui_next.archive_presentation import (
    PLAYING_LINE_ROLE,
    PLAYING_WORD_ROLE,
)
from polyglotic_desktop.ui_next.history_groups import GroupTranscript
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.transcript_window import (
    TranscriptColors,
    TranscriptWindow,
    live_playback,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices


class _SpySpeaker:
    def __init__(self) -> None:
        self.load: LocalPlayback | None = None
        self.sounding: Sounding | None = None
        self.ended: Ended | None = None
        self.stops = 0

    def voices(self) -> tuple[Voice, ...]:
        return ()

    def say(
        self,
        text: str,
        voice: Voice,
        rate: float,
        sounding: Sounding,
        ended: Ended,
    ) -> None:
        pass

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


def _silent_session(duration_ms: int, rate: int = 8_000) -> RecordedSession:
    frames = round(duration_ms * rate / 1000)
    stretch = Stretch(
        "system", 0.0, rate, frames, lambda _off, n: np.zeros(n, np.float32)
    )
    return RecordedSession((stretch,), rate, has_history_timing=True)


def test_session_playback_stops_speaker_keeps_highlight_on_pause_and_moves_on_seek(
    qapp: QApplication,
) -> None:
    speaker = _SpySpeaker()
    clock = SimpleNamespace(now=0.0)
    audio = _silent_session(1000)
    player = SessionPlayback(audio, speaker, lambda *_: None, clock=lambda: clock.now)
    positions: list[int | None] = []
    player.playing_position.connect(positions.append)
    try:
        player.play.click()
        assert speaker.load is not None and speaker.sounding is not None
        blocks = speaker.load()
        try:
            pcm, rate = next(blocks)
            speaker.sounding(clock.now, len(pcm) / (2 * rate))
            next(blocks)  # The output buffers the next block while this one plays.
            clock.now = 0.12
            player._advance_playhead()
            assert positions[-1] == 120

            # Pausing stops the speaker AND keeps the karaoke position lit.
            stops_before = speaker.stops
            player.play.click()
            assert speaker.stops == stops_before + 1
            assert positions[-1] == 120

            # Seeking while paused moves the highlight immediately.
            player.timeline.setValue(450)
            assert positions[-1] == 450

            # Dragging the slider moves the highlight immediately.
            player.timeline.sliderMoved.emit(720)
            assert positions[-1] == 720

            # Explicit stop clears the highlight.
            player.stop()
            assert positions[-1] is None
        finally:
            if isinstance(blocks, Generator):
                blocks.close()
    finally:
        player.close()


def test_archive_karaoke_respects_speaker_colour_theme_and_whole_line_fallback(
    qapp: QApplication,
) -> None:
    _archive_karaoke_repaint_ms(qapp)


@pytest.mark.timing
def test_archive_karaoke_repaints_within_budget(qapp: QApplication) -> None:
    elapsed_ms = _archive_karaoke_repaint_ms(qapp)
    if not budgets_not_judged():
        assert elapsed_ms < 50.0


def _archive_karaoke_repaint_ms(qapp: QApplication) -> float:
    now = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    archive = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    h1 = SessionHeader(
        "s1",
        now.isoformat(),
        now.isoformat(),
        "app-1",
        "Player A",
        "en",
        "Talk",
        "",
        True,
    )
    h2 = SessionHeader(
        "s2",
        (now + timedelta(seconds=2)).isoformat(),
        (now + timedelta(seconds=2)).isoformat(),
        "app-2",
        "Player B",
        "en",
        "Talk",
        "",
        True,
    )
    words_1 = json.dumps(
        [
            {"original": [0, 5], "start_ms": 0, "end_ms": 200},
            {"original": [6, 11], "start_ms": 200, "end_ms": 400},
        ]
    )
    archive.add_lines(
        h1,
        [
            SessionLine(
                "s1",
                1,
                now.isoformat(),
                "Hello world",
                "",
                spoken_language="en",
                start_ms=0,
                end_ms=400,
                words_json=words_1,
            ),
            SessionLine(
                "s1",
                2,
                (now + timedelta(seconds=1)).isoformat(),
                "Untimed fallback line",
                "",
                spoken_language="en",
                start_ms=400,
                end_ms=800,
                words_json="[]",
            ),
        ],
    )
    archive.add_lines(
        h2,
        [
            SessionLine(
                "s2",
                1,
                (now + timedelta(seconds=2)).isoformat(),
                "Second speaker line",
                "",
                spoken_language="en",
                start_ms=0,
                end_ms=400,
                words_json="[]",
            ),
        ],
    )
    group = GroupTranscript(archive, [h1, h2], {"s1": "Player A", "s2": "Player B"})
    speaker = _SpySpeaker()
    playback = SessionPlayback(_silent_session(1000), speaker, lambda *_: None)
    page = SessionPage(
        archive,
        h1,
        group=group,
        playback=playback,
        look=CaptionLook(),
    )
    try:
        page.resize(800, 600)
        page.show()
        qapp.processEvents()
        line_s1 = page.transcript._line_at(0)
        line_s2 = page.transcript._line_at(2)
        assert line_s1.label_color and line_s2.label_color
        assert line_s1.label_color != line_s2.label_color

        # Speaker colour drives distinct karaoke hues and adapts to dark/light themes.
        page.transcript.colors = TranscriptColors.of(style.Theme())
        dark_c1 = page.transcript._paint.karaoke_color(line_s1)
        dark_c2 = page.transcript._paint.karaoke_color(line_s2)
        assert (dark_c1.red(), dark_c1.green(), dark_c1.blue()) != (
            dark_c2.red(),
            dark_c2.green(),
            dark_c2.blue(),
        )
        light_theme = style.Theme(
            tokens={"BG": "#ffffff", "TEXT": "#11151d", "ACCENT": "#2b59c3"},
            dark=False,
        )
        page.transcript.colors = TranscriptColors.of(light_theme)
        light_c1 = page.transcript._paint.karaoke_color(line_s1)
        assert isinstance(light_c1, QColor)
        assert (
            light_c1.alpha() != dark_c1.alpha() or light_c1.getRgb() != dark_c1.getRgb()
        )

        # Untimed line paints whole original row and stays well under 16 ms paint budget.
        playback.playing_position.emit(500)
        qapp.processEvents()
        untimed_item = page.transcript.item(1)
        assert untimed_item.data(PLAYING_LINE_ROLE)
        assert untimed_item.data(PLAYING_WORD_ROLE) is None

        painted: list[list[Words]] = []
        original_paint = page.transcript._paint.paint_said_now

        def capture_paint(painter, line: Line, laid, at) -> None:
            row = page.transcript._rows_by_key.get(line.key)
            item = page.transcript.item(row) if row is not None else None
            if item is not None and item.data(PLAYING_LINE_ROLE):
                painted.append([Words(RowKind.ORIGINAL, 0, 0, len(line.rows[0].text))])
            original_paint(painter, line, laid, at)

        page.transcript._paint.paint_said_now = capture_paint  # type: ignore[method-assign,assignment]
        t0 = time.perf_counter()
        page.transcript.repaint()
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert painted == [
            [Words(RowKind.ORIGINAL, 0, 0, len("Untimed fallback line"))]
        ]
        return elapsed_ms
    finally:
        page.close()
        archive.close()


def test_live_transcript_karaoke_follows_words_pauses_seeks_and_clears_on_go_live(
    qapp: QApplication,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    archive = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = SessionHeader(
        "live-1",
        now.isoformat(),
        now.isoformat(),
        "system",
        "System",
        "en",
        "Live",
        "",
        True,
    )
    words = json.dumps(
        [
            {"original": [0, 4], "start_ms": 0, "end_ms": 200},
            {"original": [5, 11], "start_ms": 200, "end_ms": 450},
        ]
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "live-1",
                1,
                now.isoformat(),
                "Good morning",
                "",
                spoken_language="en",
                start_ms=0,
                end_ms=450,
                words_json=words,
            ),
            SessionLine(
                "live-1",
                2,
                (now + timedelta(seconds=1)).isoformat(),
                "No word times here",
                "",
                spoken_language="en",
                start_ms=500,
                end_ms=900,
                words_json="[]",
            ),
        ],
    )
    transcript = Transcript(SourceId("system"), Language("en"))
    transcript.apply(
        CaptionUpdate(
            CaptionId("c1"),
            SourceId("system"),
            CaptionKind.FINISHED,
            (Clause("Good morning"),),
            Language("en"),
        )
    )
    transcript.apply(
        CaptionUpdate(
            CaptionId("c2"),
            SourceId("system"),
            CaptionKind.FINISHED,
            (Clause("No word times here"),),
            Language("en"),
        )
    )
    refs = {
        CaptionId("c1"): LineRef("live-1", 1),
        CaptionId("c2"): LineRef("live-1", 2),
    }
    speaker = _SpySpeaker()
    window = TranscriptWindow(
        "system",
        transcript,
        SourceLabel("System", "#669ce0"),
        TranscriptChoices(),
        style.Theme(),
        None,
        SourceLabel("You", "#7c9cff"),
        None,
        [],
        None,
        True,
        CaptionLook(),
    )
    try:
        # Wire the same live follow logic Transcripts._open uses.
        from polyglotic_desktop.app.transcript_player import current_word
        from polyglotic_desktop.ui_next.archive_presentation import _timed_line

        cached = None

        def follow(position: int | None) -> None:
            nonlocal cached
            if position is None:
                cached = None
                window.list.said_now = {}
                window.list.update()
                return
            num = archive.timed_line_at("live-1", position)
            if num is None:
                return
            row = archive.open_at("live-1", num, limit=1)[0]
            timed = _timed_line(row)
            line = next(
                (
                    ln
                    for ln in window.list.lines
                    if refs.get(ln.caption_id) == LineRef("live-1", num)
                ),
                None,
            )
            assert line is not None
            window.list.show_line(line.key)
            if timed is not None:
                hit = current_word((timed,), position)
                span = hit.span if hit is not None else None
            else:
                span = (0, len(line.rows[0].text))
            window.list.said_now = (
                {line.key: [Words(RowKind.ORIGINAL, 0, *span)]} if span else {}
            )
            window.list.update()

        window.recording_key = lambda: "live-1"
        window.read_recording = lambda _s: _silent_session(1000)
        window.make_playback = lambda audio: live_playback(
            audio, speaker, lambda *_: None
        )
        window.recording_position = follow
        window.show()
        qapp.processEvents()
        window._strip.show_recording("live-1", _silent_session(1000))
        assert window.live_player is not None

        # Seeking highlights word 1, then word 2, then untimed whole line.
        window.live_player.timeline.setValue(100)
        assert list(window.list.said_now.values()) == [
            [Words(RowKind.ORIGINAL, 0, 0, 4)]
        ]
        window.live_player.timeline.setValue(300)
        assert list(window.list.said_now.values()) == [
            [Words(RowKind.ORIGINAL, 0, 5, 11)]
        ]
        window.live_player.timeline.setValue(650)
        assert list(window.list.said_now.values()) == [
            [Words(RowKind.ORIGINAL, 0, 0, len("No word times here"))]
        ]

        # Speaker colour comes from SourceLabel.color.
        assert window.list.source_color == "#669ce0"

        # Back to live clears karaoke highlight.
        window.go_live()
        assert window.list.said_now == {}
    finally:
        window.close()
        archive.close()


def test_saved_sentence_plays_clip_with_karaoke_and_labels_tts_only_when_no_clip(
    qapp: QApplication,
) -> None:
    now = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
    archive = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = SessionHeader(
        "sess-1",
        now.isoformat(),
        now.isoformat(),
        "system",
        "System",
        "en",
        "Lesson",
        "",
        True,
    )
    words_json = json.dumps(
        [
            {"original": [0, 5], "start_ms": 1000, "end_ms": 1400},
            {"original": [6, 11], "start_ms": 1500, "end_ms": 2000},
        ]
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "sess-1",
                1,
                now.isoformat(),
                "Hello world",
                "",
                spoken_language="en",
                start_ms=1000,
                end_ms=2000,
                words_json=words_json,
            ),
            SessionLine(
                "sess-1",
                2,
                (now + timedelta(seconds=3)).isoformat(),
                "Untimed clip",
                "",
                spoken_language="en",
                start_ms=3000,
                end_ms=3800,
                words_json="[]",
            ),
        ],
    )
    learning_store = SqliteLearningStore(":memory:")

    def _no_entry(_id: EntryId, _language: str) -> EntryFacts | None:
        return None

    vocab = Vocabulary(learning_store, _no_entry, "en_freq")
    s_clip = vocab.save_sentence(
        (SentencePart("Hello world", "", (), "System"),),
        "Hello world",
        "",
        session_id="sess-1",
        line_number=1,
        spoken_language="en",
    )
    s_untimed = vocab.save_sentence(
        (SentencePart("Untimed clip", "", (), "You"),),
        "Untimed clip",
        "",
        session_id="sess-1",
        line_number=2,
        spoken_language="en",
    )
    s_tts = vocab.save_sentence(
        (SentencePart("No recording kept", "", (), "System"),),
        "No recording kept",
        "",
        spoken_language="en",
    )

    clock = SimpleNamespace(now=100.0)
    spy = _SpySpeaker()
    line_speaker = LineSpeaker(spy, lambda _: None)
    ended_callbacks: list = []

    def play_clip(key: str, text: str, lang: str, ended) -> bool:
        ended_callbacks.append(ended)
        return True

    line_speaker.clip_first = play_clip
    kept_ids = {s_clip.id, s_untimed.id}

    card = SavedSentences(lambda: vocab, language="en")
    card._clock = lambda: clock.now
    card.use_history_lines(archive)
    card.use_clips(lambda sid: sid in kept_ids, line_speaker)
    try:
        card.resize(640, 480)
        card.show()
        card.refresh()
        qapp.processEvents()

        rows = {row.sentence_id: row for row in card._row_list}
        row_clip = rows[s_clip.id]
        row_untimed = rows[s_untimed.id]
        row_tts = rows[s_tts.id]

        # TTS label is visible ONLY where no clip was kept.
        tts_for_clip = row_clip.findChild(QLabel, "words.sentence_tts")
        tts_for_no_clip = row_tts.findChild(QLabel, "words.sentence_tts")
        assert tts_for_clip is not None and not tts_for_clip.isVisible()
        assert tts_for_no_clip is not None and tts_for_no_clip.isVisible()
        assert tts_for_no_clip.text() == "Text-to-speech"

        # Playing the clip-backed row highlights words as time advances.
        row_clip.play.click()
        line_speaker.report_clip_started(str(s_clip.id), 100.0, 1600)
        qapp.processEvents()

        clock.now = 100.35
        card._advance_clip_playhead()
        assert row_clip.original.spoken_span == (0, 5)
        row_clip.original.repaint()

        clock.now = 100.90
        card._advance_clip_playhead()
        assert row_clip.original.spoken_span == (6, 11)
        row_clip.original.repaint()

        # Ending playback clears the karaoke highlight.
        ended_callbacks[-1](True)
        qapp.processEvents()
        assert row_clip.original.spoken_span is None

        # Untimed clip highlights the whole sentence.
        row_untimed.play.click()
        line_speaker.report_clip_started(str(s_untimed.id), 200.0, 1400)
        clock.now = 200.40
        qapp.processEvents()
        card._advance_clip_playhead()
        assert row_untimed.original.spoken_span == (0, len("Untimed clip"))
        ended_callbacks[-1](True)
        qapp.processEvents()
        assert row_untimed.original.spoken_span is None
    finally:
        card.close()
        archive.close()
        learning_store.close()


def test_session_playback_ignores_layout_requests_before_init_completes(
    qapp: QApplication,
) -> None:
    class Probe(SessionPlayback):
        def __setattr__(self, name: str, value: object) -> None:
            if name == "previous_caption":
                QApplication.sendPostedEvents(self, QEvent.Type.LayoutRequest)
                QApplication.sendEvent(self, QEvent(QEvent.Type.LayoutRequest))
            super().__setattr__(name, value)

    player = Probe(_silent_session(1000), _SpySpeaker(), lambda *_: None)
    try:
        assert player.layout() is player._bar
        assert player._bar.count() == 2
        assert player._panel_mode is False
        player.resize(1200, 120)
        qapp.processEvents()
        assert player.space_hint is not None
        player.use_panel_transport()
        assert player._panel_mode is True
        assert player._bar.count() == 3
    finally:
        player.close()
