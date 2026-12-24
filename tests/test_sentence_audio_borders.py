"""Exercise sentence borders from selection through the media Anki reads."""

import io
import json
from collections.abc import Iterator
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from tests.learning.fakes import MemoryLearningStore
from tests.learning.test_sentences import vocabulary
from tests.sqlite_files import MemoryDatabase
from tests.test_anki_package import read_apkg
from tests.ui_next.history_seed import history_archive
from tests.ui_next.test_history_multi_delete_undo import memory_clips  # noqa: F401 - clip_store fixture

from polyglotic_desktop.adapters.anki_package import GenankiDeckWriter
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.learning.anki import deck_sentences, sentence_note
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.clip_limits import RECENT_SECONDS
from polyglotic_desktop.main.sentence_audio import (
    OwnedSentenceClips,
    attach_owned_clips,
)
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.save_strip import commit_strip_save
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    build_strip_lines_from_session,
)

RATE = 16_000
AT = "2026-12-01T00:00:00Z"
HEADER = SessionHeader("s", AT, AT, "video", "app", "en", "Test", "", True)
FIRST = SessionLine(
    "s",
    1,
    AT,
    "bright",
    "",
    spoken_language="en",
    source_id="app",
    start_ms=200,
    end_ms=1200,
)
LAST = replace(FIRST, number=2, original="blue", start_ms=1200, end_ms=2200)
PARTS = (SentencePart("bright"), SentencePart("blue"))
SAMPLES = np.arange(19_200) / RATE
TONES = np.concatenate(
    [np.sin(2 * np.pi * hz * SAMPLES) / 2 for hz in (400, 800)]
).astype("float32")
TONES.flags.writeable = False


@pytest.fixture
def recording(
    clip_store: ClipStore,
) -> Iterator[tuple[Vocabulary, ClipRecorder, SqliteHistory]]:
    vocab = vocabulary(MemoryLearningStore())
    with (
        closing(history_archive()) as history,
        closing(ClipRecorder(clip_store)) as clips,
    ):
        vocab.sentence_clips = OwnedSentenceClips(
            clips, lambda: history, lambda: (SimpleNamespace(vocabulary=vocab),)
        )
        yield vocab, clips, history


def _recorded(clips: ClipRecorder, database: MemoryDatabase) -> None:
    # Two legacy session blocks on the History clock, kept entirely in memory.
    clips.store.append(
        Recording("session", "s", 0, ClipMode.SESSION, "app", 0),
        [(0, flac(TONES[:19200])), (19200, flac(TONES[19200:]))],
    )
    with closing(database.connect()) as db, db:
        db.execute("UPDATE recordings SET history_origin_frame=0 WHERE id='session'")


def _strip(
    first: SessionLine, last: SessionLine, *, live: bool = False
) -> SaveStripState:
    lines = build_strip_lines_from_session([first, last])
    if live:
        lines = [
            replace(line, caption_id=key) for line, key in zip(lines, "ab", strict=True)
        ]
    return SaveStripState(lines, 0, lines[-1].words[-1].index)


