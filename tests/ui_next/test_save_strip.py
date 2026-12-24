"""Saving and editing across captions, including translations and owned clips."""

from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from tests.ui_next.history_memory_clips import memory_clips  # noqa: F401 - shared fixture
from tools.recorded_captions import MIC

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import VERSION, SqliteLearningStore
from polyglotic_desktop.core.history.retention import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SavedSentence, SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main.sentence_audio import OwnedSentenceClips
from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import LineRef, SessionHeader, SessionLine
from polyglotic_desktop.ports.learning import StoredSentence, StoredSentencePart
from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget, commit_strip_save
from polyglotic_desktop.ui_next.save_strip_hosts import (
    _open_transcript,
    open_side_panel_strip,
    session_context_lines,
)
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.card_window_defaults import VIEW_GRACE_SEC
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.save_strip import (
    SENTENCE_PAUSE_GAP_MS,
    SaveStripState,
    align_edited_words,
    build_strip_lines_from_session,
    sentence_bounds,
)
from polyglotic_desktop.ui_next.views.sentence_playback import (
    PlaybackTarget,
    RecordingSlice,
)
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.transcript import (
    Transcript,
    TranscriptEdit,
)
from polyglotic_desktop.ui_next.word_speech import WordSpeech

AT = datetime(2026, 12, 15, 4, 0, 0, tzinfo=UTC)
APP = SourceId("app")


class _FakeSpeaker:
    """In-memory Speaker/ClipSpeaker recording read-aloud and clip plays."""

    def __init__(self) -> None:
        self.spoken: list[tuple[str, str]] = []
        self.clips_played: list[int] = []

    def voices(self) -> tuple[Voice, ...]:
        return (Voice("ko-voice", "Korean", "ko"), Voice("en-voice", "English", "en"))

    def say(
        self,
        text: str,
        voice: Voice,
        rate: float,
        sounding: Sounding,
        ended: Ended,
    ) -> None:
        self.spoken.append((text, voice.language))
        sounding(0.0, 0.5)
        ended(True)

    def play_clip(
        self,
        load: LocalPlayback,
        sounding: Sounding,
        ended: Ended,
        fallback: tuple[str, Voice] | None = None,
    ) -> None:
        chunks = list(load())
        if chunks:
            total_ms = round(sum(len(pcm) / (2 * rate) for pcm, rate in chunks) * 1000)
            self.clips_played.append(total_ms)
            sounding(0.0, total_ms / 1000.0)
            ended(True)
        elif fallback is not None:
            self.say(fallback[0], fallback[1], 1.0, sounding, ended)
        else:
            ended(False)

    def stop(self) -> None:
        """Playback completes synchronously in these tests."""


class _MemoryLearning:
    """Minimal Learner wrapper backed by a real SqliteLearningStore."""

    language = "en"

    def __init__(self) -> None:
        self.store = SqliteLearningStore(":memory:")
        self.vocabulary = Vocabulary(
            self.store,
            lambda _eid, _scheme: None,
            "en-frequency",
            clock=lambda: AT,
        )
        self.every = (self,)
        self.ready = True

    def of(self, _language: str | None = None) -> _MemoryLearning:
        return self

    def learns(self, _language: str | None) -> bool:
        return True

    def is_basic(self, _language: str | None) -> bool:
        return False

    def knowledge_of(self, _language: str | None) -> None:
        return None

    def words_in(
        self, _text: str, _language: str | None = None, *, said: object = None
    ) -> tuple[()]:
        return ()

    def has_dictionary(self, _language: object = None) -> bool:
        return False

    def word_at(self, _text: str, _index: int, _language: object = None) -> object:
        return None

    def use_owned_clips(
        self, recorder: ClipRecorder, history: SqliteHistory | None
    ) -> None:
        self.vocabulary.sentence_clips = OwnedSentenceClips(
            recorder,
            lambda: history,
            lambda: (self,),  # type: ignore[arg-type, return-value]
        )

    def close(self) -> None:
        self.store.close()


def _make_caption_update(
    cid: str,
    original: str,
    translation: str,
    *,
    language: str = "en",
) -> CaptionUpdate:
    return CaptionUpdate(
        source_id=APP,
        caption_id=CaptionId(cid),
        kind=CaptionKind.FINISHED,
        clauses=(
            Clause(
                original=original,
                translations={Language("en"): translation},
            ),
        ),
        language=Language(language),
    )


def _sample_session_lines(session_id: str = "sess-1") -> list[SessionLine]:
    """Lines 2 and 3 form one sentence with a whole caption on either side."""
    return [
        SessionLine(
            session_id=session_id,
            number=1,
            at="2026-12-15T04:00:01Z",
            original="Wait, listen up.",
            translation="Wait, listen.",
            spoken_language="en",
            source_id="app",
            start_ms=0,
            end_ms=1000,
            words_json=json.dumps(
                [
                    {"original": [0, 5], "start_ms": 0, "end_ms": 300},
                    {"original": [6, 12], "start_ms": 350, "end_ms": 700},
                    {"original": [13, 16], "start_ms": 720, "end_ms": 1000},
                ]
            ),
        ),
        SessionLine(
            session_id=session_id,
            number=2,
            at="2026-12-15T04:00:02Z",
            original="Yesterday at a cafe by chance",
            translation="Yesterday at a cafe by chance",
            spoken_language="en",
            source_id="app",
            start_ms=1200,
            end_ms=2800,
            words_json=json.dumps(
                [
                    {"original": [0, 9], "start_ms": 1200, "end_ms": 1600},
                    {"original": [10, 12], "start_ms": 1650, "end_ms": 1800},
                    {"original": [13, 14], "start_ms": 1820, "end_ms": 1900},
                    {"original": [15, 19], "start_ms": 1950, "end_ms": 2300},
                    {"original": [20, 22], "start_ms": 2350, "end_ms": 2500},
                    {"original": [23, 29], "start_ms": 2520, "end_ms": 2800},
                ]
            ),
        ),
        SessionLine(
            session_id=session_id,
            number=3,
            at="2026-12-15T04:00:03Z",
            original="I ran into my ex.",
            translation="I ran into my ex.",
            spoken_language="en",
            source_id="app",
            start_ms=3000,
            end_ms=4500,
            words_json=json.dumps(
                [
                    {"original": [0, 1], "start_ms": 3000, "end_ms": 3200},
                    {"original": [2, 5], "start_ms": 3250, "end_ms": 3500},
                    {"original": [6, 10], "start_ms": 3550, "end_ms": 3850},
                    {"original": [11, 13], "start_ms": 3900, "end_ms": 4100},
                    {"original": [14, 17], "start_ms": 4150, "end_ms": 4500},
                ]
            ),
        ),
        SessionLine(
            session_id=session_id,
            number=4,
            at="2026-12-15T04:00:06Z",
            original="But he said hi first.",
            translation="But he said hi first.",
            spoken_language="en",
            source_id="app",
            start_ms=6500,
            end_ms=8000,
            words_json=json.dumps(
                [
                    {"original": [0, 3], "start_ms": 6500, "end_ms": 6700},
                    {"original": [4, 6], "start_ms": 6750, "end_ms": 6950},
                    {"original": [7, 11], "start_ms": 7000, "end_ms": 7300},
                    {"original": [12, 14], "start_ms": 7350, "end_ms": 7600},
                    {"original": [15, 21], "start_ms": 7650, "end_ms": 8000},
                ]
            ),
        ),
    ]


def _make_caption_window(
    qapp: QApplication,
    learner: _MemoryLearning,
    *,
    lines_spec: list[tuple[str, str]],
) -> CaptionWindow:
    win = CaptionWindow(
        "app",
        APP,
        WindowChoices(translate_into="en"),
        SourceLabel("Video", "#4dd0e1"),
        CaptionLook(),
        learner=learner,  # type: ignore[arg-type]
    )
    for idx, (orig, trans) in enumerate(lines_spec, start=1):
        win._into_view(_make_caption_update(f"c-{idx}", orig, trans))
    win.apply_changed(new_caption=True)
    win.resize(640, 420)
    win.show()
    qapp.processEvents()
    return win


def _session_header(sid: str) -> SessionHeader:
    return SessionHeader(
        id=sid,
        started_at=AT.isoformat(),
        ended_at=(AT + timedelta(minutes=2)).isoformat(),
        app_category="video",
        source_id="app",
        languages="en",
        title="Video",
        notes="",
        keep=True,
    )


def _live_history(sid: str, lines: list[SessionLine]) -> SqliteHistory:
    history = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = replace(
        _session_header(sid), ended_at=None, clock_origin_at=AT.isoformat()
    )
    history.add_lines(header, lines)
    return history


def _save_second_line(vocabulary: Vocabulary, session_id: str) -> SavedSentence:
    text = "Yesterday at a cafe by chance"
    return vocabulary.save_sentence(
        (SentencePart(text, text),),
        text,
        text,
        "en",
        session_id=session_id,
        line_number=2,
        spoken_language="en",
        start_line_id="2",
        start_word_index=0,
        end_line_id="2",
        end_word_index=5,
        clip_start_ms=1200,
        clip_end_ms=2800,
    )


def _show_session_page(
    qapp: QApplication,
    history: SqliteHistory,
    header: SessionHeader,
    learner: _MemoryLearning,
    saved: SavedSentence,
) -> SessionPage:
    page = SessionPage(
        history,
        header,
        saved_sentences=(saved,),
        learner=learner,  # type: ignore[arg-type]
        zone=QTimeZone(b"UTC"),
    )
    page.resize(900, 600)
    page.show()
    qapp.processEvents()
    return page


def test_01_save_on_line_2_of_split_sentence_saves_both_lines(
    qapp: QApplication,
) -> None:
    with closing(_MemoryLearning()) as learner:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[
                ("Wait, listen up.", "Wait, listen."),
                ("Yesterday at a cafe by chance", "Yesterday at a cafe"),
                ("I ran into my ex.", "I ran into my ex."),
                ("But he said hi first.", "But he said hi."),
            ],
        )
        with closing(win):
            finished = win._finished_lines()
            assert len(finished) == 4
            line2 = finished[1]
            win._set_hovered_line(line2.key)
            qapp.processEvents()

            win.line_save_button.click()
            qapp.processEvents()

            strip = win.save_strip
            assert strip is not None and strip.isVisible()
            assert win.focusWidget() is strip
            assert not strip.isModal()
            assert strip.state.caption_count == 2
            assert "Whole sentence" in strip.note_label.text()
            assert "2" in strip.note_label.text()
            assert strip.state.selected_original() == (
                "Yesterday at a cafe by chance I ran into my ex."
            )

            QTest.keyClick(strip, Qt.Key.Key_Return)
            qapp.processEvents()

            assert not strip.isVisible()
            (saved,) = learner.vocabulary.sentences
            assert saved.original == "Yesterday at a cafe by chance I ran into my ex."
            assert len(saved.parts) == 2
            assert saved.start_line_id == "c-2"
            assert saved.start_word_index == 0
            assert saved.end_line_id == "c-3"
            assert saved.end_word_index == 4


def test_01b_unpunctuated_sentence_growth_respects_tunable_pause_gap() -> None:
    # Languages without punctuation separate sentences by SENTENCE_PAUSE_GAP_MS.
    gap = SENTENCE_PAUSE_GAP_MS.value
    lines = build_strip_lines_from_session(
        [
            SessionLine("s1", 1, "", "hello world", "", start_ms=0, end_ms=1000),
            SessionLine("s1", 2, "", "this continues", "", start_ms=1300, end_ms=2200),
            SessionLine(
                "s1",
                3,
                "",
                "after long pause",
                "",
                start_ms=2200 + gap + 200,
                end_ms=2200 + gap + 1200,
            ),
        ]
    )
    a, b = sentence_bounds(lines, anchor_line_index=0)
    state = SaveStripState(lines, a, b)
    assert state.caption_count == 2
    assert state.selected_original() == "hello world this continues"


