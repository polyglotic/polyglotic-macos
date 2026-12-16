"""Failing-first tests for 3055: The Save Strip (save & edit across captions).

Covers all 12 core behaviors from projects/3055-save-strip/BRIEF.md plus the
exact-selection translation capability note and 3062 owned-clip integrity.
"""

from __future__ import annotations

import io
import json
import sqlite3
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import VERSION, SqliteLearningStore
from polyglotic_desktop.core.history.retention import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SentencePart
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
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ports.learning import StoredSentence, StoredSentencePart
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.line_actions import LineSpeaker
from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices
from polyglotic_desktop.ui_next.views.save_strip import (
    SENTENCE_PAUSE_GAP_MS,
    SaveStripState,
    align_edited_words,
    build_strip_lines_from_session,
    sentence_bounds,
)
from polyglotic_desktop.ui_next.views.transcript import (
    Transcript,
    TranscriptChoices,
    TranscriptEdit,
)

AT = datetime(2026, 12, 15, 4, 0, 0, tzinfo=UTC)
APP = SourceId("app")


class _FakeSpeaker:
    """In-memory Speaker/ClipSpeaker recording read-aloud and clip plays."""

    def __init__(self) -> None:
        self.spoken: list[tuple[str, str]] = []
        self.clips_played: list[int] = []
        self.stopped = 0

    def voices(self) -> list[Voice]:
        return [Voice("ko-voice", "Korean", "ko"), Voice("en-voice", "English", "en")]

    def say(
        self,
        text: str,
        voice: Voice,
        rate: float,
        sounding: Callable[[float, float], None],
        ended: Callable[[bool], None],
    ) -> None:
        self.spoken.append((text, voice.language))
        sounding(0.0, 0.5)
        ended(True)

    def play_clip(
        self,
        blocks: Callable[[], Iterator[tuple[bytes, int]]],
        sounding: Callable[[float, float], None],
        ended: Callable[[bool], None],
        fallback: tuple[str, Voice] | None = None,
    ) -> None:
        chunks = list(blocks())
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
        self.stopped += 1


class _MemoryLearning:
    """Minimal Learner wrapper backed by a real SqliteLearningStore."""

    def __init__(self, path: Path, language: str = "ko") -> None:
        self.store = SqliteLearningStore(path)
        self.language = language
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

    def knowledge_of(self, _language: str | None) -> None:
        return None

    def words_in(
        self, _text: str, _language: str | None = None, *, said: object = None
    ) -> tuple[Any, ...]:
        del said
        return ()

    def lookup(self, _text: str, _language: str | None) -> tuple[Any, ...]:
        return ()

    def has_dictionary(self, _language: object = None) -> bool:
        return False

    def word_at(self, _text: str, _index: int, _language: object = None) -> object:
        return None

    def close(self) -> None:
        self.store.close()


def _make_caption_update(
    cid: str,
    original: str,
    translation: str,
    *,
    at: datetime,
    language: str = "ko",
    target: str = "en",
) -> CaptionUpdate:
    del at
    return CaptionUpdate(
        source_id=APP,
        caption_id=CaptionId(cid),
        kind=CaptionKind.FINISHED,
        clauses=(
            Clause(
                original=original,
                translations={Language(target): translation},
            ),
        ),
        language=Language(language),
    )


def _sample_session_lines(session_id: str = "sess-1") -> list[SessionLine]:
    """Four captions matching save-strip.html: line 2 + line 3 form one sentence."""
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
    lines_spec: list[tuple[str, str, int]],
) -> CaptionWindow:
    win = CaptionWindow(
        "app",
        APP,
        WindowChoices(translate_into="en"),
        SourceLabel("Video", "#4dd0e1"),
        CaptionLook(),
        learner=learner,  # type: ignore[arg-type]
    )
    for idx, (orig, trans, sec) in enumerate(lines_spec, start=1):
        win._into_view(
            _make_caption_update(
                f"c-{idx}",
                orig,
                trans,
                at=AT + timedelta(seconds=sec),
                language="en",
                target="en",
            )
        )
    win.apply_changed(new_caption=True)
    win.resize(640, 420)
    win.show()
    qapp.processEvents()
    return win


# -- 1. Save on line 2 of a sentence split across lines 2 and 3 saves both lines ----


def test_01_save_on_line_2_of_split_sentence_saves_both_lines(
    qapp: QApplication, tmp_path: Path
) -> None:
    learner = _MemoryLearning(tmp_path / "learning.sqlite", language="en")
    try:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[
                ("Wait, listen up.", "Wait, listen.", 0),
                ("Yesterday at a cafe by chance", "Yesterday at a cafe", 2),
                ("I ran into my ex.", "I ran into my ex.", 3),
                ("But he said hi first.", "But he said hi.", 6),
            ],
        )
        try:
            finished = win._finished_lines()
            assert len(finished) == 4
            line2 = finished[1]
            win._set_hovered_line(line2.key)
            qapp.processEvents()

            win.line_save_button.click()
            qapp.processEvents()

            strip = win.save_strip
            assert strip is not None and strip.isVisible()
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
        finally:
            win.close()
    finally:
        learner.close()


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
    state = SaveStripState.from_bounds(lines, a, b)
    assert state.caption_count == 2
    assert state.selected_original() == "hello world this continues"


# -- 2. Handles trim start/end by words and extend into next caption ----------------


def test_02_handles_trim_start_and_end_by_words_and_extend_into_next_caption(
    qapp: QApplication,
) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    a, b = sentence_bounds(lines, anchor_line_index=1)
    state = SaveStripState.from_bounds(lines, a, b)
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


# -- 3. "+ line" works on both sides ------------------------------------------------


def test_03_plus_line_buttons_extend_both_sides(qapp: QApplication) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    a, b = sentence_bounds(lines, anchor_line_index=1)
    strip = SaveStripWidget(SaveStripState.from_bounds(lines, a, b))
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


# -- 4. Clip start/end equal selected words' times & 3062 owned clip reflects range -