def _decoded(data: bytes | None) -> np.ndarray:
    assert data is not None
    pcm, rate = sf.read(io.BytesIO(data), dtype="float32")
    assert rate == RATE
    for edge, hz in ((pcm[:1600], 400), (pcm[-1600:], 800)):
        assert abs(np.fft.rfft(edge)[hz // 10]) > 350
    return pcm


@pytest.mark.parametrize("missing", [0, 1])
def test_save_strip_multi_caption_partial_timings_does_not_truncate_clip_span(
    recording, missing: int
) -> None:
    vocab, clips, history = recording
    history.add_lines(HEADER, [FIRST, LAST])
    clips.set_clipping(True)
    clips.frame("app", 0, TONES)
    clips.mark("app", "a", 0.2, 1.2)
    clips.mark("app", "b", 1.2, 2.2)
    rows = [FIRST, LAST]
    rows[missing] = replace(rows[missing], start_ms=None, end_ms=None)
    state = _strip(*rows, live=True)
    assert state.clip_span() is None
    saved = commit_strip_save(vocab, state.build_save_payload())
    assert saved.clip_start_ms is saved.clip_end_ms is None
    clips.drain()
    assert len(_decoded(clips.sentence_flac(saved.id))) == 38_400


@pytest.mark.parametrize("end_id", ["2", "3", None])
def test_resolve_span_multi_caption_archive_covers_last_selected_line(
    recording, memory_database: MemoryDatabase, end_id: str | None
) -> None:
    vocab, clips, history = recording
    history.add_lines(HEADER, [FIRST, replace(LAST, number=int(end_id or "3"))])
    _recorded(clips, memory_database)
    saved = vocab.save_sentence(
        PARTS if end_id is None else (SentencePart("bright blue"),),
        "bright blue",
        "",
        session_id="s",
        line_number=1,
        end_line_id=end_id,
    )
    clips.drain()
    assert len(_decoded(clips.sentence_flac(saved.id))) == 38_400


@pytest.mark.parametrize("last", [None, replace(LAST, source_id="different")])
def test_missing_archive_endpoint_does_not_export_one_caption(
    recording, memory_database: MemoryDatabase, last: SessionLine | None
) -> None:
    vocab, clips, history = recording
    history.add_lines(HEADER, [FIRST, last] if last else [FIRST])
    _recorded(clips, memory_database)
    saved = vocab.save_sentence(
        PARTS, "bright blue", "", session_id="s", line_number=1, end_line_id="2"
    )
    clips.drain()
    assert clips.sentence_flac(saved.id) is None


def test_incomplete_session_cut_preserves_existing_audio(
    recording, memory_database: MemoryDatabase
) -> None:
    _, clips, _ = recording
    _recorded(clips, memory_database)
    clips.save_sentence_span("kept", "s", "app", 200, 2200)
    clips.drain()
    before = clips.sentence_flac("kept")
    assert len(_decoded(before)) == 38_400
    # The requested tail lies beyond the end of the session recording.
    clips.save_sentence_span("kept", "s", "app", 1200, 3400, replace=True)
    clips.drain()
    assert clips.sentence_flac("kept") == before


def test_adjust_expanded_selection_ignores_old_first_line_times(
    recording, memory_database: MemoryDatabase
) -> None:
    vocab, clips, history = recording
    history.add_lines(HEADER, [FIRST, LAST])
    _recorded(clips, memory_database)
    saved = vocab.save_sentence(
        PARTS[:1],
        "bright",
        "",
        session_id="s",
        line_number=1,
        clip_start_ms=200,
        clip_end_ms=1200,
    )
    clips.drain()
    vocab.adjust_sentence(
        saved.id,
        PARTS,
        "bright blue",
        "",
        end_line_id="2",
        captions=(("app", "a"), ("app", "b")),
    )
    clips.drain()
    assert len(_decoded(clips.sentence_flac(saved.id))) == 38_400


def test_exact_span_preserves_speech_border_margins_and_full_duration(
    recording, memory_database: MemoryDatabase
) -> None:
    vocab, clips, history = recording
    first = replace(
        FIRST,
        original="a bright",
        words_json=json.dumps(
            [
                {"original": [0, 1], "start_ms": 200, "end_ms": 250},
                {"original": [2, 8], "start_ms": 300, "end_ms": 1200},
            ]
        ),
    )
    last = replace(
        LAST,
        original="blue sky",
        words_json=json.dumps(
            [
                {"original": [0, 4], "start_ms": 1200, "end_ms": 2100},
                {"original": [5, 8], "start_ms": 2150, "end_ms": 2200},
            ]
        ),
    )
    history.add_lines(HEADER, [first, last])
    _recorded(clips, memory_database)
    state = _strip(first, last)
    state.set_start(1)
    state.set_end(2)
    assert state.clip_span() == (300, 2100)
    saved = commit_strip_save(vocab, state.build_save_payload())
    clips.drain()
    pcm = _decoded(clips.sentence_flac(saved.id))
    assert (saved.clip_start_ms, saved.clip_end_ms) == (300, 2100)
    assert len(pcm) == 28_800 + 2 * 256
    np.testing.assert_allclose(pcm, TONES[4800 - 256 : 33600 + 256], atol=1 / 32768)


@pytest.mark.parametrize(
    "window", ["live", "timed", "evicted", "partial", "pending", "gap"]
)
def test_anki_export_end_to_end_attaches_full_multi_caption_audio(
    recording, memory_database: MemoryDatabase, window: str
) -> None:
    vocab, clips, history = recording
    first, last = FIRST, LAST
    if window == "gap":
        first, last = replace(first, end_ms=900), replace(last, start_ms=1500)
    history.add_lines(HEADER, [first, last])
    clips.set_clipping(True)
    clips.frame("app", 0, TONES[:19200] if window == "pending" else TONES)
    if window in ("partial", "evicted"):
        _recorded(clips, memory_database)
        # Mark only after the ring has lost all or part of the first caption.
        clips.frame(
            "app", RECENT_SECONDS, TONES[:11200] if window == "partial" else TONES
        )
    clips.mark("app", "a", 0.2, 0.9 if window == "gap" else 1.2)
    clips.mark("app", "b", 1.5 if window == "gap" else 1.2, 2.2)
    if window == "pending":
        _recorded(clips, memory_database)
        clips.frame("app", RECENT_SECONDS, TONES[:11200])
    if window not in ("live", "timed"):
        first = replace(first, start_ms=None, end_ms=None)
    if window != "timed":
        last = replace(last, start_ms=None, end_ms=None)
    state = _strip(first, last, live=True)
    saved = commit_strip_save(vocab, state.build_save_payload())
    notes = deck_sentences([sentence_note(saved, [])], "en")
    attached = attach_owned_clips(clips, notes)
    package = read_apkg(
        GenankiDeckWriter().build([], sentences=attached), media_count=1
    )
    fields = package.notes[notes[0].guid]
    assert fields["Sentence"] == "bright blue"
    sounds = {f"[sound:{name}]": data for name, data in package.media.items()}
    pcm = _decoded(sounds[fields["SentenceAudio"]])
    assert len(pcm) == 38_400
    np.testing.assert_allclose(pcm, TONES, atol=1 / 32768)


def test_untimed_prefix_and_suffix_keep_their_text_and_audio_edges() -> None:
    first = replace(
        FIRST,
        original="a bright",
        words_json='[{"original":[2,8],"start_ms":400,"end_ms":1200}]',
    )
    last = replace(
        LAST,
        original="blue sky",
        words_json='[{"original":[0,4],"start_ms":1200,"end_ms":1800}]',
    )
    state = _strip(first, last)
    assert state.selected_original() == "a bright blue sky"
    assert state.clip_span() == (200, 2200)
    state.set_start(1)
    state.set_end(2)
    assert state.clip_span() == (400, 1800)


@pytest.mark.parametrize("edited", ["blue vivid sky", "blue"])
def test_edit_preserves_trimmed_selection_across_captions(edited: str) -> None:
    state = _strip(
        replace(FIRST, original="a bright"), replace(LAST, original="blue sky now")
    )
    state.set_start(1)
    state.set_end(3)
    before = state.clip_span()
    state.apply_selection_edit("bright\n" + edited)
    assert state.selected_original() == "bright " + edited
    assert state.clip_span() == before


@pytest.mark.parametrize("first_frame", [3200, 3201, 4800])
@pytest.mark.parametrize("archive", [True, False])
def test_strip_save_preserves_the_requested_start_when_capture_starts_late(
    recording, memory_database: MemoryDatabase, first_frame: int, archive: bool
) -> None:
    vocab, clips, history = recording
    history.add_lines(HEADER, [FIRST, LAST])
    if archive:
        _recorded(clips, memory_database)
    clips.set_clipping(True)
    clips.frame("app", first_frame / RATE, TONES[first_frame:])
    clips.mark("app", "a", 0.2, 1.2)
    clips.mark("app", "b", 1.2, 2.2)
    state = _strip(FIRST, replace(LAST, end_ms=None), live=True)
    saved = commit_strip_save(vocab, state.build_save_payload())
    notes = deck_sentences([sentence_note(saved, [])], "en")
    attached = attach_owned_clips(clips, notes)
    package = read_apkg(
        GenankiDeckWriter().build([], sentences=attached), media_count=1
    )
    fields = package.notes[notes[0].guid]
    sounds = {f"[sound:{name}]": data for name, data in package.media.items()}
    pcm = _decoded(sounds[fields["SentenceAudio"]])
    expected = TONES[first_frame:] if first_frame == 3200 or not archive else TONES
    np.testing.assert_allclose(pcm, expected, atol=1 / 32768)