def test_02_handles_trim_start_and_end_by_words_and_extend_into_next_caption(
    qapp: QApplication,
) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    a, b = sentence_bounds(lines, anchor_line_index=1)
    state = SaveStripState(lines, a, b)
    strip = SaveStripWidget(state)
    strip.show()
    qapp.processEvents()
    try:
        # Context shows 1 caption before (line 1) and 1 caption after (line 4).
        ctx_start, ctx_end = strip.state.context_range()
        assert strip.state.words[ctx_start].line_index == 0
        assert strip.state.words[ctx_end].line_index == 3

        # Alt+Shift+Right trims the start forward by 1 word ("Yesterday" dropped).
        QTest.keyClick(
            strip,
            Qt.Key.Key_Right,
            Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.ShiftModifier,
        )
        assert strip.state.selected_original().startswith("at a cafe")

        # Shift+Left trims the end backward by 1 word ("ex." dropped).
        QTest.keyClick(strip, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
        assert strip.state.selected_original().endswith("into my")

        # Shift+Right twice extends back to "ex." then into line 4 ("But").
        QTest.keyClick(strip, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        QTest.keyClick(strip, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
        assert strip.state.selected_original().endswith("ex. But")
        assert strip.state.caption_count == 3
    finally:
        strip.close()


def test_03_plus_line_buttons_extend_both_sides(qapp: QApplication) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    a, b = sentence_bounds(lines, anchor_line_index=1)
    strip = SaveStripWidget(SaveStripState(lines, a, b))
    strip.show()
    qapp.processEvents()
    try:
        assert strip.prev_line_button.isEnabled()
        assert strip.next_line_button.isEnabled()

        strip.prev_line_button.click()
        assert strip.state.words[strip.state.start].line_index == 0
        assert not strip.prev_line_button.isEnabled()
        assert strip.state.selected_original().startswith("Wait, listen up.")

        strip.next_line_button.click()
        assert strip.state.words[strip.state.end].line_index == 3
        assert not strip.next_line_button.isEnabled()
        assert strip.state.selected_original().endswith("But he said hi first.")
        assert strip.state.caption_count == 4
    finally:
        strip.close()


@pytest.fixture
def session_audio(tmp_path: Path) -> SessionAudio:
    # Live spans are encoded into Opus files. Deleted-session cases also need
    # a private missing recording path so playback can fall back to owned FLAC.
    return SessionAudio(tmp_path / "session-audio")


def test_04_clip_start_end_equal_selected_words_times_and_owned_clip_reflects_range(
    session_audio: SessionAudio,
    clip_store: ClipStore,
) -> None:
    session_id = "sess-rec-4"
    sample_lines = _sample_session_lines(session_id)
    history = _live_history(session_id, sample_lines)

    stretch = session_audio.open(session_id, "app", "Video", start_ms=0)
    stretch.write(_sine_pcm(9.0))
    stretch.close()

    recorder = ClipRecorder(clip_store, session_audio=session_audio)
    learner = _MemoryLearning()
    learner.use_owned_clips(recorder, history)
    try:
        strip_lines = build_strip_lines_from_session(sample_lines)
        # Select words "cafe by chance" on line 2 (start_ms=1950, end_ms=2800).
        line2_words = strip_lines[1].words
        state = SaveStripState(strip_lines, line2_words[3].index, line2_words[5].index)
        assert state.clip_span() == (1950, 2800)

        saved = commit_strip_save(learner.vocabulary, state.build_save_payload())
        recorder.drain()

        assert saved.clip_start_ms == 1950
        assert saved.clip_end_ms == 2800
        raw_flac = recorder.sentence_flac(saved.id)
        assert raw_flac is not None
        decoded, sr = sf.read(io.BytesIO(raw_flac), dtype="float32")
        dur_ms = round(len(decoded) / sr * 1000)
        assert abs(dur_ms - (2800 - 1950)) <= 40

        # Adjust in place to extend through "my ex." (end_ms=4500).
        state.set_end(strip_lines[2].words[-1].index)
        assert state.clip_span() == (1950, 4500)
        adj = state.build_save_payload()
        updated = learner.vocabulary.adjust_sentence(
            saved.id,
            adj.parts,
            adj.original,
            adj.translation,
            session_id=adj.session_id,
            line_number=adj.line_number,
            start_line_id=adj.start_line_id,
            start_word_index=adj.start_word_index,
            end_line_id=adj.end_line_id,
            end_word_index=adj.end_word_index,
            clip_start_ms=adj.clip_start_ms,
            clip_end_ms=adj.clip_end_ms,
            edited_text=adj.edited_text,
            captions=adj.captions,
        )
        recorder.drain()

        assert updated.id == saved.id
        assert updated.clip_start_ms == 1950
        assert updated.clip_end_ms == 4500
        raw_flac_2 = recorder.sentence_flac(saved.id)
        assert raw_flac_2 is not None
        decoded_2, sr_2 = sf.read(io.BytesIO(raw_flac_2), dtype="float32")
        dur_ms_2 = round(len(decoded_2) / sr_2 * 1000)
        assert abs(dur_ms_2 - (4500 - 1950)) <= 40

        # Owned clip survives session audio disposal.
        session_audio.delete(session_id)
        assert recorder.has(saved.id)
    finally:
        recorder.close()
        learner.close()
        history.close()


def test_05_unrecorded_session_uses_read_aloud_of_exact_text(
    qapp: QApplication,
) -> None:
    unrecorded_lines = build_strip_lines_from_session(
        [
            SessionLine(
                "unrec-1",
                1,
                "",
                "Yesterday at a cafe",
                "Yesterday at a cafe",
                spoken_language="en",
                start_ms=None,
                end_ms=None,
            ),
            SessionLine(
                "unrec-1",
                2,
                "",
                "I met a friend.",
                "I met a friend.",
                spoken_language="en",
                start_ms=None,
                end_ms=None,
            ),
        ]
    )
    fake_speaker = _FakeSpeaker()
    line_speaker = LineSpeaker(
        fake_speaker,
        lambda lang: Voice("en-voice", "English", lang or "en"),
        pc_voice_noticed=True,
    )
    # Trim to "at a cafe I met".
    state = SaveStripState(unrecorded_lines, 1, 5)
    assert state.clip_span() is None
    assert state.selected_original() == "at a cafe I met"

    strip = SaveStripWidget(state, line_speaker=line_speaker)
    strip.show()
    qapp.processEvents()
    try:
        strip.play_button.click()
        qapp.processEvents()
        assert fake_speaker.clips_played == []
        assert fake_speaker.spoken == [("at a cafe I met", "en")]
    finally:
        strip.close()


class _TranscriptHarness(QWidget):
    def __init__(self, transcript: Transcript, learner: _MemoryLearning) -> None:
        super().__init__()
        self.transcript = transcript
        self.list = CaptionLineCanvas(
            transcript,
            learner=learner,  # type: ignore[arg-type]
            parent=self,
        )
        self.list.motion_reduced = lambda: True
        self.save_strip: SaveStripWidget | None = None
        self.recordings = None
        self.exact_translator = None
        self.collections = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.list, 1)
        self._strip_slot = layout
        self.list.editing = TranscriptEditing(
            host_widget=self,
            canvas=self.list,
            model=lambda: self.transcript,
            mount_editor=self._strip_slot.addWidget,
            reveal_saved=lambda _line: None,
            refresh=self.refresh,
        )
        self.list.on_save_strip = self.open_save_strip_for_line
        self.list.on_drag_select = self._open_drag_strip

    def refresh(self) -> None:
        self.list.changed()

    def close_save_strip(self) -> None:
        if self.save_strip is not None:
            strip = self.save_strip
            self.save_strip = None
            strip.close_strip()

    def _mount_save_strip(self, strip: SaveStripWidget) -> None:
        self.save_strip = strip
        self._strip_slot.addWidget(strip)

    def mount_editor(self, widget: QWidget) -> None:
        self._strip_slot.addWidget(widget)

    def _strip_closed(self, strip: SaveStripWidget) -> None:
        if self.save_strip is strip:
            self.save_strip = None

    def open_save_strip_for_line(self, line: Line) -> SaveStripWidget | None:
        return _open_transcript(
            self,  # type: ignore[arg-type]
            self.list,
            self.transcript,
            line.key,
            None,
            epoch_of=lambda: 0,
        )

    def _open_drag_strip(
        self, start_key: int, start_char: int, end_key: int, end_char: int
    ) -> SaveStripWidget | None:
        return _open_transcript(
            self,  # type: ignore[arg-type]
            self.list,
            self.transcript,
            None,
            (start_key, start_char, end_key, end_char),
            epoch_of=lambda: 0,
        )


def _show_transcript(
    transcript: Transcript, learner: _MemoryLearning
) -> _TranscriptHarness:
    tw = _TranscriptHarness(transcript, learner)
    tw.resize(640, 420)
    tw.show()
    return tw


def test_06_drag_select_across_two_lines_opens_strip_and_plain_click_looks_up(
    qapp: QApplication,
) -> None:
    with closing(_MemoryLearning()) as learner:
        transcript = Transcript(APP, Language("en"))
        transcript.apply(
            _make_caption_update("d-1", "Yesterday at a cafe", "Yesterday at a cafe")
        )
        last = _make_caption_update("d-2", "I met my friend.", "I met my friend.")
        transcript.apply(replace(last, kind=CaptionKind.LIVE))
        first, draft = transcript.all_lines
        assert not first.live and draft.live and transcript.kept == 1
        with closing(_show_transcript(transcript, learner)) as tw:

            def drag_across_rows() -> None:
                start = tw.list.placed[0][1].topLeft() + QPointF(80, 14)
                end = tw.list.placed[1][1].topLeft() + QPointF(80, 14)
                QTest.mousePress(
                    tw.list, Qt.MouseButton.LeftButton, pos=start.toPoint()
                )
                QTest.mouseMove(tw.list, end.toPoint())
                QTest.mouseRelease(
                    tw.list, Qt.MouseButton.LeftButton, pos=end.toPoint()
                )
                qapp.processEvents()

            qapp.processEvents()
            drag_across_rows()
            assert tw.list.hasSelectedText()
            assert tw.save_strip is None
            transcript.apply(last)
            tw.refresh()
            tw.list.repaint()
            qapp.processEvents()
            assert len(tw.list.placed) >= 2
            line1, rect1 = tw.list.placed[0]
            line2, _ = tw.list.placed[1]
            assert line2.key == draft.key and not line2.live
            # Plain click on line 1 should NOT open Save Strip.
            QTest.mouseClick(
                tw.list, Qt.MouseButton.LeftButton, pos=rect1.center().toPoint()
            )
            qapp.processEvents()
            assert tw.save_strip is None or not tw.save_strip.isVisible()

            # Drag across line 1 -> line 2 opens Save Strip with that selection.
            drag_across_rows()

            assert tw.save_strip is not None and tw.save_strip.isVisible()
            assert tw.save_strip.state.caption_count == 2
            assert (
                tw.save_strip.state.words[tw.save_strip.state.start].line_key
                == line1.key
            )
            assert (
                tw.save_strip.state.words[tw.save_strip.state.end].line_key == line2.key
            )
            assert tw.list.hasSelectedText()  # Ctrl+C copy still preserved
            strip = tw.save_strip
            transcript.apply(
                _make_caption_update("d-3", "Later.", "Later.", language="ko")
            )
            tw.refresh()
            qapp.processEvents()
            assert tw.save_strip is strip and strip.isVisible()
            QTest.mouseClick(strip.save_button, Qt.MouseButton.LeftButton)
            (saved,) = learner.vocabulary.sentences
            assert (saved.start_line_id, saved.end_line_id) == ("d-1", "d-2")
            assert len(saved.parts) == 2


def test_07_adjust_updates_in_place_with_no_duplicate(qapp: QApplication) -> None:
    session_id = "sess-adj-7"
    history = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    history.add_lines(
        replace(_session_header(session_id), ended_at=None),
        _sample_session_lines(session_id),
    )

    learner = _MemoryLearning()
    saved = _save_second_line(learner.vocabulary, session_id)
    page = SavedSentences(lambda: learner.vocabulary, language="en")
    page.history_lines = history
    page.refresh()
    page.show()
    qapp.processEvents()
    try:
        assert len(page._row_list) == 1
        row_widget = page._row_list[0]
        assert row_widget.adjust.isVisible()

        row_widget.adjust.click()
        qapp.processEvents()

        strip = page.save_strip
        assert strip is not None and strip.isVisible()
        assert strip.save_button.text() == "Save changes"

        # Extend to include next caption ("I ran into my ex.").
        strip.next_line_button.click()
        strip.save_button.click()
        qapp.processEvents()

        assert len(learner.vocabulary.sentences) == 1
        (updated,) = learner.vocabulary.sentences
        assert updated.id == saved.id
        assert updated.original == "Yesterday at a cafe by chance I ran into my ex."
        assert updated.end_line_id == "3"
        assert updated.clip_end_ms == 4500
    finally:
        page.close()
        learner.close()
        history.close()


def test_08_edit_in_strip_propagates_to_transcript_and_reverse(
    qapp: QApplication,
) -> None:
    with closing(_MemoryLearning()) as learner:
        transcript = Transcript(APP, Language("en"))
        transcript.apply(
            _make_caption_update("e-1", "Yesterday at a calf", "Yesterday at a cafe")
        )
        with closing(_show_transcript(transcript, learner)) as tw:
            qapp.processEvents()
            line1 = transcript.all_lines[0]
            tw.open_save_strip_for_line(line1)
            qapp.processEvents()

            strip = tw.save_strip
            assert strip is not None and strip.isVisible()
            strip.edit_button.click()
            qapp.processEvents()
            assert strip.edit_original is not None and strip.edit_original.isVisible()

            strip.edit_original.setText("Yesterday at a cafe")
            assert strip.edit_apply_button is not None
            strip.edit_apply_button.click()
            qapp.processEvents()

            # Propagated to transcript as line edit while heard caption stays intact!
            assert tw.list.editing is not None and tw.list.editing.has_edits()
            shown_line = transcript.lines[0]
            assert shown_line.rows[0].text == "Yesterday at a cafe"
            raw_line = transcript.all_lines[0]
            assert raw_line.rows[0].text == "Yesterday at a calf"

            # Undo reverts the edit cleanly.
            assert strip.undo_edit()
            qapp.processEvents()
            assert transcript.lines[0].rows[0].text == "Yesterday at a calf"

            # Reverse: edit via transcript model, then open strip -> strip shows edit!
            strip.close_strip()
            transcript.set_edit(
                raw_line,
                TranscriptEdit(
                    "Yesterday at a coffee shop", "Yesterday at a cafe", True
                ),
            )
            tw.refresh()
            tw.open_save_strip_for_line(transcript.lines[0])
            qapp.processEvents()
            assert tw.save_strip is not None
            assert (
                tw.save_strip.state.selected_original() == "Yesterday at a coffee shop"
            )


def test_save_strip_keeps_text_order_when_playback_times_are_reversed() -> None:
    from polyglotic_desktop.ui_next.views.karaoke import saved_sentence_timings

    text = "One, two three!"
    raw = json.dumps(
        [
            {"original": [0, 3], "start_ms": False, "end_ms": 10},
            {"original": [5, 8], "start_ms": 100, "end_ms": 200},
            {"original": [0, 3], "start_ms": 200, "end_ms": 300},
            {"original": [9, 14], "start_ms": 0, "end_ms": 100},
        ]
    )
    row = SessionLine("s", 1, AT.isoformat(), text, "", words_json=raw)
    (line,) = build_strip_lines_from_session([row])
    assert line.heard_words == (
        ("One,", 200, 300),
        ("two", 100, 200),
        ("three!", 0, 100),
    )
    played = saved_sentence_timings(
        text, words_json=raw, start_ms=0, end_ms=300, clip_duration_ms=300
    )
    assert [word.span for word in played.words] == [(9, 14), (5, 8), (0, 3)]


def test_09_added_word_gets_sensible_time_span() -> None:
    heard = (
        ("Yesterday", 1000, 1400),
        ("at", 1450, 1600),
        ("cafe", 1800, 2200),
    )
    aligned = align_edited_words(
        heard,
        ("Yesterday", "at", "a", "cafe"),
        line_start_ms=1000,
        line_end_ms=2200,
    )
    assert len(aligned) == 4
    # Unchanged words keep exact original timings.
    assert aligned[0] == ("Yesterday", 1000, 1400)
    assert aligned[1] == ("at", 1450, 1600)
    assert aligned[3] == ("cafe", 1800, 2200)
    # Added word "a" gets sensible time span between neighbours (1600..1800).
    _, added_start, added_end = aligned[2]
    assert added_start is not None and added_end is not None
    assert 1450 <= added_start < added_end <= 2200

    # Also test abutting neighbours (no gap between prev.end_ms and next.start_ms).
    abutting = (
        ("hello", 1000, 1500),
        ("world", 1500, 2000),
    )
    aligned_abut = align_edited_words(
        abutting, ("hello", "dear", "world"), line_start_ms=1000, line_end_ms=2000
    )
    _, s2, e2 = aligned_abut[1]
    assert s2 is not None and e2 is not None
    assert 1000 <= s2 < e2 <= 2000


def test_10_old_saved_sentences_load_unchanged_after_v16_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    legacy = StoredSentence(
        "legacy-1",
        "Old whole sentence.",
        "Old translation.",
        (StoredSentencePart("Old whole sentence.", "Old translation.", (), "Video"),),
        "en",
        AT,
        session_id="old-session",
        line_number=7,
        spoken_language="en",
    )
    # Build the v15 fixture in memory. Migration, reopen and secure deletion
    # below all use the same real file on ordinary storage.
    with closing(SqliteLearningStore(":memory:")) as store:
        store.save_sentence(legacy)
        db = store._db
        db.execute("DROP TABLE saved_sentence_spans")
        db.execute("PRAGMA user_version = 15")
        path.write_bytes(db.serialize())

    # A v15 sentence must survive migration even though it has no span.
    migrated = SqliteLearningStore(path)
    assert VERSION >= 16
    assert migrated.saved_sentences() == [legacy]
    loaded = migrated.saved_sentences()[0]
    assert loaded.start_line_id is None
    assert loaded.clip_start_ms is None
    assert loaded.edited_text is None

    # New sentence with span, clip times, and edited_text round-trips cleanly.
    spanned = StoredSentence(
        "span-2",
        "Fixed sentence.",
        "Translation.",
        (StoredSentencePart("Heard sentence.", "Translation.", (), "Video"),),
        "en",
        AT + timedelta(seconds=5),
        session_id="sess-2",
        line_number=2,
        spoken_language="en",
        start_line_id="2",
        start_word_index=1,
        end_line_id="3",
        end_word_index=4,
        clip_start_ms=1450,
        clip_end_ms=4200,
        edited_text="Fixed sentence.",
    )
    migrated.save_sentence(spanned)
    migrated.close()

    reopened = SqliteLearningStore(path)
    by_id = {s.id: s for s in reopened.saved_sentences()}
    assert by_id["legacy-1"] == legacy
    assert by_id["span-2"] == spanned
    reopened.delete_sentence("span-2")
    assert [s.id for s in reopened.saved_sentences()] == ["legacy-1"]
    reopened.close()

    # Check the bytes too, since the UI cannot detect residual text on disk.
    assert b"Fixed sentence." not in path.read_bytes()


def test_11_esc_cancels_with_nothing_saved(qapp: QApplication) -> None:
    with closing(_MemoryLearning()) as learner:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[("Hello there", "Hello there")],
        )
        with closing(win):
            line1 = win._finished_lines()[0]
            win._set_hovered_line(line1.key)
            qapp.processEvents()
            win.line_save_button.click()
            qapp.processEvents()

            assert win.save_strip is not None and win.save_strip.isVisible()
            QTest.keyClick(win.save_strip, Qt.Key.Key_Escape)
            qapp.processEvents()

            assert win.save_strip is None
            assert learner.vocabulary.sentences == []


def test_12_following_pauses_while_open_and_resumes_after_close(
    qapp: QApplication,
) -> None:
    with closing(_MemoryLearning()) as learner:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[
                ("First caption.", "First caption."),
                ("Second caption.", "Second caption."),
            ],
        )
        with closing(win):
            assert win.view.scroll.following is True
            line2 = win._finished_lines()[-1]
            win._set_hovered_line(line2.key)
            qapp.processEvents()

            win.line_save_button.click()
            qapp.processEvents()

            assert win.save_strip is not None and win.save_strip.isVisible()
            assert win.view.scroll.following is False
            assert win.pill.isVisible()

            QTest.keyClick(win.save_strip, Qt.Key.Key_Escape)
            qapp.processEvents()

            assert win.save_strip is None
            assert win.view.scroll.following is True