def test_04_clip_start_end_equal_selected_words_times_and_owned_clip_reflects_range(
    tmp_path: Path,
) -> None:
    session_id = "sess-rec-4"
    rules = Retention(KeepFor.FOREVER)
    history = SqliteHistory(tmp_path / "history.sqlite", rules=rules, now=AT)
    sample_lines = _sample_session_lines(session_id)
    history.add_lines(
        SessionHeader(
            id=session_id,
            started_at=AT.isoformat(),
            ended_at=None,
            app_category="video",
            source_id="app",
            languages="en",
            title="Video",
            notes="",
            keep=True,
            clock_origin_at=AT.isoformat(),
        ),
        sample_lines,
    )

    # Write 9 seconds of real audio into SessionAudio for sess-rec-4.
    session_audio = SessionAudio(tmp_path / "session-audio")
    rate = 16_000
    pcm = (np.sin(2 * np.pi * 440.0 * np.arange(rate * 9) / rate) * 0.25).astype(
        np.float32
    )
    stretch = session_audio.open(session_id, "app", "Video", start_ms=0)
    stretch.write(pcm)
    stretch.close()

    clip_store = ClipStore(tmp_path / "clips.sqlite")
    recorder = ClipRecorder(clip_store, session_audio=session_audio)
    learner = _MemoryLearning(tmp_path / "learning.sqlite", language="en")
    owned = OwnedSentenceClips(
        recorder,
        lambda: history,
        lambda: (learner,),  # type: ignore[arg-type, return-value]
    )
    learner.vocabulary.sentence_clips = owned
    try:
        strip_lines = build_strip_lines_from_session(sample_lines)
        # Select words "cafe by chance" on line 2 (start_ms=1950, end_ms=2800).
        line2_words = strip_lines[1].words
        state = SaveStripState.from_bounds(
            strip_lines, line2_words[3].index, line2_words[5].index
        )
        assert state.clip_span() == (1950, 2800)

        payload = state.build_save_payload()
        saved = learner.vocabulary.save_sentence(
            payload.parts,
            payload.original,
            payload.translation,
            payload.translation_language,
            payload.session_id,
            payload.line_number,
            payload.language,
            start_line_id=payload.start_line_id,
            start_word_index=payload.start_word_index,
            end_line_id=payload.end_line_id,
            end_word_index=payload.end_word_index,
            clip_start_ms=payload.clip_start_ms,
            clip_end_ms=payload.clip_end_ms,
            edited_text=payload.edited_text,
            captions=payload.captions,
        )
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

        # Owned clip survives session audio disposal (3062 boundary).
        session_audio.delete(session_id)
        assert recorder.has(saved.id)
    finally:
        recorder.close()
        learner.close()
        history.close()


# -- 5. Unrecorded session uses read-aloud of exact text ----------------------------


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
        fake_speaker,  # type: ignore[arg-type]
        lambda lang: Voice("en-voice", "English", lang or "en"),
        pc_voice_noticed=True,
    )
    # Trim to "at a cafe I met".
    state = SaveStripState.from_bounds(unrecorded_lines, 1, 5)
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


# -- 6. Drag-select across two lines opens strip; plain click still opens LookupCard -


def test_06_drag_select_across_two_lines_opens_strip_and_plain_click_looks_up(
    qapp: QApplication, tmp_path: Path
) -> None:
    learner = _MemoryLearning(tmp_path / "learning.sqlite", language="en")
    try:
        transcript = Transcript(APP, Language("en"))
        transcript.apply(
            _make_caption_update(
                "d-1",
                "Yesterday at a cafe",
                "Yesterday at a cafe",
                at=AT,
                language="en",
            )
        )
        transcript.apply(
            _make_caption_update(
                "d-2",
                "I met my friend.",
                "I met my friend.",
                at=AT + timedelta(seconds=1),
                language="en",
            )
        )
        tw = TranscriptWindow(
            "app",
            transcript,
            SourceLabel("Video", "#4dd0e1"),
            TranscriptChoices(),
            learner=learner,  # type: ignore[arg-type]
        )
        tw.resize(640, 420)
        tw.show()
        tw.list.repaint()
        qapp.processEvents()
        try:
            assert len(tw.list.placed) >= 2
            line1, rect1 = tw.list.placed[0]
            line2, rect2 = tw.list.placed[1]
            # Plain click on line 1 should NOT open Save Strip.
            QTest.mouseClick(
                tw.list, Qt.MouseButton.LeftButton, pos=rect1.center().toPoint()
            )
            qapp.processEvents()
            assert tw.save_strip is None or not tw.save_strip.isVisible()

            # Drag across line 1 -> line 2 opens Save Strip with that selection.
            start_pt = QPointF(rect1.left() + 80.0, rect1.top() + 14.0)
            end_pt = QPointF(rect2.left() + 80.0, rect2.top() + 14.0)
            QTest.mousePress(tw.list, Qt.MouseButton.LeftButton, pos=start_pt.toPoint())
            QTest.mouseMove(tw.list, end_pt.toPoint())
            QTest.mouseRelease(tw.list, Qt.MouseButton.LeftButton, pos=end_pt.toPoint())
            qapp.processEvents()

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
        finally:
            tw.close()
    finally:
        learner.close()


# -- 7. Adjust updates in place with no duplicate -----------------------------------