def test_13_exact_selection_translation_note_and_capability_hook(
    qapp: QApplication,
) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    # Trimmed selection (drop first word of line 2).
    state = SaveStripState(lines, lines[1].words[1].index, lines[2].words[-1].index)
    strip = SaveStripWidget(state)
    strip.show()
    qapp.processEvents()
    try:
        assert strip.translation_note_label.isVisible()
        assert "Translation of the full captions" in strip.translation_note_label.text()
    finally:
        strip.close()

    # When server advertises exact-selection translation capability:
    requested: list[tuple[str, str, str]] = []

    def fake_translator(
        text: str,
        source_lang: str,
        target_lang: str,
        done: Callable[[str | None], None],
    ) -> None:
        requested.append((text, source_lang, target_lang))
        done("at a cafe by chance I ran into my ex.")

    strip2 = SaveStripWidget(
        SaveStripState(lines, lines[1].words[1].index, lines[2].words[-1].index),
        exact_translator=fake_translator,
    )
    strip2.show()
    qapp.processEvents()
    try:
        assert len(requested) == 1
        assert requested[0][0] == "at a cafe by chance I ran into my ex."
        assert (
            strip2.translation_label.text() == "at a cafe by chance I ran into my ex."
        )
        assert not strip2.translation_note_label.isVisible()
    finally:
        strip2.close()


@contextmanager
def _caption_hosts(
    learner: _MemoryLearning,
) -> Iterator[tuple[CaptionWindows, Transcripts]]:
    area = Rect(0, 0, 1920, 1040)
    windows = CaptionWindows(None, MIC, lambda: [area], learner=learner)  # type: ignore[arg-type]
    with closing(windows):
        transcripts = Transcripts(windows, None, learner=learner)  # type: ignore[arg-type]
        with closing(transcripts):
            yield windows, transcripts


def _open_side_panel(qapp: QApplication, cap_win: CaptionWindow) -> SidePanel:
    cap_win._show_band(True)
    QTest.mouseClick(cap_win.buttons["transcript"], Qt.MouseButton.LeftButton)
    qapp.processEvents()
    host = cap_win.host or cap_win
    panel = host.findChild(SidePanel)
    assert panel is not None
    return panel


def _select_saved_tab(qapp: QApplication, panel: SidePanel) -> None:
    panel.select_tab("saved")
    panel.refresh()
    qapp.processEvents()


def test_14_side_panel_and_session_page_adjust_update_in_place(
    qapp: QApplication,
) -> None:
    with (
        closing(_MemoryLearning()) as learner,
        _caption_hosts(learner) as (windows, transcripts),
    ):
        windows.set_captioned([("app", APP)])
        u1 = _make_caption_update("sp-1", "Yesterday at a cafe", "Yesterday at a cafe")
        u2 = _make_caption_update("sp-2", "I ran into my ex.", "I ran into my ex.")
        for upd in (u1, u2):
            windows.apply(upd)
            transcripts.apply(upd)
        panel = _open_side_panel(qapp, windows.windows["app"])
        assert panel.isVisible()

        line1 = panel.model.all_lines[0]
        saved = learner.vocabulary.save_sentence(
            (SentencePart("Yesterday at a cafe", "Yesterday at a cafe"),),
            "Yesterday at a cafe",
            "Yesterday at a cafe",
            "en",
            spoken_language="en",
            start_line_id="sp-1",
            start_word_index=0,
            end_line_id="sp-1",
            end_word_index=3,
        )
        panel.canvas._saved_occurrences[saved_key(line1)] = (
            learner.vocabulary,
            saved.id,
        )
        _select_saved_tab(qapp, panel)

        adj_btn = panel.findChild(QPushButton, "side_panel.saved_card.adjust")
        assert adj_btn is not None and adj_btn.isVisible()
        adj_btn.click()
        qapp.processEvents()

        assert panel.save_strip is not None and panel.save_strip.isVisible()
        assert panel.save_strip.save_button.text() == "Save changes"
        panel.save_strip.next_line_button.click()
        panel.save_strip.save_button.click()
        qapp.processEvents()

        assert len(learner.vocabulary.sentences) == 1
        (updated,) = learner.vocabulary.sentences
        assert updated.id == saved.id
        assert updated.original == "Yesterday at a cafe I ran into my ex."

    session_id = "sess-page-adj"
    history = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = _session_header(session_id)
    history.add_lines(header, _sample_session_lines(session_id))
    sp_learner = _MemoryLearning()
    saved_sp = _save_second_line(sp_learner.vocabulary, session_id)
    page = _show_session_page(qapp, history, header, sp_learner, saved_sp)
    try:
        assert page.open_at_line(2)
        qapp.processEvents()
        assert page.adjust_line.isEnabled()
        page.adjust_line.click()
        qapp.processEvents()

        assert page.save_strip is not None and page.save_strip.isVisible()
        assert page.save_strip.save_button.text() == "Save changes"
        page.save_strip.next_line_button.click()
        page.save_strip.save_button.click()
        qapp.processEvents()

        assert len(sp_learner.vocabulary.sentences) == 1
        (updated_sp,) = sp_learner.vocabulary.sentences
        assert updated_sp.id == saved_sp.id
        assert updated_sp.original == "Yesterday at a cafe by chance I ran into my ex."
        assert updated_sp.clip_end_ms == 4500
    finally:
        page.close()
        sp_learner.close()
        history.close()


@pytest.mark.parametrize(
    "key", [Qt.Key.Key_Enter, Qt.Key.Key_Return, Qt.Key.Key_Escape]
)
def test_15_caption_window_drag_select_opens_strip_and_plain_click_keeps_lookup(
    qapp: QApplication, key: Qt.Key
) -> None:
    with closing(_MemoryLearning()) as learner:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[
                ("Yesterday at a cafe", "At a cafe yesterday"),
                ("I ran into my ex.", "I ran into my ex."),
            ],
        )
        with closing(win):
            win.canvas.repaint()
            qapp.processEvents()
            assert len(win.canvas.placed) >= 2
            line1, _, _ = win.canvas.placed[0]
            line2, _, _ = win.canvas.placed[1]

            # Plain click on line 1 does not open Save Strip.
            from tests.sandbox.test_caption_selection_journeys import (
                SAID,
                drag,
                point,
            )

            pt1 = point(win, line1.key, SAID, 2)
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, pos=pt1.toPoint())
            qapp.processEvents()
            assert win.save_strip is None or not win.save_strip.isVisible()

            # Drag across line 1 -> line 2 opens Save Strip AND preserves held selection.
            drag(win, point(win, line1.key, SAID, 0), point(win, line2.key, SAID, 4))
            qapp.processEvents()

            assert win.save_strip is not None and win.save_strip.isVisible()
            state = win.save_strip.state
            assert state.caption_count == 2
            assert state.start_word.line_key == line1.key
            assert state.end_word.line_key == line2.key
            assert win.held.selection is not None
            assert win.hasFocus()

            qapp.clipboard().clear()
            QTest.keyClick(win, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
            assert (
                qapp.clipboard().text()
                == "Yesterday at a cafe\nAt a cafe yesterday\nI ran"
            )

            QTest.keyClick(win, Qt.Key.Key_Right, Qt.KeyboardModifier.ShiftModifier)
            assert state.selected_original() == "Yesterday at a cafe I ran into"
            QTest.keyClick(win, Qt.Key.Key_Left, Qt.KeyboardModifier.ShiftModifier)
            assert state.selected_original() == "Yesterday at a cafe I ran"
            QTest.keyClick(win, key)
            qapp.processEvents()
            assert win.save_strip is None
            if key == Qt.Key.Key_Escape:
                assert learner.vocabulary.sentences == []
            else:
                (saved,) = learner.vocabulary.sentences
                assert saved.original == "Yesterday at a cafe I ran"


def _assert_strip_controls(win: CaptionWindow, strip: SaveStripWidget) -> None:
    for button in (
        strip.prev_line_button,
        strip.play_button,
        strip.next_line_button,
        strip.edit_button,
        strip.cancel_button,
        strip.save_button,
    ):
        assert win.childAt(button.mapTo(win, button.rect().center())) is button
    assert not win.line_actions.isVisible()
    overlap = strip.geometry().intersected(win.pill.geometry())
    if win.pill.isVisible() and not overlap.isEmpty():
        hit = win.childAt(overlap.center())
        assert hit is not None and (hit is strip or strip.isAncestorOf(hit))


@pytest.mark.parametrize("latest", ["finished", "finishes_during_drag", "live"])
def test_latest_caption_drag_survives_hover_release_and_arrivals(
    qapp: QApplication, latest: str
) -> None:
    from tests.sandbox.test_caption_selection_journeys import SAID, point

    learner = _MemoryLearning()
    win = _make_caption_window(
        qapp, learner, lines_spec=[("One short line", "One short line")]
    )
    try:
        last = _make_caption_update("c-2", "Two more words.", "Two more words.")
        win._into_view(
            last if latest == "finished" else replace(last, kind=CaptionKind.LIVE)
        )
        win.apply_changed(new_caption=True)
        win.canvas.repaint()
        qapp.processEvents()
        first, second = [line for line, _, _ in win.canvas.placed][-2:]
        assert second.live == (latest != "finished")
        start = point(win, first.key, SAID, 0).toPoint()
        end = point(win, second.key, SAID, 6).toPoint()
        QTest.mousePress(win, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(win, end)
        if latest == "finishes_during_drag":
            win._into_view(last)
            win.apply_changed(new_caption=True)
        qapp.sendEvent(win, QEvent(QEvent.Type.Leave))
        timer = win._hold_timer
        assert timer.isActive() and timer.isSingleShot()
        assert timer.interval() == round(VIEW_GRACE_SEC.value * 1000)
        QTest.mouseRelease(win, Qt.MouseButton.LeftButton, pos=end)
        qapp.processEvents()
        strip = win.save_strip
        assert strip is not None and strip.isVisible()
        _assert_strip_controls(win, strip)
        disarmed = not timer.isActive()
        QTest.mouseMove(strip.note_label, QPoint(5, 5))
        qapp.sendEvent(win, QEvent(QEvent.Type.Leave))
        timer.timeout.emit()
        win.let_in()
        assert win.save_strip is strip and not win.view.scroll.following
        if latest == "live":
            win._into_view(_make_caption_update("c-2", "Revised.", "Revised."))
        win._into_view(_make_caption_update("c-3", "Later.", "Later."))
        win.apply_changed(new_caption=True)
        qapp.processEvents()
        assert win.save_strip is strip and strip.isVisible()
        assert disarmed and not timer.isActive() and not win.view.scroll.following
        _assert_strip_controls(win, strip)
        assert strip.geometry().isValid() and win.caption_rect().contains(
            strip.geometry()
        )
        assert win.focusWidget() is win
        QTest.mouseClick(strip.note_label, Qt.MouseButton.LeftButton)
        assert win.save_strip is strip and strip.isVisible()
        QTest.mouseClick(strip.save_button, Qt.MouseButton.LeftButton)
        assert win.save_strip is None and win.view.scroll.following
        (saved,) = learner.vocabulary.sentences
        assert (saved.start_line_id, saved.end_line_id) == ("c-1", "c-2")
        assert [part.original for part in saved.parts] == ["One short line", "Two more"]
    finally:
        win.close()
        learner.close()


def test_compact_caption_strip_keeps_handles_and_controls_in_the_window(
    qapp: QApplication,
) -> None:
    learner = _MemoryLearning()
    win = _make_caption_window(
        qapp,
        learner,
        lines_spec=[("First caption sentence.", "Translation.") for _ in range(12)],
    )
    try:
        win.resize(360, 120)
        win._set_hovered_line(win._finished_lines()[-1].key)
        qapp.processEvents()
        win.line_save_button.click()
        qapp.processEvents()
        strip = win.save_strip
        assert strip is not None and win.caption_rect().contains(strip.geometry())
        _assert_strip_controls(win, strip)
        win._into_view(_make_caption_update("c-13", "Later.", "Later."))
        win.apply_changed(new_caption=True)
        qapp.processEvents()
        _assert_strip_controls(win, strip)
        win.resize(370, 120)
        qapp.processEvents()
        _assert_strip_controls(win, strip)
        bar = strip.word_bar
        viewport = bar.parentWidget()
        assert viewport is not None
        height = viewport.height()
        assert viewport.rect().contains(
            bar._end_handle.toAlignedRect().translated(bar.pos())
        )
        for _ in range(8):
            QTest.mouseClick(strip.prev_line_button, Qt.MouseButton.LeftButton)
            qapp.processEvents()
            assert viewport.height() == height
            assert viewport.rect().contains(
                bar._start_handle.toAlignedRect().translated(bar.pos())
            )
        assert strip.state.caption_count == 9
        assert strip.state.start_word.line_key == win._finished_lines()[3].key
        _assert_strip_controls(win, strip)
        QTest.mouseClick(strip.cancel_button, Qt.MouseButton.LeftButton)
        assert win.save_strip is None and win.view.scroll.following
    finally:
        win.close()
        learner.close()


@pytest.mark.parametrize("action", ["lock", "go_live", "pill", "end", "ctrl_end"])
def test_explicit_live_return_closes_caption_strip(
    qapp: QApplication, action: str
) -> None:
    learner = _MemoryLearning()
    win = _make_caption_window(
        qapp, learner, lines_spec=[("First.", "First.") for _ in range(10)]
    )
    try:
        if action == "ctrl_end":
            win.go_to_oldest()
            assert not win.view.scroll.following
        win._set_hovered_line(
            win._finished_lines()[0 if action == "ctrl_end" else -1].key
        )
        win.line_save_button.click()
        strip = win.save_strip
        assert strip is not None and strip.isVisible()
        for i in range(11, 21):
            win._into_view(_make_caption_update(f"c-{i}", "Later.", "Later."))
            win.apply_changed(new_caption=True)
        qapp.processEvents()
        assert win.pill.isVisible() and not win.view.scroll.following
        if action == "lock":
            win.set_locked(True)
        elif action == "pill":
            win.pill.click()
        elif action == "end":
            QTest.keyClick(strip, Qt.Key.Key_End)
        elif action == "ctrl_end":
            QTest.keyClick(strip, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
        else:
            win.go_live()
        assert win.save_strip is None
        assert win.view.scroll.following
        assert not learner.vocabulary.sentences
    finally:
        win.close()
        learner.close()


def test_caption_strip_ignores_vocabulary_after_window_deletion(
    qapp: QApplication,
) -> None:
    with closing(_MemoryLearning()) as learner:
        win = _make_caption_window(qapp, learner, lines_spec=[("First.", "First.")])
        pending: list[Callable[[Vocabulary | None], None]] = []
        win.sentence_vocabulary = lambda language, done: pending.append(done)
        try:
            win._set_hovered_line(win._finished_lines()[-1].key)
            win.line_save_button.click()
            strip = win.save_strip
            assert strip is not None
            strip.save_button.click()
            assert win.save_strip is None
        finally:
            win.close()
            win.deleteLater()
            qapp.sendPostedEvents(win, QEvent.Type.DeferredDelete)
        (complete,) = pending
        complete(learner.vocabulary)
        assert not learner.vocabulary.sentences


def test_exact_translation_after_strip_deletion_is_ignored(qapp: QApplication) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    state = SaveStripState(lines, lines[1].words[1].index, lines[2].words[-1].index)
    pending: list[Callable[[str | None], None]] = []
    strip = SaveStripWidget(
        state, exact_translator=lambda text, src, tgt, done: pending.append(done)
    )
    before = state.translation_display()
    strip.deleteLater()
    qapp.sendPostedEvents(strip, QEvent.Type.DeferredDelete)
    (complete,) = pending
    complete("Late translation")
    assert state.translation_display() == before


def _long_strip() -> SaveStripWidget:
    sample = replace(
        _sample_session_lines()[1],
        original="Yesterday at a cafe by chance I met my old friend for the first time in years.",
        words_json="",
    )
    lines = build_strip_lines_from_session(
        [replace(sample, number=n) for n in range(1, 16)]
    )
    strip = SaveStripWidget(
        SaveStripState(lines, lines[6].words[0].index, lines[6].words[-1].index)
    )
    strip.resize(560, strip.sizeHint().height())
    strip.show()
    QApplication.processEvents()
    return strip


@pytest.mark.parametrize("touch", [False, True])
def test_left_handle_drag_keeps_the_original_context_until_release(
    qapp: QApplication, touch: bool
) -> None:
    strip = _long_strip()
    try:
        bar = strip.word_bar
        state = strip.state
        frozen = (state.lines[5].words[0].index, state.lines[7].words[-1].index)
        start = bar._start_handle.center().toPoint()
        target = bar._word_rects[0][1].center().toPoint()
        viewport = bar.parentWidget()
        assert viewport is not None
        scroll = viewport.parentWidget()
        assert isinstance(scroll, QScrollArea)
        scroll.verticalScrollBar().setValue(0)
        assert viewport.rect().contains(start + bar.pos())
        assert viewport.rect().contains(target + bar.pos())
        assert target.y() < start.y()
        device = QTest.createTouchDevice() if touch else None
        if device:
            QTest.touchEvent(bar, device).press(0, start, bar).commit()
        else:
            QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=start)
        for dx in range(6, -1, -1):
            pos = target + QPoint(dx, 0)
            if device:
                QTest.touchEvent(bar, device).move(0, pos, bar).commit()
            else:
                QTest.mouseMove(bar, pos)
            qapp.processEvents()
            assert state.start_word.line_index == 5
            assert bar._word_rects[0][0].line_index == 5
            assert bar._drag_context_range == frozen
        if device:
            QTest.touchEvent(bar, device).release(0, target, bar).commit()
        else:
            QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=target)
        qapp.processEvents()
        assert bar._drag_context_range is None
        assert state.start_word.line_index == 5
        assert bar._word_rects[0][0].line_index == 4
        assert bar._word_rects[-1][0].line_index == 7
    finally:
        strip.close()


def test_steps_keep_the_active_handle_in_a_stable_viewport(qapp: QApplication) -> None:
    strip = _long_strip()
    try:
        bar = strip.word_bar
        viewport = bar.parentWidget()
        assert viewport is not None
        height = viewport.height()
        assert 0 < height <= 3 * (bar._start_handle.height() + 12)

        def check(first: int, last: int, *, start: bool) -> None:
            qapp.processEvents()
            assert (
                strip.state.start_word.line_index,
                strip.state.end_word.line_index,
            ) == (first, last)
            assert bar._word_rects[0][0].line_index == max(0, first - 1)
            assert bar._word_rects[-1][0].line_index == min(14, last + 1)
            assert viewport.height() == height
            handle = bar._start_handle if start else bar._end_handle
            assert viewport.rect().contains(
                handle.toAlignedRect().translated(bar.pos())
            )

        check(6, 6, start=True)
        check(6, 6, start=False)
        for last in range(7, 14):
            QTest.mouseClick(strip.next_line_button, Qt.MouseButton.LeftButton)
            check(6, last, start=False)
        for first in range(5, 0, -1):
            QTest.mouseClick(strip.prev_line_button, Qt.MouseButton.LeftButton)
            check(first, 13, start=True)
        shift = Qt.KeyboardModifier.ShiftModifier
        alt_shift = shift | Qt.KeyboardModifier.AltModifier
        QTest.keyClick(strip, Qt.Key.Key_Right, shift)
        check(1, 14, start=False)
        QTest.keyClick(strip, Qt.Key.Key_Left, shift)
        check(1, 13, start=False)
        QTest.keyClick(strip, Qt.Key.Key_Left, alt_shift)
        check(0, 13, start=True)
        QTest.keyClick(strip, Qt.Key.Key_Right, alt_shift)
        check(1, 13, start=True)
    finally:
        strip.close()


def test_16_word_strip_bar_mouse_drag_handles_move_across_caption_breaks(
    qapp: QApplication,
) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    state = SaveStripState(lines, lines[1].words[0].index, lines[1].words[-1].index)
    strip = SaveStripWidget(state)
    strip.resize(760, 180)
    strip.show()
    strip.word_bar.repaint()
    qapp.processEvents()
    try:
        bar = strip.word_bar
        assert bar._end_handle is not None
        rects = {word.index: rect for word, rect in bar._word_rects}
        # Drag end handle onto a word in line 3 ("ran" at index 11).
        target_word = lines[2].words[1]  # "ran"
        target_rect = rects[target_word.index]
        start_pos = bar._end_handle.center().toPoint()
        end_pos = target_rect.center().toPoint()
        QTest.mousePress(bar, Qt.MouseButton.LeftButton, pos=start_pos)
        QTest.mouseMove(bar, end_pos)
        QTest.mouseRelease(bar, Qt.MouseButton.LeftButton, pos=end_pos)
        qapp.processEvents()

        assert state.end == target_word.index
        assert state.caption_count == 2

        # Drag start handle forward onto "cafe" (line 2 word 3).
        bar.repaint()
        assert bar._start_handle is not None
        rects = {word.index: rect for word, rect in bar._word_rects}
        cafe_word = lines[1].words[3]
        cafe_rect = rects[cafe_word.index]
        QTest.mousePress(
            bar, Qt.MouseButton.LeftButton, pos=bar._start_handle.center().toPoint()
        )
        QTest.mouseMove(bar, cafe_rect.center().toPoint())
        QTest.mouseRelease(
            bar, Qt.MouseButton.LeftButton, pos=cafe_rect.center().toPoint()
        )
        qapp.processEvents()

        assert state.start == cafe_word.index
        assert state.selected_original() == "cafe by chance I ran"
    finally:
        strip.close()


def test_17_session_delete_follows_3051_choice_and_restores_span_on_undo(
    qapp: QApplication, clip_store: ClipStore
) -> None:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QCheckBox, QMessageBox
    from tests.lexicon.sample import english_sample

    from polyglotic_desktop.core.lexicon.english import EnglishDictionary
    from polyglotic_desktop.ui.learning import LearningTools
    from polyglotic_desktop.ui_next.history_page import HistoryPage
    from polyglotic_desktop.ui_next.kit.toast import hide_toast

    rules = Retention(KeepFor.FOREVER)
    archive = SqliteHistory(Path(":memory:"), rules=rules)
    clips = ClipRecorder(clip_store, clock=lambda: 0.0, label_of=lambda _: "Video")
    store = SqliteLearningStore(":memory:")
    learner = LearningTools(
        Vocabulary(store, lambda _eid, _scheme: None, "en-frequency", lambda: AT),
        EnglishDictionary(english_sample()),
        pack="en",
    )
    learner.vocabulary.sentence_clips = clips
    pcm = np.zeros(1600, dtype=np.int16)

    for idx, sid in enumerate(("s-keep", "s-drop")):
        started = AT - timedelta(hours=2 * idx)
        archive.add_lines(
            SessionHeader(
                sid,
                started.isoformat(),
                (started + timedelta(minutes=2)).isoformat(),
                "video",
                "app",
                "en",
                f"Session {sid}",
                "",
                True,
            ),
            _sample_session_lines(sid),
        )

    keep_sent = learner.vocabulary.save_sentence(
        (SentencePart("Yesterday at a cafe", "Yesterday at a cafe"),),
        "Yesterday at a cafe",
        "Yesterday at a cafe",
        "en",
        session_id="s-keep",
        line_number=2,
        spoken_language="en",
        start_line_id="2",
        start_word_index=0,
        end_line_id="3",
        end_word_index=4,
        clip_start_ms=1200,
        clip_end_ms=4500,
        edited_text="Yesterday at a café",
    )
    drop_sent = learner.vocabulary.save_sentence(
        (SentencePart("I ran into my ex.", "I ran into my ex."),),
        "I ran into my ex.",
        "I ran into my ex.",
        "en",
        session_id="s-drop",
        line_number=2,
        spoken_language="en",
        start_line_id="2",
        start_word_index=1,
        end_line_id="3",
        end_word_index=3,
        clip_start_ms=1500,
        clip_end_ms=4000,
        edited_text="I ran into a friend.",
    )
    for s in (keep_sent, drop_sent):
        clip_store.replace_recording(
            Recording(s.id, s.session_id or "", 1.0, ClipMode.SENTENCE, "Video", 0),
            [(0, flac(pcm))],
        )

    def answer_dialog(*, delete_saved: bool) -> None:
        def click() -> None:
            box = QApplication.activeModalWidget()
            if isinstance(box, QMessageBox):
                cb = box.checkBox() or box.findChild(QCheckBox)
                if cb is not None:
                    cb.setChecked(delete_saved)
                btn = next(
                    (
                        b
                        for b in box.buttons()
                        if box.buttonRole(b) == QMessageBox.ButtonRole.DestructiveRole
                    ),
                    None,
                )
                if btn is not None:
                    btn.click()

        QTimer.singleShot(25, click)

    page = HistoryPage(archive, learner=learner, now=AT, zone=QTimeZone(b"UTC"))
    page.resize(800, 500)
    page.show()
    qapp.processEvents()
    try:
        # Delete s-keep WITHOUT deleting saved sentences -> sentence, span & clip survive.
        for i in range(page.list.count()):
            item = page.list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == "s-keep":
                page.list.setCurrentItem(item)
                break
        answer_dialog(delete_saved=False)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        qapp.processEvents()
        clips.drain()

        assert archive.get_session("s-keep") is None
        survived = learner.vocabulary.sentence(keep_sent.id)
        assert survived is not None
        assert (survived.start_line_id, survived.end_line_id) == ("2", "3")
        assert (survived.clip_start_ms, survived.clip_end_ms) == (1200, 4500)
        assert survived.edited_text == "Yesterday at a café"
        assert clip_store.has(keep_sent.id)

        # Delete s-drop WITH delete_saved=True -> deleted, then Ctrl+Z restores span!
        for i in range(page.list.count()):
            item = page.list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == "s-drop":
                page.list.setCurrentItem(item)
                break
        answer_dialog(delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        qapp.processEvents()
        clips.drain()

        assert archive.get_session("s-drop") is None
        assert learner.vocabulary.sentence(drop_sent.id) is None
        assert not clip_store.has(drop_sent.id)

        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        qapp.processEvents()
        clips.drain()

        restored = learner.vocabulary.sentence(drop_sent.id)
        assert restored is not None
        assert (restored.start_line_id, restored.start_word_index) == ("2", 1)
        assert (restored.end_line_id, restored.end_word_index) == ("3", 3)
        assert (restored.clip_start_ms, restored.clip_end_ms) == (1500, 4000)
        assert restored.edited_text == "I ran into a friend."
        assert clip_store.has(drop_sent.id)
    finally:
        hide_toast()
        page.close()
        clips.close()
        store.close()
        archive.close()


def test_18_sentence_bounds_stops_at_language_change() -> None:
    lines = build_strip_lines_from_session(
        [
            SessionLine(
                "ml-1",
                1,
                "",
                "Hola amigo",
                "Hello friend",
                spoken_language="es",
                start_ms=0,
                end_ms=500,
            ),
            SessionLine(
                "ml-1",
                2,
                "",
                "今日は晴れ",
                "Sunny today",
                spoken_language="ja",
                start_ms=600,
                end_ms=1100,
            ),
        ]
    )
    start, end = sentence_bounds(lines, 1)
    assert start == lines[1].words[0].index
    assert end == lines[1].words[-1].index


def _sine_pcm(seconds: float, rate: int = 16_000) -> np.ndarray:
    n = round(seconds * rate)
    return (np.sin(2 * np.pi * 440.0 * np.arange(n) / rate) * 0.25).astype(np.float32)


def _start_session_recording(rec: ClipRecorder, sid: str) -> None:
    rec.start("app", "Video", session_id=sid, session_origin=0.0)
    rec.frame("app", 0.0, _sine_pcm(6.0))
    rec.drain()


def _save_with_owned_clip(
    learner: _MemoryLearning, cs: ClipStore, sid: str
) -> tuple[SavedSentence, bytes]:
    saved = learner.vocabulary.save_sentence(
        (
            SentencePart("cafe by chance", "Yesterday at a cafe by chance"),
            SentencePart("I ran", "I ran into my ex."),
        ),
        "cafe by chance I ran",
        "Yesterday at a cafe by chance I ran into my ex.",
        "en",
        session_id=sid,
        line_number=2,
        spoken_language="en",
        start_line_id="2",
        start_word_index=3,
        end_line_id="3",
        end_word_index=1,
        clip_start_ms=1950,
        clip_end_ms=3500,
    )
    orig_flac = flac((_sine_pcm(1.55) * 32767).astype(np.int16))
    cs.replace_recording(
        Recording(saved.id, sid, 1.0, ClipMode.SENTENCE, "Video", 0),
        [(0, orig_flac)],
    )
    return saved, orig_flac


def _recorded_playback(
    learner: _MemoryLearning,
    rec: ClipRecorder,
    sa: SessionAudio,
    history: SqliteHistory | None,
) -> tuple[_FakeSpeaker, LineSpeaker, Callable[[str], bool]]:
    speaker = _FakeSpeaker()
    line_speaker = LineSpeaker(
        speaker,
        lambda _l: Voice("en-voice", "English", "en"),
        pc_voice_noticed=True,
    )
    has_clip = wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=WordSpeech(speaker),
        hush=lambda _a, _s: None,
        clips=rec,
        session_audio=sa,
        archive=history,
        every_learner=lambda: (learner,),  # type: ignore[arg-type, return-value]
    )
    return speaker, line_speaker, has_clip


def test_19_multicaption_unsave_undo_preserves_owned_clip_and_allows_overlap(
    qapp: QApplication, clip_store: ClipStore
) -> None:
    rec = ClipRecorder(clip_store, clock=lambda: 0.0, label_of=lambda _: "Video")
    learner = _MemoryLearning()
    learner.vocabulary.sentence_clips = rec

    win = _make_caption_window(
        qapp,
        learner,
        lines_spec=[
            ("Yesterday at a cafe", "Yesterday at a cafe"),
            ("I ran into my ex. How are you?", "I ran into my ex. How are you?"),
        ],
    )
    try:
        finished = win._finished_lines()
        line1, line2 = finished[0], finished[1]
        win._set_hovered_line(line1.key)
        win.line_save_button.click()
        qapp.processEvents()
        assert win.save_strip is not None
        QTest.keyClick(win.save_strip, Qt.Key.Key_Return)
        qapp.processEvents()
        assert len(learner.vocabulary.sentences) == 1
        saved = learner.vocabulary.sentences[0]

        clip_store.replace_recording(
            Recording(saved.id, "sess-p3", 1.0, ClipMode.SENTENCE, "Video", 0),
            [(0, flac((_sine_pcm(1.0) * 32767).astype(np.int16)))],
        )
        assert clip_store.has(saved.id)

        # Unsave line 1 -> clears BOTH line 1 and line 2 bookmarks for this sentence.
        win.save_line(line1.key)
        qapp.processEvents()
        rec.drain()
        assert saved_key(line1) not in win._saved_occurrences
        assert saved_key(line2) not in win._saved_occurrences

        # Clicking line 2 while Undo is active must NOT destroy saved's owned clip.
        win.save_line(line2.key)
        qapp.processEvents()
        rec.drain()

        assert win._line_bookmarks.undo()
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(saved.id) is not None
        assert clip_store.has(saved.id)

        # Overlapping second Save Strip commit on line 2 ("How are you?") must NOT be dropped.
        count_before = len(learner.vocabulary.sentences)
        strip2 = win.open_save_strip(char_selection=(line2.key, 18, line2.key, 30))
        qapp.processEvents()
        assert strip2 is not None
        assert strip2.state.selected_original() == "How are you?"
        QTest.keyClick(strip2, Qt.Key.Key_Return)
        qapp.processEvents()
        assert len(learner.vocabulary.sentences) == count_before + 1
        assert any(s.original == "How are you?" for s in learner.vocabulary.sentences)
    finally:
        win.close()
        rec.close()
        learner.close()


def test_20_corrupt_optional_span_column_degrades_gracefully(
    learning_file: Path,
) -> None:
    # A separate connection damages the span before the learner reopens it.
    sent = StoredSentence(
        "s-plain",
        "Legacy whole sentence.",
        "Legacy translation.",
        (
            StoredSentencePart(
                "Legacy whole sentence.", "Legacy translation.", (), "Video"
            ),
        ),
        "en",
        AT,
        session_id="sess-old",
        line_number=4,
        spoken_language="en",
    )
    with closing(SqliteLearningStore(learning_file)) as store:
        store.save_sentence(sent)

    with closing(sqlite3.connect(learning_file)) as db, db:
        db.execute(
            "INSERT INTO saved_sentence_spans "
            "(sentence_id, start_line_id, start_word_index, end_line_id, end_word_index, "
            "clip_start_ms, clip_end_ms, edited_text) "
            "VALUES ('s-plain', '4', 'NOT_AN_INT', '4', 2, 100, 200, NULL)"
        )

    with closing(SqliteLearningStore(learning_file)) as reopened:
        loaded = reopened.saved_sentences()
        assert len(loaded) == 1
        assert loaded[0].id == "s-plain"
        assert loaded[0].original == "Legacy whole sentence."
        assert loaded[0].start_word_index is None
        assert loaded[0].end_word_index == 2
        assert loaded[0].clip_start_ms == 100
        assert loaded[0].clip_end_ms == 200


def test_21_live_pending_span_replace(
    session_audio: SessionAudio, clip_store: ClipStore
) -> None:
    # Adjust replaces a pending span before session recording stops.
    sid = "sess-live-21a"
    sample = _sample_session_lines(sid)
    history = _live_history(sid, sample)
    recorder = ClipRecorder(
        clip_store,
        session_audio=session_audio,
        clock=lambda: 0.0,
        label_of=lambda _: "Video",
    )
    learner = _MemoryLearning()
    learner.use_owned_clips(recorder, history)
    try:
        _start_session_recording(recorder, sid)

        saved = learner.vocabulary.save_sentence(
            (SentencePart("cafe by chance", "cafe by chance"),),
            "cafe by chance",
            "cafe by chance",
            "en",
            session_id=sid,
            line_number=2,
            spoken_language="en",
            start_line_id="2",
            start_word_index=3,
            end_line_id="2",
            end_word_index=5,
            clip_start_ms=1950,
            clip_end_ms=2800,
        )
        recorder.drain()
        clip_store.replace_recording(
            Recording(saved.id, sid, 1.0, ClipMode.SENTENCE, "Video", 0),
            [(0, flac((_sine_pcm(0.85) * 32767).astype(np.int16)))],
        )
        assert clip_store.has(saved.id)

        learner.vocabulary.adjust_sentence(
            saved.id,
            (
                SentencePart("cafe by chance", "cafe by chance"),
                SentencePart("I ran into my ex.", "I ran into my ex."),
            ),
            "cafe by chance I ran into my ex.",
            "cafe by chance I ran into my ex.",
            session_id=sid,
            line_number=2,
            spoken_language="en",
            start_line_id="2",
            start_word_index=3,
            end_line_id="3",
            end_word_index=4,
            clip_start_ms=1950,
            clip_end_ms=4500,
        )
        recorder.drain()
        recorder.stop("app")
        recorder.drain()

        raw_flac = recorder.sentence_flac(saved.id)
        assert raw_flac is not None
        decoded, sr = sf.read(io.BytesIO(raw_flac), dtype="float32")
        dur_ms = round(len(decoded) / sr * 1000)
        assert abs(dur_ms - (4500 - 1950)) <= 60
    finally:
        recorder.close()
        learner.close()
        history.close()


def test_21b_sentence_mode_adjust_replaces_an_existing_clip(
    clip_store: ClipStore,
) -> None:
    # With Clipping, Adjust must replace a clip that already exists.
    rec = ClipRecorder(clip_store, label_of=lambda _: "Video")
    learner = _MemoryLearning()
    learner.use_owned_clips(rec, None)
    try:
        rec.set_clipping(True)
        rec.frame("app", 0.0, _sine_pcm(5.0))
        rec.mark("app", "c-1", 0.5, 1.5)
        rec.mark("app", "c-2", 1.6, 2.8)
        rec.drain()

        saved = learner.vocabulary.save_sentence(
            (SentencePart("hello world", "hello world"),),
            "hello world",
            "hello world",
            "en",
            spoken_language="en",
            captions=(("app", "c-1"),),
        )
        rec.drain()
        before_flac = rec.sentence_flac(saved.id)
        assert before_flac is not None
        before_dur = round(
            len(sf.read(io.BytesIO(before_flac), dtype="float32")[0]) / 16000 * 1000
        )

        learner.vocabulary.adjust_sentence(
            saved.id,
            (
                SentencePart("hello world", "hello world"),
                SentencePart("second line", "second line"),
            ),
            "hello world second line",
            "hello world second line",
            spoken_language="en",
            captions=(("app", "c-1"), ("app", "c-2")),
        )
        rec.drain()
        after_flac = rec.sentence_flac(saved.id)
        assert after_flac is not None
        after_dur = round(
            len(sf.read(io.BytesIO(after_flac), dtype="float32")[0]) / 16000 * 1000
        )
        assert after_dur > before_dur + 500
    finally:
        rec.close()
        learner.close()


def test_22_deleted_session_adjust_preserves_text_clip_bounds_and_plays_owned_clip(
    qapp: QApplication, session_audio: SessionAudio, clip_store: ClipStore
) -> None:
    sid = "sess-p22"
    rec = ClipRecorder(
        clip_store,
        session_audio=session_audio,
        clock=lambda: 0.0,
        label_of=lambda _: "Video",
    )
    learner = _MemoryLearning()
    learner.use_owned_clips(rec, None)
    saved, orig_flac = _save_with_owned_clip(learner, clip_store, sid)

    strip_lines = session_context_lines(saved, None)
    state = SaveStripState.from_saved_sentence(strip_lines, saved)
    assert state.selected_original() == "cafe by chance I ran"
    assert state.clip_span() == (1950, 3500)

    speaker, line_speaker, _ = _recorded_playback(learner, rec, session_audio, None)
    strip = SaveStripWidget(state, line_speaker=line_speaker)
    strip.show()
    qapp.processEvents()
    try:
        strip.play_button.click()
        qapp.processEvents()
        assert len(speaker.clips_played) == 1
        assert speaker.spoken == []

        updated = commit_strip_save(learner.vocabulary, state.build_save_payload())
        rec.drain()
        assert updated.original == "cafe by chance I ran"
        assert (updated.clip_start_ms, updated.clip_end_ms) == (1950, 3500)
        assert rec.sentence_flac(saved.id) == orig_flac
    finally:
        strip.close()
        rec.close()
        learner.close()


def _wire_archive_rows(
    host: CaptionWindow | CaptionWindows, history: SqliteHistory, sid: str
) -> None:
    line_map = {"c-1": LineRef(sid, 1), "c-2": LineRef(sid, 2), "c-3": LineRef(sid, 3)}

    def lookup_row(ref: LineRef) -> SessionLine | None:
        rows = history.open_at(ref.session_id, ref.line_number, limit=1)
        return rows[0] if rows and rows[0].number == ref.line_number else None

    host.line_for = lambda cid: line_map.get(str(cid))
    host.archive_row_for = lookup_row


def test_23_live_and_sidepanel_archive_row_for_and_pending_playback(
    qapp: QApplication, session_audio: SessionAudio, clip_store: ClipStore
) -> None:
    sid = "sess-p23"
    sample = _sample_session_lines(sid)[:3]
    history = _live_history(sid, sample)
    learner = _MemoryLearning()

    win = _make_caption_window(
        qapp,
        learner,
        lines_spec=[(sl.original, sl.translation) for sl in sample],
    )
    _wire_archive_rows(win, history, sid)
    try:
        finished = win._finished_lines()
        win._set_hovered_line(finished[1].key)
        win.line_save_button.click()
        qapp.processEvents()
        assert win.save_strip is not None
        assert win.save_strip.state.clip_span() == (1200, 4500)
        assert "3.3 s" in win.save_strip.play_button.text()
        QTest.keyClick(win.save_strip, Qt.Key.Key_Return)
        qapp.processEvents()
        saved = learner.vocabulary.sentences[0]
        assert (saved.clip_start_ms, saved.clip_end_ms) == (1200, 4500)
    finally:
        win.close()

    # With recordings attached directly to the side panel, Adjust also needs exact word times.
    with (
        closing(_MemoryLearning()) as learner2,
        _caption_hosts(learner2) as (windows, transcripts),
    ):
        windows.set_captioned([("app", APP)])
        for i, sl in enumerate(sample[1:], start=2):
            upd = _make_caption_update(f"sp-{i}", sl.original, sl.translation)
            windows.apply(upd)
            transcripts.apply(upd)
        panel = _open_side_panel(qapp, windows.windows["app"])
        panel.recordings = history
        sp_map = {"sp-2": LineRef(sid, 2), "sp-3": LineRef(sid, 3)}
        panel.canvas.line_for = lambda cid: sp_map.get(str(cid))
        line2 = panel.model.all_lines[0]
        saved_exact = _save_second_line(learner2.vocabulary, sid)
        panel.canvas._saved_occurrences[saved_key(line2)] = (
            learner2.vocabulary,
            saved_exact.id,
        )
        _select_saved_tab(qapp, panel)
        adj_btn = panel.findChild(QPushButton, "side_panel.saved_card.adjust")
        assert adj_btn is not None
        adj_btn.click()
        qapp.processEvents()
        assert panel.save_strip is not None
        panel.save_strip.save_button.click()
        qapp.processEvents()
        after = learner2.vocabulary.sentence(saved_exact.id)
        assert after is not None
        assert (after.clip_start_ms, after.clip_end_ms) == (1200, 2800)

    # Until recording stops, playback must use the live span.
    rec = ClipRecorder(
        clip_store,
        session_audio=session_audio,
        clock=lambda: 0.0,
        label_of=lambda _: "Video",
    )
    learner3 = _MemoryLearning()
    learner3.use_owned_clips(rec, history)
    try:
        _start_session_recording(rec, sid)
        pending = learner3.vocabulary.save_sentence(
            (
                SentencePart("cafe by chance", "cafe by chance"),
                SentencePart("I ran", "I ran"),
            ),
            "cafe by chance I ran",
            "cafe by chance I ran",
            "en",
            session_id=sid,
            line_number=2,
            spoken_language="en",
            start_line_id="2",
            start_word_index=3,
            end_line_id="3",
            end_word_index=1,
            clip_start_ms=1950,
            clip_end_ms=3500,
        )
        rec.drain()
        assert not rec.has(pending.id)

        _, line_speaker, _ = _recorded_playback(learner3, rec, session_audio, history)
        target = PlaybackTarget(
            text=pending.original, language="en", sentence_id=pending.id
        )
        assert line_speaker.recording_resolver is not None
        slice_info = line_speaker.recording_resolver(target)
        assert slice_info is not None
        assert (slice_info.line_start_ms, slice_info.line_end_ms) == (1950, 3500)
    finally:
        rec.close()
        learner3.close()
        learner.close()
        history.close()


def test_24_session_page_and_sidepanel_adjust_propagate_inline_edits(
    qapp: QApplication,
) -> None:
    sid = "sess-p24"
    history = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = _session_header(sid)
    history.add_lines(header, _sample_session_lines(sid))
    learner = _MemoryLearning()
    saved_sp = _save_second_line(learner.vocabulary, sid)
    page = _show_session_page(qapp, history, header, learner, saved_sp)
    try:
        assert page.open_at_line(2)
        qapp.processEvents()
        page.adjust_line.click()
        qapp.processEvents()
        assert page.save_strip is not None
        page.save_strip.open_inline_edit()
        page.save_strip.edit_original.setText("Yesterday at a coffee shop")
        page.save_strip.edit_apply_button.click()
        qapp.processEvents()

        # History should see the correction before the strip is saved.
        (archived_row,) = history.lines_for_refs([LineRef(sid, 2)])
        assert archived_row.edited_original == "Yesterday at a coffee shop"

        # Moving the start must move the bookmark too.
        page.save_strip.prev_line_button.click()
        page.save_strip.save_button.click()
        qapp.processEvents()
        assert 1 in page._nav.marked_lines
        assert 2 not in page._nav.marked_lines

        # Esc must also undo the write to History.
        assert page.open_at_line(1)
        qapp.processEvents()
        page.adjust_line.click()
        qapp.processEvents()
        assert page.save_strip is not None
        page.save_strip.open_inline_edit()
        page.save_strip.edit_original.setText("Should be reverted on Esc")
        page.save_strip.edit_apply_button.click()
        qapp.processEvents()
        QTest.keyClick(page.save_strip, Qt.Key.Key_Escape)
        qapp.processEvents()
        (reverted_row,) = history.lines_for_refs([LineRef(sid, 1)])
        assert not reverted_row.has_edit
    finally:
        page.close()
        learner.close()
        history.close()

    with (
        closing(_MemoryLearning()) as learner2,
        _caption_hosts(learner2) as (windows, transcripts),
    ):
        windows.set_captioned([("app", APP)])
        upd = _make_caption_update(
            "sp-edit-1", "Yesterday at a calf", "Yesterday at a cafe"
        )
        windows.apply(upd)
        transcripts.apply(upd)
        panel = _open_side_panel(qapp, windows.windows["app"])
        line1 = panel.model.all_lines[0]
        saved_p = learner2.vocabulary.save_sentence(
            (SentencePart("Yesterday at a calf", "Yesterday at a cafe"),),
            "Yesterday at a calf",
            "Yesterday at a cafe",
            "en",
            spoken_language="en",
            start_line_id="sp-edit-1",
            start_word_index=0,
            end_line_id="sp-edit-1",
            end_word_index=3,
        )
        panel.canvas._saved_occurrences[saved_key(line1)] = (
            learner2.vocabulary,
            saved_p.id,
        )
        _select_saved_tab(qapp, panel)
        adj_btn = panel.findChild(QPushButton, "side_panel.saved_card.adjust")
        assert adj_btn is not None
        adj_btn.click()
        qapp.processEvents()
        assert panel.save_strip is not None
        panel.save_strip.open_inline_edit()
        panel.save_strip.edit_original.setText("Yesterday at a cafe")
        panel.save_strip.edit_apply_button.click()
        qapp.processEvents()

        assert panel.model.lines[0].rows[0].text == "Yesterday at a cafe"
        raw_heard = panel.model.raw_line(panel.model.lines[0].key)
        assert raw_heard is not None
        assert raw_heard.rows[0].text == "Yesterday at a calf"


def _translated_selection(session_id: str, original: str) -> SaveStripState:
    lines = build_strip_lines_from_session(
        [
            SessionLine(
                session_id,
                1,
                "",
                original,
                "Heard translation",
                spoken_language="en",
                start_ms=0,
                end_ms=1000,
            )
        ],
        translation_language="en",
    )
    return SaveStripState(lines, 0, len(lines[0].words) - 1)


def test_25_strip_line_preserves_heard_translation_for_restore_as_heard() -> None:
    state = _translated_selection("s-l1", "Yesterday at a calf")
    state.apply_selection_edit("Yesterday at a cafe", "Edited translation")
    payload = state.build_save_payload()

    with closing(_MemoryLearning()) as learner:
        saved = commit_strip_save(learner.vocabulary, payload)
        assert saved.original == "Yesterday at a cafe"
        assert saved.translation == "Edited translation"
        assert saved.heard_original == "Yesterday at a calf"
        assert saved.heard_translation == "Heard translation"

        restored = learner.vocabulary.restore_as_heard(saved.id)
        assert restored.original == "Yesterday at a calf"
        assert restored.translation == "Heard translation"


def test_26_deleted_session_adjust_preserves_edited_multipart_sentence_and_reset() -> (
    None
):
    with closing(_MemoryLearning()) as learner:
        saved = learner.vocabulary.save_sentence(
            (
                SentencePart(
                    "cafe by chance", "Yesterday at a cafe by chance", speaker="Video"
                ),
                SentencePart("I ran", "I ran into my ex.", speaker="Video"),
            ),
            "coffee shop by chance I ran",
            "Yesterday at a coffee shop by chance I ran into my ex.",
            "en",
            session_id="sess-del-26",
            line_number=2,
            spoken_language="en",
            start_line_id="2",
            start_word_index=3,
            end_line_id="3",
            end_word_index=1,
            clip_start_ms=1950,
            clip_end_ms=3500,
            edited_text="coffee shop by chance I ran",
        )
        strip_lines = session_context_lines(saved, None)
        state = SaveStripState.from_saved_sentence(strip_lines, saved)
        assert state.selected_original() == "coffee shop by chance I ran"
        assert (
            state.translation_display()[0]
            == "Yesterday at a coffee shop by chance I ran into my ex."
        )
        assert state.clip_span() == (1950, 3500)

        # No-op Adjust save must keep edited original, translation, edited_text, heard_original, and exact span.
        updated = commit_strip_save(learner.vocabulary, state.build_save_payload())
        assert updated.original == "coffee shop by chance I ran"
        assert (
            updated.translation
            == "Yesterday at a coffee shop by chance I ran into my ex."
        )
        assert updated.edited_text == "coffee shop by chance I ran"
        assert updated.heard_original == "cafe by chance I ran"
        assert (
            updated.heard_translation
            == "Yesterday at a cafe by chance I ran into my ex."
        )
        assert (
            updated.start_line_id,
            updated.start_word_index,
            updated.end_line_id,
            updated.end_word_index,
            updated.clip_start_ms,
            updated.clip_end_ms,
        ) == ("2", 3, "3", 1, 1950, 3500)

        # Reset (restore_as_heard) must still restore original heard text and translation.
        restored = learner.vocabulary.restore_as_heard(updated.id)
        assert restored.original == "cafe by chance I ran"
        assert restored.translation == "Yesterday at a cafe by chance I ran into my ex."
        assert restored.edited_text is None
        assert not restored.edited


def test_27_esc_cancel_adjust_reverts_all_edited_lines_after_handle_move(
    qapp: QApplication,
) -> None:
    sid = "sess-p27"
    history = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = _session_header(sid)
    history.add_lines(header, _sample_session_lines(sid))
    learner = _MemoryLearning()
    saved = learner.vocabulary.save_sentence(
        (
            SentencePart(
                "Yesterday at a cafe by chance", "Yesterday at a cafe by chance"
            ),
            SentencePart("I ran into my ex.", "I ran into my ex."),
        ),
        "Yesterday at a cafe by chance I ran into my ex.",
        "Yesterday at a cafe by chance I ran into my ex.",
        "en",
        session_id=sid,
        line_number=2,
        spoken_language="en",
        start_line_id="2",
        start_word_index=0,
        end_line_id="3",
        end_word_index=4,
        clip_start_ms=1200,
        clip_end_ms=4500,
    )
    page = _show_session_page(qapp, history, header, learner, saved)
    try:
        assert page.open_at_line(2)
        qapp.processEvents()
        page.adjust_line.click()
        qapp.processEvents()
        assert page.save_strip is not None

        page.save_strip.open_inline_edit()
        page.save_strip.edit_original.setText(
            "EDITED ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE TEN"
        )
        page.save_strip.edit_apply_button.click()
        qapp.processEvents()

        rows_before = {
            r.number: r
            for r in history.lines_for_refs([LineRef(sid, 2), LineRef(sid, 3)])
        }
        assert rows_before[2].has_edit
        assert rows_before[3].has_edit

        # Move start handle forward onto line 3 so line 2 is no longer in touched_lines().
        line3_first_idx = page.save_strip.state.lines[2].words[0].index
        page.save_strip.state.set_start(line3_first_idx)
        qapp.processEvents()

        # Cancel Adjust with Esc -> both line 2 and line 3 must be reverted in SqliteHistory.
        QTest.keyClick(page.save_strip, Qt.Key.Key_Escape)
        qapp.processEvents()

        rows_after = {
            r.number: r
            for r in history.lines_for_refs([LineRef(sid, 2), LineRef(sid, 3)])
        }
        assert not rows_after[2].has_edit
        assert not rows_after[3].has_edit
    finally:
        page.close()
        learner.close()
        history.close()


def test_28_transcript_window_overlapping_unsave_undo_and_pruned_undo_keys(
    qapp: QApplication, clip_store: ClipStore
) -> None:
    rec = ClipRecorder(clip_store, clock=lambda: 0.0, label_of=lambda _: "Video")
    learner = _MemoryLearning()
    learner.vocabulary.sentence_clips = rec
    with (
        closing(learner),
        closing(rec),
        _caption_hosts(learner) as (windows, transcripts),
    ):
        windows.set_captioned([("app", APP)])
        for i, text in enumerate(
            (
                "Yesterday at a cafe",
                "I ran into my ex. Then we talked",
                "for an hour straight.",
            ),
            start=1,
        ):
            upd = _make_caption_update(f"tw28-{i}", text, text)
            windows.apply(upd)
            transcripts.apply(upd)
        cap = windows.windows["app"]
        transcripts.side_panels.toggle("app")
        tw = transcripts.side_panels.shown[cap]
        tw.select_tab("transcript")
        assert tw is not None
        qapp.processEvents()
        tw_lines = [ln for ln in tw.model.all_lines if not ln.live]
        t1, t2, t3 = tw_lines[0], tw_lines[1], tw_lines[2]

        # Save A across [t1, t2] and attach owned FLAC clip.
        strip_a = open_side_panel_strip(tw, line_key=t1.key)
        assert strip_a is not None
        QTest.keyClick(strip_a, Qt.Key.Key_Return)
        qapp.processEvents()
        s_a = learner.vocabulary.sentences[0]
        clip_store.replace_recording(
            Recording(s_a.id, "sess-28", 1.0, ClipMode.SENTENCE, "Video", 0),
            [(0, flac((_sine_pcm(1.0) * 32767).astype(np.int16)))],
        )

        # Unsave A via t1 -> clears both t1 and t2; clicking t2 during Undo restores A + aliases + clip.
        assert tw.canvas.save_line(t1)
        qapp.processEvents()
        rec.drain()
        assert saved_key(t1) not in tw.canvas._saved_occurrences
        assert saved_key(t2) not in tw.canvas._saved_occurrences

        assert tw.canvas.save_line(t2)
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(s_a.id) is not None
        assert clip_store.has(s_a.id)
        assert saved_key(t1) in tw.canvas._saved_occurrences
        assert saved_key(t2) in tw.canvas._saved_occurrences

        # After B overlaps unsaved A, clicking the shared line must unsave B.
        assert tw.canvas.save_line(t1)
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(s_a.id) is None

        strip_b = open_side_panel_strip(
            tw, char_selection=(t2.key, 18, t3.key, len("for an hour straight."))
        )
        assert strip_b is not None
        QTest.keyClick(strip_b, Qt.Key.Key_Return)
        qapp.processEvents()
        s_b = learner.vocabulary.sentences[0]
        assert s_b.id != s_a.id

        assert tw.canvas.save_line(t2)
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(s_b.id) is None
        assert learner.vocabulary.sentence(s_a.id) is None


def test_29_real_sidepanels_and_transcripts_archive_row_for_wiring(
    qapp: QApplication, session_audio: SessionAudio, clip_store: ClipStore
) -> None:
    sid = "sess-p29"
    sample = _sample_session_lines(sid)[:3]
    history = _live_history(sid, sample)
    rec = ClipRecorder(
        clip_store,
        session_audio=session_audio,
        clock=lambda: 0.0,
        label_of=lambda _: "Video",
    )
    learner = _MemoryLearning()
    learner.use_owned_clips(rec, history)

    with (
        closing(history),
        closing(learner),
        closing(rec),
        _caption_hosts(learner) as (windows, transcripts),
    ):
        # Only wire the top-level callbacks, as in main. Child hosts must inherit both.
        _wire_archive_rows(windows, history, sid)
        _start_session_recording(rec, sid)

        windows.set_captioned([("app", APP)])
        for i, sl in enumerate(sample, start=1):
            upd = _make_caption_update(f"c-{i}", sl.original, sl.translation)
            windows.apply(upd)
            transcripts.apply(upd)
        qapp.processEvents()

        cap_win = windows.windows["app"]
        finished = cap_win._finished_lines()
        cap_win._set_hovered_line(finished[1].key)
        cap_win.line_save_button.click()
        qapp.processEvents()
        assert cap_win.save_strip is not None
        assert cap_win.save_strip.state.clip_span() == (1200, 4500)
        QTest.keyClick(cap_win.save_strip, Qt.Key.Key_Return)
        qapp.processEvents()
        saved = learner.vocabulary.sentences[0]
        assert (saved.clip_start_ms, saved.clip_end_ms) == (1200, 4500)

        # The child panel must get its clip bounds through the archive callbacks.
        panel = _open_side_panel(qapp, cap_win)
        assert panel.recordings is None
        _select_saved_tab(qapp, panel)
        adj_btn = panel.findChild(QPushButton, "side_panel.saved_card.adjust")
        assert adj_btn is not None
        adj_btn.click()
        qapp.processEvents()
        assert panel.save_strip is not None
        assert panel.save_strip.state.clip_span() == (1200, 4500)
        panel.save_strip.save_button.click()
        qapp.processEvents()
        after_panel = learner.vocabulary.sentence(saved.id)
        assert after_panel is not None
        assert (after_panel.clip_start_ms, after_panel.clip_end_ms) == (1200, 4500)

        rec.stop("app")
        rec.drain()
        raw_flac = rec.sentence_flac(saved.id)
        assert raw_flac is not None
        decoded, sr = sf.read(io.BytesIO(raw_flac), dtype="float32")
        dur_ms = round(len(decoded) / sr * 1000)
        assert abs(dur_ms - (4500 - 1200)) <= 60

        cap = windows.windows["app"]
        transcripts.side_panels.toggle("app")
        tw = transcripts.side_panels.shown[cap]
        tw.select_tab("transcript")
        assert tw is not None
        qapp.processEvents()
        tw_lines = [ln for ln in tw.model.all_lines if not ln.live]
        tw_strip = open_side_panel_strip(tw, line_key=tw_lines[1].key)
        assert tw_strip is not None
        assert tw_strip.state.clip_span() == (1200, 4500)
        tw_strip.cancel()
        qapp.processEvents()


def test_30_deleted_session_real_sqlite_history_refresh_and_playback(
    qapp: QApplication, session_audio: SessionAudio, clip_store: ClipStore
) -> None:
    sid = "sess-deleted-30"
    history = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = _session_header(sid)
    history.add_lines(header, _sample_session_lines(sid))

    rec = ClipRecorder(
        clip_store,
        session_audio=session_audio,
        clock=lambda: 0.0,
        label_of=lambda _: "Video",
    )
    learner = _MemoryLearning()
    _save_with_owned_clip(learner, clip_store, sid)

    # Delete a session and let the undo period expire before checking the recording.
    deleted = history.delete_session_for_undo(sid)
    assert deleted is not None
    history.complete_audio_deletion(sid)
    assert not history.audio_deletion_pending(sid)

    speaker, line_speaker, has_clip = _recorded_playback(
        learner, rec, session_audio, history
    )
    seen_targets: list[PlaybackTarget] = []
    real_resolver = line_speaker.recording_resolver
    assert real_resolver is not None

    def _observe(target: PlaybackTarget) -> RecordingSlice | None:
        seen_targets.append(target)
        return real_resolver(target)

    line_speaker.recording_resolver = _observe

    panel = SavedSentences(lambda: learner.vocabulary, language="en")
    panel.history_lines = history
    panel.use_clips(has_clip, line_speaker)
    panel.show()
    qapp.processEvents()
    try:
        # SavedSentences.refresh() must not crash with HistoryIntegrityError and must detect the owned clip.
        panel.refresh()
        qapp.processEvents()
        assert len(panel._row_list) == 1
        row = panel._row_list[0]
        assert row.has_clip

        # Row Play plays the owned clip without raising HistoryIntegrityError.
        row.play.click()
        qapp.processEvents()
        assert len(speaker.clips_played) == 1
        assert speaker.spoken == []
        line_speaker.stop()

        # Adjust Play on initial selection plays owned clip and omits fallback LineRef.
        row.adjust.click()
        qapp.processEvents()
        strip = panel.save_strip
        assert strip is not None
        assert strip.state.touched_lines()[0].from_sentence_fallback
        seen_targets.clear()
        strip.play_button.click()
        qapp.processEvents()
        assert seen_targets and seen_targets[-1].line_ref is None
        assert len(speaker.clips_played) == 2
        assert speaker.spoken == []
        line_speaker.stop()

        # Adjust Play after trimming falls back cleanly to TTS and omits fallback LineRef.
        assert strip.state.move_start(1)
        seen_targets.clear()
        strip.play_button.click()
        qapp.processEvents()
        assert seen_targets and seen_targets[-1].line_ref is None
        assert len(speaker.clips_played) == 2
        assert speaker.spoken == [("by chance I ran", "en")]
    finally:
        panel.close_save_strip()
        panel.close()
        rec.close()
        learner.close()
        history.close()


def test_31_side_panel_deduplicates_saved_cards_and_syncs_occurrences_on_adjust(
    qapp: QApplication,
) -> None:
    with (
        closing(_MemoryLearning()) as learner,
        _caption_hosts(learner) as (windows, transcripts),
    ):
        windows.set_captioned([("app", APP)])
        captions = (
            ("c-1", "Hello everyone."),
            ("c-2", "Yesterday at a cafe by chance"),
            ("c-3", "I ran into my ex."),
            ("c-4", "Then we talked for hours."),
        )
        for cid, text in captions:
            upd = _make_caption_update(cid, text, text)
            windows.apply(upd)
            transcripts.apply(upd)
        qapp.processEvents()

        cap_win = windows.windows["app"]
        finished = cap_win._finished_lines()
        assert len(finished) == 4

        # Save single-caption sentence (c-1).
        cap_win._set_hovered_line(finished[0].key)
        cap_win.line_save_button.click()
        qapp.processEvents()
        assert cap_win.save_strip is not None
        QTest.keyClick(cap_win.save_strip, Qt.Key.Key_Return)
        qapp.processEvents()

        # Save two-caption sentence ([c-2, c-3]).
        cap_win._set_hovered_line(finished[1].key)
        cap_win.line_save_button.click()
        qapp.processEvents()
        assert cap_win.save_strip is not None
        assert len(cap_win.save_strip.state.touched_lines()) == 2
        QTest.keyClick(cap_win.save_strip, Qt.Key.Key_Return)
        qapp.processEvents()

        assert len(learner.vocabulary.sentences) == 2
        multi_sentence = next(
            s for s in learner.vocabulary.sentences if "cafe" in s.original
        )

        # Open SidePanel -> Saved tab: 2 distinct sentences must render 2 SavedCards and "Saved (2)".
        panel = _open_side_panel(qapp, cap_win)
        _select_saved_tab(qapp, panel)

        panel_lines = [ln for ln in panel.model.all_lines if not ln.live]
        assert len(panel_lines) == 4
        l1, l2, l3, l4 = panel_lines
        # All three saved caption lines remain bookmarked on canvas.
        assert panel.canvas.is_bookmarked(l1)
        assert panel.canvas.is_bookmarked(l2)
        assert panel.canvas.is_bookmarked(l3)
        assert not panel.canvas.is_bookmarked(l4)
        # Saved tab deduplicates by (vocab, sentence_id).
        assert len(panel.saved_cards) == 2
        assert panel.tabs["saved"].text() == "Saved (2)"

        # Expand the 2-caption sentence onto l4 via SidePanel Adjust -> l4 becomes bound in _saved_occurrences.
        multi_card = next(card for card in panel.saved_cards if card.line.key == l2.key)
        adj_btn = multi_card.findChild(QPushButton, "side_panel.saved_card.adjust")
        assert adj_btn is not None
        adj_btn.click()
        qapp.processEvents()
        assert panel.save_strip is not None
        panel.save_strip.next_line_button.click()
        panel.save_strip.save_button.click()
        qapp.processEvents()

        assert panel.canvas._saved_occurrences.get(saved_key(l4)) == (
            learner.vocabulary,
            multi_sentence.id,
        )
        assert saved_key(l2) in panel.canvas._saved_occurrences
        assert saved_key(l3) in panel.canvas._saved_occurrences
        assert len(panel.saved_cards) == 2
        assert panel.tabs["saved"].text() == "Saved (2)"

        # Shrink off l2 via SidePanel Adjust -> l2 is removed while l3 and l4 stay bound.
        multi_card2 = next(
            card for card in panel.saved_cards if card.line.key == l2.key
        )
        adj_btn2 = multi_card2.findChild(QPushButton, "side_panel.saved_card.adjust")
        assert adj_btn2 is not None
        adj_btn2.click()
        qapp.processEvents()
        assert panel.save_strip is not None
        l3_first_word = next(
            ln.words[0].index
            for ln in panel.save_strip.state.lines
            if ln.line_key == l3.key
        )
        panel.save_strip.state.set_start(l3_first_word)
        panel.save_strip.save_button.click()
        qapp.processEvents()

        assert saved_key(l2) not in panel.canvas._saved_occurrences
        assert panel.canvas._saved_occurrences.get(saved_key(l3)) == (
            learner.vocabulary,
            multi_sentence.id,
        )
        assert panel.canvas._saved_occurrences.get(saved_key(l4)) == (
            learner.vocabulary,
            multi_sentence.id,
        )
        assert len(panel.saved_cards) == 2
        assert panel.tabs["saved"].text() == "Saved (2)"


def test_32_translation_only_edit_leaves_edited_text_none_and_keeps_reset() -> None:
    state = _translated_selection("s-l1-3242", "Yesterday at a cafe")
    state.apply_selection_edit("Yesterday at a cafe", "Better translation")
    payload = state.build_save_payload()
    assert payload.original == "Yesterday at a cafe"
    assert payload.translation == "Better translation"
    assert payload.edited_text is None

    with closing(_MemoryLearning()) as learner:
        saved = commit_strip_save(learner.vocabulary, payload)
        assert saved.edited_text is None
        assert saved.edited
        assert saved.translation == "Better translation"
        assert saved.heard_translation == "Heard translation"

        restored = learner.vocabulary.restore_as_heard(saved.id)
        assert restored.original == "Yesterday at a cafe"
        assert restored.translation == "Heard translation"
        assert restored.edited_text is None
        assert not restored.edited

        # Editing the original side still records edited_text.
        state.apply_selection_edit("Yesterday at a coffee shop", "Better translation")
        orig_payload = state.build_save_payload()
        assert orig_payload.edited_text == "Yesterday at a coffee shop"


def test_33_multicaption_inline_edit_preserves_and_replaces_translations(
    qapp: QApplication,
) -> None:
    sid = "sess-p33-m1"
    history = SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    header = _session_header(sid)
    session_lines = [
        SessionLine(
            session_id=sid,
            number=1,
            at="2026-12-15T04:00:01Z",
            original="Yesterday at a calf",
            translation="T1",
            spoken_language="en",
            source_id="app",
            start_ms=0,
            end_ms=1500,
        ),
        SessionLine(
            session_id=sid,
            number=2,
            at="2026-12-15T04:00:02Z",
            original="I ran into my ex.",
            translation="T2",
            spoken_language="en",
            source_id="app",
            start_ms=1600,
            end_ms=3000,
        ),
    ]
    history.add_lines(header, session_lines)
    learner = _MemoryLearning()
    saved = learner.vocabulary.save_sentence(
        (
            SentencePart("Yesterday at a calf", "T1"),
            SentencePart("I ran into my ex.", "T2"),
        ),
        "Yesterday at a calf I ran into my ex.",
        "T1 T2",
        "en",
        session_id=sid,
        line_number=1,
        spoken_language="en",
        start_line_id="1",
        start_word_index=0,
        end_line_id="2",
        end_word_index=4,
        clip_start_ms=0,
        clip_end_ms=3000,
    )
    page = _show_session_page(qapp, history, header, learner, saved)
    try:
        # Original-only typo fix (untouched edit_translation) across 2 captions.
        assert page.open_at_line(1)
        qapp.processEvents()
        page.adjust_line.click()
        qapp.processEvents()
        assert page.save_strip is not None
        assert page.save_strip.state.translation_display()[0] == "T1 T2"

        page.save_strip.open_inline_edit()
        assert page.save_strip.edit_translation.text() == "T1 T2"
        page.save_strip.edit_original.setText("Yesterday at a cafe I ran into my ex.")
        page.save_strip.edit_apply_button.click()
        qapp.processEvents()

        assert page.save_strip.state.translation_display()[0] == "T1 T2"
        typo_payload = page.save_strip.state.build_save_payload()
        assert typo_payload.translation == "T1 T2"
        assert typo_payload.edited_text == "Yesterday at a cafe I ran into my ex."

        rows_typo = {
            r.number: r
            for r in history.lines_for_refs([LineRef(sid, 1), LineRef(sid, 2)])
        }
        assert rows_typo[1].corrected_translation == "T1"
        assert rows_typo[2].corrected_translation == "T2"
        assert not rows_typo[2].has_edit

        # Esc must restore the heard state in History.
        QTest.keyClick(page.save_strip, Qt.Key.Key_Escape)
        qapp.processEvents()
        rows_clean = {
            r.number: r
            for r in history.lines_for_refs([LineRef(sid, 1), LineRef(sid, 2)])
        }
        assert not rows_clean[1].has_edit
        assert not rows_clean[2].has_edit

        # Custom translation edit without changing original -> Esc reverts both lines.
        page.adjust_line.click()
        qapp.processEvents()
        assert page.save_strip is not None
        page.save_strip.open_inline_edit()
        page.save_strip.edit_translation.setText("Custom T")
        page.save_strip.edit_apply_button.click()
        qapp.processEvents()

        assert page.save_strip.state.translation_display()[0] == "Custom T"
        custom_payload = page.save_strip.state.build_save_payload()
        assert custom_payload.translation == "Custom T"
        assert custom_payload.edited_text is None

        rows_custom = {
            r.number: r
            for r in history.lines_for_refs([LineRef(sid, 1), LineRef(sid, 2)])
        }
        assert rows_custom[1].has_edit
        assert rows_custom[2].has_edit
        assert rows_custom[1].corrected_translation == "Custom T"
        assert rows_custom[2].corrected_translation == ""

        QTest.keyClick(page.save_strip, Qt.Key.Key_Escape)
        qapp.processEvents()
        rows_reverted = {
            r.number: r
            for r in history.lines_for_refs([LineRef(sid, 1), LineRef(sid, 2)])
        }
        assert not rows_reverted[1].has_edit
        assert not rows_reverted[2].has_edit
        assert rows_reverted[1].corrected_translation == "T1"
        assert rows_reverted[2].corrected_translation == "T2"

        # Commit custom translation edit via Save -> verify edited_text=None & Reset restores "T1 T2".
        page.adjust_line.click()
        qapp.processEvents()
        assert page.save_strip is not None
        page.save_strip.open_inline_edit()
        page.save_strip.edit_translation.setText("Custom T")
        page.save_strip.edit_apply_button.click()
        qapp.processEvents()
        page.save_strip.save_button.click()
        qapp.processEvents()

        updated = learner.vocabulary.sentence(saved.id)
        assert updated is not None
        assert updated.translation == "Custom T"
        assert updated.edited_text is None
        assert updated.edited
        assert updated.heard_translation == "T1 T2"

        restored = learner.vocabulary.restore_as_heard(saved.id)
        assert restored.translation == "T1 T2"
        assert restored.original == "Yesterday at a calf I ran into my ex."
        assert restored.edited_text is None
        assert not restored.edited

        # Explicit newline-split translation distributes per touched line.
        strip_lines = build_strip_lines_from_session(
            session_lines, translation_language="en"
        )
        nl_state = SaveStripState(strip_lines, 0, strip_lines[-1].words[-1].index)
        nl_state.apply_selection_edit(
            "Yesterday at a calf I ran into my ex.", "New T1\nNew T2"
        )
        assert nl_state.lines[0].translation == "New T1"
        assert nl_state.lines[1].translation == "New T2"
        assert nl_state.translation_display()[0] == "New T1 New T2"
    finally:
        page.close()
        learner.close()
        history.close()


def test_save_strip_play_surfaces_no_voice_feedback_when_unavailable(
    qapp: QApplication,
) -> None:
    from polyglotic_desktop.ui_next.kit.toast import current_toast

    lines = build_strip_lines_from_session(
        [
            SessionLine(
                "s1",
                1,
                "",
                "Hello world.",
                "Hola mundo.",
                spoken_language="en",
                start_ms=None,
                end_ms=None,
            )
        ]
    )
    state = SaveStripState(lines, 0, lines[0].words[-1].index)

    # Without a LineSpeaker at all, Play shows feedback instead of failing silently.
    no_speaker = SaveStripWidget(state, line_speaker=None)
    no_speaker.show()
    qapp.processEvents()
    try:
        assert not no_speaker.play_selection()
        assert no_speaker.play_button.toolTip()
        toast = current_toast()
        assert toast is not None and toast.isVisible()
    finally:
        no_speaker.close()

    # With a LineSpeaker that has no matching voice, Play explains the missing voice.
    fake_speaker = _FakeSpeaker()
    silent = LineSpeaker(fake_speaker, lambda _lang: None, pc_voice_noticed=True)
    strip = SaveStripWidget(state, line_speaker=silent)
    strip.show()
    qapp.processEvents()
    try:
        assert not strip.play_selection()
        assert strip.play_button.toolTip()
        assert "voice" in strip.play_button.toolTip().lower()
        toast = current_toast()
        assert toast is not None and toast.isVisible()
    finally:
        strip.close()

    # Stopping an active playback does NOT raise a no-voice error tooltip.
    class _HeldSpeaker(_FakeSpeaker):
        def say(
            self,
            text: str,
            voice: Voice,
            rate: float,
            sounding: Sounding,
            ended: Ended,
        ) -> None:
            self.spoken.append((text, voice.language))
            sounding(0.0, 0.5)

    active_speaker = _HeldSpeaker()
    voiced = LineSpeaker(
        active_speaker,
        lambda lang: Voice("en-voice", "English", lang or "en"),
        pc_voice_noticed=True,
    )
    playing = SaveStripWidget(state, line_speaker=voiced)
    playing.show()
    qapp.processEvents()
    try:
        assert playing.play_selection()
        assert not playing.play_selection()  # stops active playback
        assert playing.play_button.toolTip() == ""
    finally:
        playing.close()


def test_edge_autoscroll_step_bounds() -> None:
    from polyglotic_desktop.ui_next.save_strip import edge_autoscroll_step

    assert edge_autoscroll_step(60.0, 120.0) == 0
    assert edge_autoscroll_step(24.0, 120.0) == 0
    assert edge_autoscroll_step(96.0, 120.0) == 0
    assert edge_autoscroll_step(0.0, 120.0) == -16
    assert edge_autoscroll_step(-50.0, 120.0) == -16
    assert edge_autoscroll_step(120.0, 120.0) == 16
    assert edge_autoscroll_step(200.0, 120.0) == 16
    assert -16 <= edge_autoscroll_step(18.0, 120.0) <= -4
    assert 4 <= edge_autoscroll_step(102.0, 120.0) <= 16
    assert edge_autoscroll_step(50.0, 0.0) == 0
    # Tiny viewport clamps edge zone to half height without crashing.
    assert edge_autoscroll_step(10.0, 20.0) == 0
    assert edge_autoscroll_step(0.0, 20.0) == -16
    assert edge_autoscroll_step(20.0, 20.0) == 16


def _lazy_ten_line_strip() -> tuple[SaveStripWidget, list[int]]:
    from polyglotic_desktop.ui_next.views.save_strip import (
        StripLine,
        reindex_strip_lines,
    )

    def make_line(idx: int) -> StripLine:
        text = f"Sentence {idx} has several clear spoken words."
        row = SessionLine(
            "lazy-drag",
            idx + 1,
            "2026-01-01T00:00:00+00:00",
            text,
            f"Translation {idx}",
            start_ms=idx * 2000,
            end_ms=idx * 2000 + 1800,
        )
        return build_strip_lines_from_session([row])[0]

    before_cursor = [3]
    after_cursor = [6]
    loads: list[int] = []

    def load_before(count: int) -> list[StripLine]:
        out: list[StripLine] = []
        for _ in range(count):
            if before_cursor[0] < 0:
                break
            loads.append(before_cursor[0])
            out.insert(0, make_line(before_cursor[0]))
            before_cursor[0] -= 1
        return out

    def load_after(count: int) -> list[StripLine]:
        out: list[StripLine] = []
        for _ in range(count):
            if after_cursor[0] > 9:
                break
            loads.append(after_cursor[0])
            out.append(make_line(after_cursor[0]))
            after_cursor[0] += 1
        return out

    initial = reindex_strip_lines([make_line(4), make_line(5)])
    state = SaveStripState(
        initial,
        initial[0].words[0].index,
        initial[0].words[-1].index,
        load_before=load_before,
        load_after=load_after,
    )
    return SaveStripWidget(state), loads


def test_drag_end_into_bottom_edge_autoscrolls_and_expands_one_step_per_cooldown(
    qapp: QApplication,
) -> None:
    strip, _loads = _lazy_ten_line_strip()
    strip.resize(340, 260)
    strip.show()
    qapp.processEvents()
    try:
        bar = strip.word_bar
        scroll = bar._scroll
        vbar = scroll.verticalScrollBar()
        now = [10.0]
        bar._monotonic = lambda: now[0]
        assert bar._drag_context_range is None
        initial_line_count = len(strip.state.lines)

        QTest.mousePress(
            bar, Qt.MouseButton.LeftButton, pos=bar._end_handle.center().toPoint()
        )
        # Move past bottom edge of viewport to trigger autoscroll.
        below_vp = bar._from_viewport_pos(
            QPointF(80.0, float(scroll.viewport().height()) + 20.0)
        )
        QTest.mouseMove(bar, below_vp.toPoint())
        assert bar._autoscroll_timer.isActive()

        # Tick before cooldown: scrolls down but does NOT expand context yet.
        now[0] = 10.10
        bar._on_autoscroll_tick()
        assert len(strip.state.lines) == initial_line_count

        # Drive scrollbar to bottom if needed, then cross one cooldown -> expands by 1 line only.
        for _ in range(40):
            if vbar.value() == vbar.maximum():
                break
            bar._on_autoscroll_tick()
        assert vbar.value() == vbar.maximum()
        assert len(strip.state.lines) == initial_line_count

        now[0] = 10.30
        bar._on_autoscroll_tick()
        assert len(strip.state.lines) == initial_line_count + 1

        # Multiple rapid ticks inside the next cooldown do NOT expand again.
        for dt in (10.35, 10.40, 10.50):
            now[0] = dt
            bar._on_autoscroll_tick()
        assert len(strip.state.lines) == initial_line_count + 1

        # Next cooldown expands by exactly one more line.
        for _ in range(40):
            if vbar.value() == vbar.maximum():
                break
            bar._on_autoscroll_tick()
        now[0] = 10.65
        bar._on_autoscroll_tick()
        assert len(strip.state.lines) == initial_line_count + 2

        # Moving back into the middle stops the autoscroll timer immediately.
        mid_vp = bar._from_viewport_pos(
            QPointF(80.0, float(scroll.viewport().height()) / 2.0)
        )
        QTest.mouseMove(bar, mid_vp.toPoint())
        assert not bar._autoscroll_timer.isActive()
    finally:
        strip.close_strip()
        assert not strip.word_bar._autoscroll_timer.isActive()


def test_drag_start_into_top_edge_prepends_with_scroll_anchor_and_stops_on_hide(
    qapp: QApplication,
) -> None:
    strip, _loads = _lazy_ten_line_strip()
    strip.resize(340, 260)
    strip.show()
    qapp.processEvents()
    try:
        bar = strip.word_bar
        scroll = bar._scroll
        vbar = scroll.verticalScrollBar()
        now = [20.0]
        bar._monotonic = lambda: now[0]

        # Move selection to the very first loaded line so top edge expansion prepends lazily.
        QTest.mousePress(
            bar, Qt.MouseButton.LeftButton, pos=bar._start_handle.center().toPoint()
        )
        above_vp = bar._from_viewport_pos(QPointF(80.0, -20.0))
        QTest.mouseMove(bar, above_vp.toPoint())
        assert bar._autoscroll_timer.isActive()

        for _ in range(40):
            if vbar.value() == vbar.minimum():
                break
            bar._on_autoscroll_tick()
        assert vbar.value() == vbar.minimum()
        # Move start to first visible word inside loaded line 0 so ensure_context prepends.
        first_word, first_rect = bar._word_rects[0]
        strip.state.set_start(first_word.index)
        anchor_key = (first_word.line_key, first_word.word_index)
        anchor_vp_y_before = bar._to_viewport_pos(first_rect.topLeft()).y()
        old_lines = len(strip.state.lines)

        now[0] = 20.35
        bar._on_autoscroll_tick()
        qapp.processEvents()
        assert len(strip.state.lines) == old_lines + 1
        # Scrollbar adjusted so the previously first word stays anchored in the viewport.
        anchor_rect_after = next(
            r for w, r in bar._word_rects if (w.line_key, w.word_index) == anchor_key
        )
        anchor_vp_y_after = bar._to_viewport_pos(anchor_rect_after.topLeft()).y()
        assert abs(anchor_vp_y_after - anchor_vp_y_before) <= 2.0

        # Hiding the widget stops the autoscroll timer immediately.
        assert bar._autoscroll_timer.isActive()
        bar.hide()
        assert not bar._autoscroll_timer.isActive()
    finally:
        strip.close_strip()