def test_07_adjust_updates_in_place_with_no_duplicate(
    qapp: QApplication, tmp_path: Path
) -> None:
    session_id = "sess-adj-7"
    rules = Retention(KeepFor.FOREVER)
    history = SqliteHistory(tmp_path / "history.sqlite", rules=rules, now=AT)
    history.add_lines(
        SessionHeader(
            id=session_id,
            started_at=AT.isoformat(),
            ended_at=None,
            app_category="video",
            source_id="app",
            languages="en",
            title="Video",
            notes="",
            keep=True,
        ),
        _sample_session_lines(session_id),
    )

    learner = _MemoryLearning(tmp_path / "learning.sqlite", language="en")
    saved = learner.vocabulary.save_sentence(
        (
            SentencePart(
                "Yesterday at a cafe by chance", "Yesterday at a cafe by chance"
            ),
        ),
        "Yesterday at a cafe by chance",
        "Yesterday at a cafe by chance",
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


# -- 8. Edit in strip propagates to caption/transcript line edit and reverse --------


def test_08_edit_in_strip_propagates_to_transcript_and_reverse(
    qapp: QApplication, tmp_path: Path
) -> None:
    learner = _MemoryLearning(tmp_path / "learning.sqlite", language="en")
    try:
        transcript = Transcript(APP, Language("en"))
        transcript.apply(
            _make_caption_update(
                "e-1",
                "Yesterday at a calf",
                "Yesterday at a cafe",
                at=AT,
                language="en",
            )
        )
        tw = TranscriptWindow(
            "app",
            transcript,
            SourceLabel("Video", "#4dd0e1"),
            TranscriptChoices(),
            learner=learner,  # type: ignore[arg-type]
        )
        tw.resize(640, 420)
        tw.show()
        qapp.processEvents()
        try:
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

            # Reverse: edit via TranscriptEditing, then open strip -> strip shows edit!
            strip.close_strip()
            tw.list.editing._host.set_edit(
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
        finally:
            tw.close()
    finally:
        learner.close()


# -- 9. Added word gets sensible time span ------------------------------------------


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


# -- 10. Old saved sentences load unchanged after add-only SQLite migration ---------


def test_10_old_saved_sentences_load_unchanged_after_v16_migration(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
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
    store.save_sentence(legacy)
    store.close()

    # Downgrade DB back to v15 (drop v16 side table, set user_version = 15).
    db = sqlite3.connect(path)
    db.execute("DROP TABLE saved_sentence_spans")
    db.execute("PRAGMA user_version = 15")
    db.commit()
    db.close()

    # Reopen with v16 store: migrates add-only, legacy sentence loads unchanged!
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

    # Scrubbed from SQLite file on delete.
    assert b"Fixed sentence." not in path.read_bytes()


# -- 11. Esc cancels with nothing saved ---------------------------------------------


def test_11_esc_cancels_with_nothing_saved(qapp: QApplication, tmp_path: Path) -> None:
    learner = _MemoryLearning(tmp_path / "learning.sqlite", language="en")
    try:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[("Hello there", "Hello there", 0)],
        )
        try:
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
        finally:
            win.close()
    finally:
        learner.close()


# -- 12. Following pauses while open and resumes after strip closes -----------------


def test_12_following_pauses_while_open_and_resumes_after_close(
    qapp: QApplication, tmp_path: Path
) -> None:
    learner = _MemoryLearning(tmp_path / "learning.sqlite", language="en")
    try:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[
                ("First caption.", "First caption.", 0),
                ("Second caption.", "Second caption.", 2),
            ],
        )
        try:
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
        finally:
            win.close()
    finally:
        learner.close()


# -- 13. Exact-selection translation note & server capability hook ------------------


def test_13_exact_selection_translation_note_and_capability_hook(
    qapp: QApplication,
) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    # Trimmed selection (drop first word of line 2).
    state = SaveStripState.from_bounds(
        lines, lines[1].words[1].index, lines[2].words[-1].index
    )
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
        SaveStripState.from_bounds(
            lines, lines[1].words[1].index, lines[2].words[-1].index
        ),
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


# -- 14. SidePanel and SessionPage Adjust update in place with no duplicate ---------


def test_14_side_panel_and_session_page_adjust_update_in_place(
    qapp: QApplication, tmp_path: Path
) -> None:
    from PySide6.QtCore import QTimeZone
    from PySide6.QtWidgets import QPushButton
    from tools.recorded_captions import MIC

    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.placement import Rect
    from polyglotic_desktop.ui_next.views.sentences import saved_key

    # Part A: SidePanel Saved tab Adjust button.
    learner = _MemoryLearning(tmp_path / "panel-learning.sqlite", language="en")
    area = Rect(0, 0, 1920, 1040)
    windows = CaptionWindows(None, MIC, lambda: [area], learner=learner)  # type: ignore[arg-type]
    transcripts = Transcripts(windows, None, learner=learner)  # type: ignore[arg-type]
    try:
        windows.set_captioned([("app", APP)])
        u1 = _make_caption_update(
            "sp-1", "Yesterday at a cafe", "Yesterday at a cafe", at=AT, language="en"
        )
        u2 = _make_caption_update(
            "sp-2",
            "I ran into my ex.",
            "I ran into my ex.",
            at=AT + timedelta(seconds=1),
            language="en",
        )
        for upd in (u1, u2):
            windows.apply(upd)
            transcripts.apply(upd)
        cap_win = windows.windows["app"]
        cap_win._show_band(True)
        QTest.mouseClick(cap_win.buttons["transcript"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        host = cap_win.host or cap_win
        panel = host.findChild(SidePanel)
        assert panel is not None and panel.isVisible()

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
        panel.select_tab("saved")
        panel.refresh()
        qapp.processEvents()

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
    finally:
        transcripts.close()
        windows.close()
        learner.close()

    # Part B: SessionPage Adjust button.
    session_id = "sess-page-adj"
    rules = Retention(KeepFor.FOREVER)
    history = SqliteHistory(tmp_path / "sp-history.sqlite", rules=rules, now=AT)
    header = SessionHeader(
        id=session_id,
        started_at=AT.isoformat(),
        ended_at=(AT + timedelta(minutes=2)).isoformat(),
        app_category="video",
        source_id="app",
        languages="en",
        title="Video",
        notes="",
        keep=True,
    )
    history.add_lines(header, _sample_session_lines(session_id))
    sp_learner = _MemoryLearning(tmp_path / "sp-learning.sqlite", language="en")
    saved_sp = sp_learner.vocabulary.save_sentence(
        (
            SentencePart(
                "Yesterday at a cafe by chance", "Yesterday at a cafe by chance"
            ),
        ),
        "Yesterday at a cafe by chance",
        "Yesterday at a cafe by chance",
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
    page = SessionPage(
        history,
        header,
        saved_sentences=(saved_sp,),
        learner=sp_learner,  # type: ignore[arg-type]
        zone=QTimeZone(b"UTC"),
    )
    page.resize(900, 600)
    page.show()
    qapp.processEvents()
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


# -- 15. CaptionWindow drag-select opens strip while keeping Ctrl+C selection -------


def test_15_caption_window_drag_select_opens_strip_and_plain_click_keeps_lookup(
    qapp: QApplication, tmp_path: Path
) -> None:
    learner = _MemoryLearning(tmp_path / "cw-drag.sqlite", language="en")
    try:
        win = _make_caption_window(
            qapp,
            learner,
            lines_spec=[
                ("Yesterday at a cafe", "Yesterday at a cafe", 0),
                ("I ran into my ex.", "I ran into my ex.", 1),
            ],
        )
        try:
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
            drag(win, point(win, line1.key, SAID, 0), point(win, line2.key, SAID, 6))
            qapp.processEvents()

            assert win.save_strip is not None and win.save_strip.isVisible()
            assert win.save_strip.state.caption_count == 2
            assert win.save_strip.state.start_word.line_key == line1.key
            assert win.save_strip.state.end_word.line_key == line2.key
            assert win.held.selection is not None
        finally:
            win.close()
    finally:
        learner.close()


# -- 16. Mouse drag on WordStripBar handles crosses caption breaks ------------------


def test_16_word_strip_bar_mouse_drag_handles_move_across_caption_breaks(
    qapp: QApplication,
) -> None:
    lines = build_strip_lines_from_session(_sample_session_lines())
    state = SaveStripState.from_bounds(
        lines, lines[1].words[0].index, lines[1].words[-1].index
    )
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


# -- 17. Session deletion follows 3051 choice and preserves span on Undo ------------


def test_17_session_delete_follows_3051_choice_and_restores_span_on_undo(
    qapp: QApplication, tmp_path: Path
) -> None:
    from PySide6.QtCore import QTimer, QTimeZone
    from PySide6.QtWidgets import QCheckBox, QMessageBox

    from polyglotic_desktop.platform.clip_store import flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording
    from polyglotic_desktop.ui_next.history_page import HistoryPage
    from polyglotic_desktop.ui_next.toast import hide_toast

    rules = Retention(KeepFor.FOREVER)
    archive = SqliteHistory(tmp_path / "del-history.sqlite", rules=rules, now=AT)
    clip_store = ClipStore(tmp_path / "del-clips.sqlite")
    clips = ClipRecorder(clip_store, clock=lambda: 0.0, label_of=lambda _: "Video")
    learner = _MemoryLearning(tmp_path / "del-learning.sqlite", language="en")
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

    page = HistoryPage(
        archive,
        vocabulary=learner.vocabulary,
        now=AT,
        zone=QTimeZone(b"UTC"),
    )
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
        learner.close()
        archive.close()


# -- 18. Sentence bounds stop at language switch ------------------------------------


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


# -- 19–25. 3217/3220/3218 boundary-probe regression tests (H1–H4, M1–M4, L1–L2) ----


def _sine_pcm(seconds: float, rate: int = 16_000) -> np.ndarray:
    n = round(seconds * rate)
    return (np.sin(2 * np.pi * 440.0 * np.arange(n) / rate) * 0.25).astype(np.float32)


def test_19_multicaption_unsave_undo_preserves_owned_clip_and_allows_overlap(
    qapp: QApplication, tmp_path: Path
) -> None:
    """H1 (3217/3220 Probe 3): multi-caption Unsave/Undo never destroys owned clip & overlapping save commits."""
    from polyglotic_desktop.platform.clip_store import flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording
    from polyglotic_desktop.ui_next.views.sentences import saved_key

    cs = ClipStore(tmp_path / "p3_clips.sqlite")
    rec = ClipRecorder(cs, clock=lambda: 0.0, label_of=lambda _: "Video")
    learner = _MemoryLearning(tmp_path / "p3_learn.sqlite", language="en")
    learner.vocabulary.sentence_clips = rec

    win = _make_caption_window(
        qapp,
        learner,
        lines_spec=[
            ("Yesterday at a cafe", "Yesterday at a cafe", 0),
            ("I ran into my ex. How are you?", "I ran into my ex. How are you?", 1),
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

        cs.replace_recording(
            Recording(saved.id, "sess-p3", 1.0, ClipMode.SENTENCE, "Video", 0),
            [(0, flac((_sine_pcm(1.0) * 32767).astype(np.int16)))],
        )
        assert cs.has(saved.id)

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

        assert win.undo_unsave()
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(saved.id) is not None
        assert cs.has(saved.id)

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


def test_20_corrupt_optional_span_column_degrades_gracefully(tmp_path: Path) -> None:
    """M2 (3217/3220 Probe 1): corrupt optional saved_sentence_spans column never hides the saved sentence."""
    path = tmp_path / "p1_corrupt.sqlite"
    store = SqliteLearningStore(path)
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
    store.save_sentence(sent)
    store.close()

    db = sqlite3.connect(path)
    db.execute(
        "INSERT INTO saved_sentence_spans "
        "(sentence_id, start_line_id, start_word_index, end_line_id, end_word_index, "
        "clip_start_ms, clip_end_ms, edited_text) "
        "VALUES ('s-plain', '4', 'NOT_AN_INT', '4', 2, 100, 200, NULL)"
    )
    db.commit()
    db.close()

    reopened = SqliteLearningStore(path)
    try:
        loaded = reopened.saved_sentences()
        assert len(loaded) == 1
        assert loaded[0].id == "s-plain"
        assert loaded[0].original == "Legacy whole sentence."
        assert loaded[0].start_word_index is None
        assert loaded[0].end_word_index == 2
        assert loaded[0].clip_start_ms == 100
        assert loaded[0].clip_end_ms == 200
    finally:
        reopened.close()


def test_21_live_pending_span_replace_and_sentence_mode_adjust(tmp_path: Path) -> None:
    """M1 (3217/3220 Probe 2): _pending_spans honors replace=True & ClipMode.SENTENCE Adjust replaces without IntegrityError."""
    from polyglotic_desktop.platform.clip_store import flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording

    # Part A: live open ClipMode.SESSION pending-span replacement.
    sid = "sess-live-21a"
    rules = Retention(KeepFor.FOREVER)
    history = SqliteHistory(tmp_path / "p21a_hist.sqlite", rules=rules, now=AT)
    sample = _sample_session_lines(sid)
    history.add_lines(
        SessionHeader(
            sid,
            AT.isoformat(),
            None,
            "video",
            "app",
            "en",
            "Video",
            "",
            True,
            clock_origin_at=AT.isoformat(),
        ),
        sample,
    )
    sa = SessionAudio(tmp_path / "p21a_audio")
    cs = ClipStore(tmp_path / "p21a_clips.sqlite")
    recorder = ClipRecorder(
        cs, session_audio=sa, clock=lambda: 0.0, label_of=lambda _: "Video"
    )
    learner = _MemoryLearning(tmp_path / "p21a_learn.sqlite", language="en")
    owned = OwnedSentenceClips(
        recorder,
        lambda: history,
        lambda: (learner,),  # type: ignore[arg-type, return-value]
    )
    learner.vocabulary.sentence_clips = owned
    try:
        recorder.start(
            "app", "Video", ClipMode.SESSION, session_id=sid, session_origin=0.0
        )
        for sec in range(6):
            recorder.frame("app", float(sec), _sine_pcm(1.0))
        recorder.drain()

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
        cs.replace_recording(
            Recording(saved.id, sid, 1.0, ClipMode.SENTENCE, "Video", 0),
            [(0, flac((_sine_pcm(0.85) * 32767).astype(np.int16)))],
        )
        assert cs.has(saved.id)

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

    # Part B: ClipMode.SENTENCE (no SessionAudio) Adjust replaces existing owned clip.
    cs2 = ClipStore(tmp_path / "p21b_clips.sqlite")
    rec2 = ClipRecorder(
        cs2, session_audio=None, clock=lambda: 0.0, label_of=lambda _: "Video"
    )
    learner2 = _MemoryLearning(tmp_path / "p21b_learn.sqlite", language="en")
    owned2 = OwnedSentenceClips(
        rec2,
        lambda: None,
        lambda: (learner2,),  # type: ignore[arg-type, return-value]
    )
    learner2.vocabulary.sentence_clips = owned2
    try:
        rec2.start("app", "Video", ClipMode.SENTENCE, session_id="sess-21b")
        for sec in range(5):
            rec2.frame("app", float(sec), _sine_pcm(1.0))
        rec2.mark("app", "c-1", 0.5, 1.5)
        rec2.mark("app", "c-2", 1.6, 2.8)
        rec2.drain()

        saved2 = learner2.vocabulary.save_sentence(
            (SentencePart("hello world", "hello world"),),
            "hello world",
            "hello world",
            "en",
            spoken_language="en",
            captions=(("app", "c-1"),),
        )
        rec2.drain()
        before_flac = rec2.sentence_flac(saved2.id)
        assert before_flac is not None
        before_dur = round(
            len(sf.read(io.BytesIO(before_flac), dtype="float32")[0]) / 16000 * 1000
        )

        learner2.vocabulary.adjust_sentence(
            saved2.id,
            (
                SentencePart("hello world", "hello world"),
                SentencePart("second line", "second line"),
            ),
            "hello world second line",
            "hello world second line",
            spoken_language="en",
            captions=(("app", "c-1"), ("app", "c-2")),
        )
        rec2.drain()
        after_flac = rec2.sentence_flac(saved2.id)
        assert after_flac is not None
        after_dur = round(
            len(sf.read(io.BytesIO(after_flac), dtype="float32")[0]) / 16000 * 1000
        )
        assert after_dur > before_dur + 500
    finally:
        rec2.close()
        learner2.close()


def test_22_deleted_session_adjust_preserves_text_clip_bounds_and_plays_owned_clip(
    qapp: QApplication, tmp_path: Path
) -> None:
    """H3 & M3a (3217/3220 Probe 5): deleted-session Adjust keeps full text, clip bounds, and plays owned clip."""
    from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
    from polyglotic_desktop.platform.clip_store import flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording
    from polyglotic_desktop.ui_next.save_strip import commit_strip_save
    from polyglotic_desktop.ui_next.save_strip_hosts import session_context_lines
    from polyglotic_desktop.ui_next.word_speech import WordSpeech

    sid = "sess-p22"
    cs = ClipStore(tmp_path / "p22_clips.sqlite")
    sa = SessionAudio(tmp_path / "p22_audio")
    rec = ClipRecorder(
        cs, session_audio=sa, clock=lambda: 0.0, label_of=lambda _: "Video"
    )
    learner = _MemoryLearning(tmp_path / "p22_learn.sqlite", language="en")
    owned = OwnedSentenceClips(
        rec,
        lambda: None,
        lambda: (learner,),  # type: ignore[arg-type, return-value]
    )
    learner.vocabulary.sentence_clips = owned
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

    strip_lines = session_context_lines(saved, None)
    state = SaveStripState.from_saved_sentence(strip_lines, saved)
    assert state.selected_original() == "cafe by chance I ran"
    assert state.clip_span() == (1950, 3500)

    speaker = _FakeSpeaker()
    word_speech = WordSpeech(speaker)  # type: ignore[arg-type]
    line_speaker = LineSpeaker(
        speaker,  # type: ignore[arg-type]
        lambda _l: Voice("en-voice", "English", "en"),
        pc_voice_noticed=True,
    )
    wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=word_speech,
        hush=lambda _a, _s: None,
        clips=rec,
        session_audio=sa,
        archive=None,
        every_learner=lambda: (learner,),  # type: ignore[arg-type, return-value]
    )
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


def test_23_live_and_sidepanel_archive_row_for_and_pending_playback(
    qapp: QApplication, tmp_path: Path
) -> None:
    """H4 & M3b (3217/3220 Probe 4 & 6b): archive_row_for preserves exact bounds & pending live playback uses clip_start/end_ms."""
    from PySide6.QtWidgets import QPushButton
    from tools.recorded_captions import MIC

    from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
    from polyglotic_desktop.ports.clips import ClipMode
    from polyglotic_desktop.ports.history import LineRef
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.placement import Rect
    from polyglotic_desktop.ui_next.views.sentence_playback import PlaybackTarget
    from polyglotic_desktop.ui_next.views.sentences import saved_key
    from polyglotic_desktop.ui_next.word_speech import WordSpeech

    sid = "sess-p23"
    rules = Retention(KeepFor.FOREVER)
    history = SqliteHistory(tmp_path / "p23_hist.sqlite", rules=rules, now=AT)
    sample = _sample_session_lines(sid)[:3]
    history.add_lines(
        SessionHeader(
            sid,
            AT.isoformat(),
            None,
            "video",
            "app",
            "en",
            "Video",
            "",
            True,
            clock_origin_at=AT.isoformat(),
        ),
        sample,
    )
    learner = _MemoryLearning(tmp_path / "p23_learn.sqlite", language="en")

    def lookup_row(ref: LineRef) -> SessionLine | None:
        rows = history.open_at(ref.session_id, ref.line_number, limit=1)
        return rows[0] if rows and rows[0].number == ref.line_number else None

    win = _make_caption_window(
        qapp,
        learner,
        lines_spec=[(sl.original, sl.translation, i) for i, sl in enumerate(sample)],
    )
    line_map = {"c-1": LineRef(sid, 1), "c-2": LineRef(sid, 2), "c-3": LineRef(sid, 3)}
    win.line_for = lambda cid: line_map.get(str(cid))
    win.archive_row_for = lookup_row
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

    # SidePanel Adjust preserves exact clip bounds when panel.recordings is set.
    learner2 = _MemoryLearning(tmp_path / "p23_panel.sqlite", language="en")
    area = Rect(0, 0, 1920, 1040)
    windows = CaptionWindows(None, MIC, lambda: [area], learner=learner2)  # type: ignore[arg-type]
    transcripts = Transcripts(windows, None, learner=learner2)  # type: ignore[arg-type]
    try:
        windows.set_captioned([("app", APP)])
        for i, sl in enumerate(sample[1:], start=2):
            upd = _make_caption_update(
                f"sp-{i}",
                sl.original,
                sl.translation,
                at=AT + timedelta(seconds=i),
                language="en",
            )
            windows.apply(upd)
            transcripts.apply(upd)
        cap_win = windows.windows["app"]
        cap_win._show_band(True)
        QTest.mouseClick(cap_win.buttons["transcript"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        host = cap_win.host or cap_win
        panel = host.findChild(SidePanel)
        assert panel is not None
        panel.recordings = history
        sp_map = {"sp-2": LineRef(sid, 2), "sp-3": LineRef(sid, 3)}
        panel.canvas.line_for = lambda cid: sp_map.get(str(cid))
        line2 = panel.model.all_lines[0]
        saved_exact = learner2.vocabulary.save_sentence(
            (
                SentencePart(
                    "Yesterday at a cafe by chance", "Yesterday at a cafe by chance"
                ),
            ),
            "Yesterday at a cafe by chance",
            "Yesterday at a cafe by chance",
            "en",
            session_id=sid,
            line_number=2,
            spoken_language="en",
            start_line_id="2",
            start_word_index=0,
            end_line_id="2",
            end_word_index=5,
            clip_start_ms=1200,
            clip_end_ms=2800,
        )
        panel.canvas._saved_occurrences[saved_key(line2)] = (
            learner2.vocabulary,
            saved_exact.id,
        )
        panel.select_tab("saved")
        panel.refresh()
        qapp.processEvents()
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
    finally:
        transcripts.close()
        windows.close()
        learner2.close()

    # Pending live span playback uses sentence.clip_start_ms/end_ms.
    sa = SessionAudio(tmp_path / "p23_audio")
    cs = ClipStore(tmp_path / "p23_clips.sqlite")
    rec = ClipRecorder(
        cs, session_audio=sa, clock=lambda: 0.0, label_of=lambda _: "Video"
    )
    learner3 = _MemoryLearning(tmp_path / "p23_live.sqlite", language="en")
    owned3 = OwnedSentenceClips(
        rec,
        lambda: history,
        lambda: (learner3,),  # type: ignore[arg-type, return-value]
    )
    learner3.vocabulary.sentence_clips = owned3
    try:
        rec.start("app", "Video", ClipMode.SESSION, session_id=sid, session_origin=0.0)
        for sec in range(6):
            rec.frame("app", float(sec), _sine_pcm(1.0))
        rec.drain()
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

        speaker = _FakeSpeaker()
        word_speech = WordSpeech(speaker)  # type: ignore[arg-type]
        line_speaker = LineSpeaker(
            speaker,  # type: ignore[arg-type]
            lambda _l: Voice("en-voice", "English", "en"),
            pc_voice_noticed=True,
        )
        wire_sentence_playback(
            line_speaker=line_speaker,
            local_speaker=speaker,
            word_speech=word_speech,
            hush=lambda _a, _s: None,
            clips=rec,
            session_audio=sa,
            archive=history,
            every_learner=lambda: (learner3,),  # type: ignore[arg-type, return-value]
        )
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """M4 & L2 (3217/3220): SessionPage and SidePanel Adjust propagate inline edits and update _saved_sentence_lines."""
    from PySide6.QtCore import QTimeZone
    from PySide6.QtWidgets import QPushButton
    from tools.recorded_captions import MIC

    from polyglotic_desktop.ports.history import LineRef
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.placement import Rect
    from polyglotic_desktop.ui_next.views.sentences import saved_key

    # Part A: SessionPage Adjust inline edit propagates to archive + transcript, and prev_line updates _saved_sentence_lines.
    sid = "sess-p24"
    rules = Retention(KeepFor.FOREVER)
    history = SqliteHistory(tmp_path / "p24_hist.sqlite", rules=rules, now=AT)
    header = SessionHeader(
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
    history.add_lines(header, _sample_session_lines(sid))
    learner = _MemoryLearning(tmp_path / "p24_learn.sqlite", language="en")
    saved_sp = learner.vocabulary.save_sentence(
        (
            SentencePart(
                "Yesterday at a cafe by chance", "Yesterday at a cafe by chance"
            ),
        ),
        "Yesterday at a cafe by chance",
        "Yesterday at a cafe by chance",
        "en",
        session_id=sid,
        line_number=2,
        spoken_language="en",
        start_line_id="2",
        start_word_index=0,
        end_line_id="2",
        end_word_index=5,
        clip_start_ms=1200,
        clip_end_ms=2800,
    )
    page = SessionPage(
        history,
        header,
        saved_sentences=(saved_sp,),
        learner=learner,  # type: ignore[arg-type]
        zone=QTimeZone(b"UTC"),
    )
    page.resize(900, 600)
    page.show()
    qapp.processEvents()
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

        # Archive and SessionPage row updated immediately.
        (archived_row,) = history.lines_for_refs([LineRef(sid, 2)])
        assert archived_row.edited_original == "Yesterday at a coffee shop"

        # Expand start to line 1 and save -> _saved_sentence_lines updated to include 1 (not stale 2).
        page.save_strip.prev_line_button.click()
        page.save_strip.save_button.click()
        qapp.processEvents()
        assert 1 in page._saved_sentence_lines
        assert 2 not in page._saved_sentence_lines

        # Cancelling Adjust with Esc reverts uncommitted inline edits to the archive (L2).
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

    # Part B: SidePanel Adjust inline edit propagates to SidePanel transcript model.
    learner2 = _MemoryLearning(tmp_path / "p24_panel.sqlite", language="en")
    area = Rect(0, 0, 1920, 1040)
    windows = CaptionWindows(None, MIC, lambda: [area], learner=learner2)  # type: ignore[arg-type]
    transcripts = Transcripts(windows, None, learner=learner2)  # type: ignore[arg-type]
    try:
        windows.set_captioned([("app", APP)])
        upd = _make_caption_update(
            "sp-edit-1",
            "Yesterday at a calf",
            "Yesterday at a cafe",
            at=AT,
            language="en",
        )
        windows.apply(upd)
        transcripts.apply(upd)
        cap_win = windows.windows["app"]
        cap_win._show_band(True)
        QTest.mouseClick(cap_win.buttons["transcript"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        host = cap_win.host or cap_win
        panel = host.findChild(SidePanel)
        assert panel is not None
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
        panel.select_tab("saved")
        panel.refresh()
        qapp.processEvents()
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
    finally:
        transcripts.close()
        windows.close()
        learner2.close()
        history.close()


def test_25_strip_line_preserves_heard_translation_for_restore_as_heard(
    tmp_path: Path,
) -> None:
    """L1 (3217/3220): inline translation edits preserve heard_translation so restore_as_heard() restores both sides."""
    lines = build_strip_lines_from_session(
        [
            SessionLine(
                "s-l1",
                1,
                "",
                "Yesterday at a calf",
                "Heard translation",
                spoken_language="en",
                start_ms=0,
                end_ms=1000,
            )
        ],
        translation_language="en",
    )
    state = SaveStripState.from_bounds(lines, 0, len(lines[0].words) - 1)
    state.apply_selection_edit("Yesterday at a cafe", "Edited translation")
    payload = state.build_save_payload()

    learner = _MemoryLearning(tmp_path / "p25_learn.sqlite", language="en")
    try:
        from polyglotic_desktop.ui_next.save_strip import commit_strip_save

        saved = commit_strip_save(learner.vocabulary, payload)
        assert saved.original == "Yesterday at a cafe"
        assert saved.translation == "Edited translation"
        assert saved.heard_original == "Yesterday at a calf"
        assert saved.heard_translation == "Heard translation"

        restored = learner.vocabulary.restore_as_heard(saved.id)
        assert restored.original == "Yesterday at a calf"
        assert restored.translation == "Heard translation"
    finally:
        learner.close()


# -- 26–29. 3219/3240 re-review regression tests (M1, M2, L1, L2) -------------------


def test_26_deleted_session_adjust_preserves_edited_multipart_sentence_and_reset(
    tmp_path: Path,
) -> None:
    """M1 (3219 Probe 3b): deleted-session Adjust on an edited 2-part sentence preserves edits & Reset restores heard."""
    from polyglotic_desktop.ui_next.save_strip import commit_strip_save
    from polyglotic_desktop.ui_next.save_strip_hosts import session_context_lines

    learner = _MemoryLearning(tmp_path / "p26_learn.sqlite", language="en")
    try:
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
    finally:
        learner.close()


def test_27_esc_cancel_adjust_reverts_all_edited_lines_after_handle_move(
    qapp: QApplication, tmp_path: Path
) -> None:
    """M2 (3219 Probe 5): Esc cancel in Adjust reverts ALL edited lines even after handles move off a line."""
    from PySide6.QtCore import QTimeZone

    from polyglotic_desktop.ports.history import LineRef
    from polyglotic_desktop.ui_next.session_page import SessionPage

    sid = "sess-p27"
    history = SqliteHistory(
        tmp_path / "p27_hist.sqlite", rules=Retention(KeepFor.FOREVER), now=AT
    )
    header = SessionHeader(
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
    history.add_lines(header, _sample_session_lines(sid))
    learner = _MemoryLearning(tmp_path / "p27_learn.sqlite", language="en")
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """L1 & L2 (3219 Probe 2b/2c): TranscriptWindow Unsave/Undo and overlapping Save Strip prune _undo_keys."""
    from tools.recorded_captions import MIC

    from polyglotic_desktop.platform.clip_store import flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.placement import Rect
    from polyglotic_desktop.ui_next.views.sentences import saved_key

    cs = ClipStore(tmp_path / "p28_clips.sqlite")
    rec = ClipRecorder(cs, clock=lambda: 0.0, label_of=lambda _: "Video")
    learner = _MemoryLearning(tmp_path / "p28_learn.sqlite", language="en")
    learner.vocabulary.sentence_clips = rec
    area = Rect(0, 0, 1920, 1040)
    windows = CaptionWindows(None, MIC, lambda: [area], learner=learner)  # type: ignore[arg-type]
    transcripts = Transcripts(windows, None, learner=learner)  # type: ignore[arg-type]
    try:
        windows.set_captioned([("app", APP)])
        for i, text in enumerate(
            (
                "Yesterday at a cafe",
                "I ran into my ex. Then we talked",
                "for an hour straight.",
            ),
            start=1,
        ):
            upd = _make_caption_update(
                f"tw28-{i}", text, text, at=AT + timedelta(seconds=i), language="en"
            )
            windows.apply(upd)
            transcripts.apply(upd)
        transcripts.toggle("app")
        tw = transcripts.shown["app"]
        assert tw is not None
        qapp.processEvents()
        tw_lines = [ln for ln in tw.transcript.all_lines if not ln.live]
        t1, t2, t3 = tw_lines[0], tw_lines[1], tw_lines[2]

        # Save A across [t1, t2] and attach owned FLAC clip.
        strip_a = tw.open_save_strip_for_line(t1)
        assert strip_a is not None
        QTest.keyClick(strip_a, Qt.Key.Key_Return)
        qapp.processEvents()
        s_a = learner.vocabulary.sentences[0]
        cs.replace_recording(
            Recording(s_a.id, "sess-28", 1.0, ClipMode.SENTENCE, "Video", 0),
            [(0, flac((_sine_pcm(1.0) * 32767).astype(np.int16)))],
        )

        # Unsave A via t1 -> clears both t1 and t2; clicking t2 during Undo restores A + aliases + clip.
        assert tw.list.save_line(t1)
        qapp.processEvents()
        rec.drain()
        assert saved_key(t1) not in tw.list._saved_occurrences
        assert saved_key(t2) not in tw.list._saved_occurrences

        assert tw.list.save_line(t2)
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(s_a.id) is not None
        assert cs.has(s_a.id)
        assert saved_key(t1) in tw.list._saved_occurrences
        assert saved_key(t2) in tw.list._saved_occurrences

        # L1: Unsave A [t1, t2], save overlapping B [t2, t3], then immediately click t2 -> unsaves B, not Undo A.
        assert tw.list.save_line(t1)
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(s_a.id) is None

        strip_b = tw.open_save_strip_for_selection(
            t2.key, 18, t3.key, len("for an hour straight.")
        )
        assert strip_b is not None
        QTest.keyClick(strip_b, Qt.Key.Key_Return)
        qapp.processEvents()
        s_b = learner.vocabulary.sentences[0]
        assert s_b.id != s_a.id

        assert tw.list.save_line(t2)
        qapp.processEvents()
        rec.drain()
        assert learner.vocabulary.sentence(s_b.id) is None
        assert learner.vocabulary.sentence(s_a.id) is None
    finally:
        transcripts.close()
        windows.close()
        rec.close()
        learner.close()


def test_29_real_sidepanels_and_transcripts_archive_row_for_wiring(
    qapp: QApplication, tmp_path: Path
) -> None:
    """L2 (3219 Probe 4): real CaptionWindows/SidePanels/Transcripts archive_row_for wiring preserves clip bounds."""
    from PySide6.QtWidgets import QPushButton
    from tools.recorded_captions import MIC

    from polyglotic_desktop.ports.clips import ClipMode
    from polyglotic_desktop.ports.history import LineRef
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.placement import Rect

    sid = "sess-p29"
    history = SqliteHistory(
        tmp_path / "p29_hist.sqlite", rules=Retention(KeepFor.FOREVER), now=AT
    )
    sample = _sample_session_lines(sid)[:3]
    history.add_lines(
        SessionHeader(
            sid,
            AT.isoformat(),
            None,
            "video",
            "app",
            "en",
            "Video",
            "",
            True,
            clock_origin_at=AT.isoformat(),
        ),
        sample,
    )
    sa = SessionAudio(tmp_path / "p29_audio")
    cs = ClipStore(tmp_path / "p29_clips.sqlite")
    rec = ClipRecorder(
        cs, session_audio=sa, clock=lambda: 0.0, label_of=lambda _: "Video"
    )
    learner = _MemoryLearning(tmp_path / "p29_learn.sqlite", language="en")
    owned = OwnedSentenceClips(
        rec,
        lambda: history,
        lambda: (learner,),  # type: ignore[arg-type, return-value]
    )
    learner.vocabulary.sentence_clips = owned

    area = Rect(0, 0, 1920, 1040)
    windows = CaptionWindows(None, MIC, lambda: [area], learner=learner)  # type: ignore[arg-type]
    transcripts = Transcripts(windows, None, learner=learner)  # type: ignore[arg-type]

    # Wire only top-level CaptionWindows callbacks (matching main/__init__.py) — no hand-mocked win/panel attributes.
    line_map = {"c-1": LineRef(sid, 1), "c-2": LineRef(sid, 2), "c-3": LineRef(sid, 3)}
    windows.line_for = lambda cid: line_map.get(str(cid))

    def _archive_row_for(ref: LineRef) -> SessionLine | None:
        rows = history.open_at(ref.session_id, ref.line_number, limit=1)
        return rows[0] if rows and rows[0].number == ref.line_number else None

    windows.archive_row_for = _archive_row_for

    try:
        rec.start("app", "Video", ClipMode.SESSION, session_id=sid, session_origin=0.0)
        for sec in range(6):
            rec.frame("app", float(sec), _sine_pcm(1.0))
        rec.drain()

        windows.set_captioned([("app", APP)])
        for i, sl in enumerate(sample, start=1):
            upd = _make_caption_update(
                f"c-{i}",
                sl.original,
                sl.translation,
                at=AT + timedelta(seconds=i),
                language="en",
            )
            windows.apply(upd)
            transcripts.apply(upd)
        qapp.processEvents()

        # 1. CaptionWindow live multi-caption save via visible Save button.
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

        # 2. Real SidePanels wiring without hand-setting panel.recordings.
        cap_win._show_band(True)
        QTest.mouseClick(cap_win.buttons["transcript"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        host = cap_win.host or cap_win
        panel = host.findChild(SidePanel)
        assert panel is not None
        assert panel.recordings is None
        panel.select_tab("saved")
        panel.refresh()
        qapp.processEvents()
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

        # 3. Real Transcripts -> TranscriptWindow archive_row_for wiring.
        transcripts.toggle("app")
        tw = transcripts.shown["app"]
        assert tw is not None
        qapp.processEvents()
        tw_lines = [ln for ln in tw.transcript.all_lines if not ln.live]
        tw_strip = tw.open_save_strip_for_line(tw_lines[1])
        assert tw_strip is not None
        assert tw_strip.state.clip_span() == (1200, 4500)
        tw_strip.cancel()
        qapp.processEvents()
    finally:
        transcripts.close()
        windows.close()
        rec.close()
        learner.close()
        history.close()


# -- 30–32. 3242/3243 Carbon re-review regression tests (H1, M1, L1) ---------------


def test_30_deleted_session_real_sqlite_history_refresh_and_playback(
    qapp: QApplication, tmp_path: Path
) -> None:
    """H1 (3242): real SqliteHistory deletion + complete_audio_deletion must not crash SavedSentences.refresh() or Adjust Play."""
    from polyglotic_desktop.main.sentence_playback import wire_sentence_playback
    from polyglotic_desktop.platform.clip_store import flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording
    from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
    from polyglotic_desktop.ui_next.views.sentence_playback import (
        PlaybackTarget,
        RecordingSlice,
    )
    from polyglotic_desktop.ui_next.word_speech import WordSpeech

    sid = "sess-deleted-30"
    history = SqliteHistory(
        tmp_path / "p30_hist.sqlite", rules=Retention(KeepFor.FOREVER), now=AT
    )
    header = SessionHeader(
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
    history.add_lines(header, _sample_session_lines(sid))

    sa = SessionAudio(tmp_path / "p30_audio")
    cs = ClipStore(tmp_path / "p30_clips.sqlite")
    rec = ClipRecorder(
        cs, session_audio=sa, clock=lambda: 0.0, label_of=lambda _: "Video"
    )
    learner = _MemoryLearning(tmp_path / "p30_learn.sqlite", language="en")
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

    # Delete session through the real 3051 path and expire Undo audio deletion.
    deleted = history.delete_session_for_undo(sid)
    assert deleted is not None
    history.complete_audio_deletion(sid)
    assert not history.audio_deletion_pending(sid)

    speaker = _FakeSpeaker()
    word_speech = WordSpeech(speaker)  # type: ignore[arg-type]
    line_speaker = LineSpeaker(
        speaker,  # type: ignore[arg-type]
        lambda _l: Voice("en-voice", "English", "en"),
        pc_voice_noticed=True,
    )
    has_clip = wire_sentence_playback(
        line_speaker=line_speaker,
        local_speaker=speaker,
        word_speech=word_speech,
        hush=lambda _a, _s: None,
        clips=rec,
        session_audio=sa,
        archive=history,
        every_learner=lambda: (learner,),  # type: ignore[arg-type, return-value]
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
        # 1. SavedSentences.refresh() must not crash with HistoryIntegrityError and must detect the owned clip.
        panel.refresh()
        qapp.processEvents()
        assert len(panel._row_list) == 1
        row = panel._row_list[0]
        assert row.has_clip

        # 2. Row Play plays the owned clip without raising HistoryIntegrityError.
        row.play.click()
        qapp.processEvents()
        assert len(speaker.clips_played) == 1
        assert speaker.spoken == []
        line_speaker.stop()

        # 3. Adjust Play on initial selection plays owned clip and omits fallback LineRef.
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

        # 4. Adjust Play after trimming falls back cleanly to TTS and omits fallback LineRef.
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
    qapp: QApplication, tmp_path: Path
) -> None:
    """M1 (3242): SidePanel renders one SavedCard per distinct saved sentence and syncs _saved_occurrences on Adjust."""
    from PySide6.QtWidgets import QPushButton
    from tools.recorded_captions import MIC

    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.side_panel import SidePanel
    from polyglotic_desktop.ui_next.transcripts import Transcripts
    from polyglotic_desktop.ui_next.views.placement import Rect
    from polyglotic_desktop.ui_next.views.sentences import saved_key

    learner = _MemoryLearning(tmp_path / "p31_learn.sqlite", language="en")
    area = Rect(0, 0, 1920, 1040)
    windows = CaptionWindows(None, MIC, lambda: [area], learner=learner)  # type: ignore[arg-type]
    transcripts = Transcripts(windows, None, learner=learner)  # type: ignore[arg-type]
    try:
        windows.set_captioned([("app", APP)])
        captions = (
            ("c-1", "Hello everyone."),
            ("c-2", "Yesterday at a cafe by chance"),
            ("c-3", "I ran into my ex."),
            ("c-4", "Then we talked for hours."),
        )
        for idx, (cid, text) in enumerate(captions, start=1):
            upd = _make_caption_update(
                cid, text, text, at=AT + timedelta(seconds=idx), language="en"
            )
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
        cap_win._show_band(True)
        QTest.mouseClick(cap_win.buttons["transcript"], Qt.MouseButton.LeftButton)
        qapp.processEvents()
        host = cap_win.host or cap_win
        panel = host.findChild(SidePanel)
        assert panel is not None
        panel.select_tab("saved")
        panel.refresh()
        qapp.processEvents()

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
    finally:
        transcripts.close()
        windows.close()
        learner.close()


def test_32_translation_only_edit_leaves_edited_text_none_and_keeps_reset(
    tmp_path: Path,
) -> None:
    """L1 (3242): translation-only Save Strip edits keep edited_text=None while preserving translation and Reset."""
    from polyglotic_desktop.ui_next.save_strip import commit_strip_save

    lines = build_strip_lines_from_session(
        [
            SessionLine(
                "s-l1-3242",
                1,
                "",
                "Yesterday at a cafe",
                "Heard translation",
                spoken_language="en",
                start_ms=0,
                end_ms=1000,
            )
        ],
        translation_language="en",
    )
    state = SaveStripState.from_bounds(lines, 0, len(lines[0].words) - 1)
    state.apply_selection_edit("Yesterday at a cafe", "Better translation")
    payload = state.build_save_payload()
    assert payload.original == "Yesterday at a cafe"
    assert payload.translation == "Better translation"
    assert payload.edited_text is None

    learner = _MemoryLearning(tmp_path / "p32_learn.sqlite", language="en")
    try:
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
    finally:
        learner.close()


def test_33_multicaption_inline_edit_preserves_and_replaces_translations(
    qapp: QApplication, tmp_path: Path
) -> None:
    """M1 (3244): multi-caption inline Edit -> Apply preserves per-line translations and handles custom/reset/Esc."""
    from PySide6.QtCore import QTimeZone

    from polyglotic_desktop.ports.history import LineRef
    from polyglotic_desktop.ui_next.session_page import SessionPage

    sid = "sess-p33-m1"
    history = SqliteHistory(
        tmp_path / "p33_hist.sqlite", rules=Retention(KeepFor.FOREVER), now=AT
    )
    header = SessionHeader(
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
    learner = _MemoryLearning(tmp_path / "p33_learn.sqlite", language="en")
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
    try:
        # 1. Original-only typo fix (untouched edit_translation) across 2 captions.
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

        # Cancel case 1 via Esc so SqliteHistory returns cleanly to heard state.
        QTest.keyClick(page.save_strip, Qt.Key.Key_Escape)
        qapp.processEvents()
        rows_clean = {
            r.number: r
            for r in history.lines_for_refs([LineRef(sid, 1), LineRef(sid, 2)])
        }
        assert not rows_clean[1].has_edit
        assert not rows_clean[2].has_edit

        # 2. Custom translation edit without changing original -> Esc reverts both lines.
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

        # 3. Commit custom translation edit via Save -> verify edited_text=None & Reset restores "T1 T2".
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

        # 4. Explicit newline-split translation distributes per touched line.
        strip_lines = build_strip_lines_from_session(
            session_lines, translation_language="en"
        )
        nl_state = SaveStripState.from_bounds(
            strip_lines, 0, strip_lines[-1].words[-1].index
        )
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
