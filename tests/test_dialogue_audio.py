"""Follow the saved FLAC and its frame offsets through capture and History."""

import io
from collections.abc import Iterator
from contextlib import closing, nullcontext
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf
from tests import test_sentence_clip_coverage
from tests.learning.fakes import MemoryLearningStore
from tests.legacy_clips import seed_legacy_session
from tests.sqlite_files import disposable_directory
from tests.ui_next.history_seed import history_archive

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.main.sentence_audio import OwnedSentenceClips
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, ClipTiming, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.views.save_strip import (
    SaveStripState,
    build_strip_lines_from_session,
)

store = test_sentence_clip_coverage.store
RATE = 16_000
ORIGIN = 11
STAMP = "2026-12-01T00:00:00Z"
HEADER = SessionHeader("s", STAMP, STAMP, "video", "pc", "en", "Test", "", True)
FIRST = SessionLine("s", 1, STAMP, "One", "", source_id="pc", start_ms=200, end_ms=300)
LAST = replace(FIRST, number=5, original="Two", start_ms=2301, end_ms=2401)
PARTS = SentencePart("One"), SentencePart("Two")


@pytest.fixture
def maps() -> dict[str, tuple[ClipTiming, ...]]:
    return {}


def _capture(
    store: ClipStore, maps: dict[str, tuple[ClipTiming, ...]], *, opus: bool
) -> Iterator[ClipRecorder]:
    # The recording writer needs real sidecars and sealed Ogg pages.
    with (
        disposable_directory() if opus else nullcontext() as root,
        closing(
            ClipRecorder(
                store,
                clock=lambda: ORIGIN,
                session_audio=SessionAudio(root) if root is not None else None,
                on_timing=maps.__setitem__,
            )
        ) as clips,
    ):
        clips.set_clipping(True)
        yield clips


@pytest.fixture
def recorder(
    store: ClipStore, maps: dict[str, tuple[ClipTiming, ...]]
) -> Iterator[ClipRecorder]:
    yield from _capture(store, maps, opus=True)


@pytest.fixture
def history_recorder(
    store: ClipStore, maps: dict[str, tuple[ClipTiming, ...]], mode: str
) -> Iterator[ClipRecorder]:
    yield from _capture(store, maps, opus=mode == "late")


def _learning(
    clips: ClipRecorder, history: SqliteHistory
) -> tuple[Vocabulary, OwnedSentenceClips]:
    vocab = Vocabulary(MemoryLearningStore(), lambda _entry, _form: None, "ecdict")
    owned = OwnedSentenceClips(
        clips, lambda: history, lambda: (SimpleNamespace(vocabulary=vocab),)
    )
    vocab.sentence_clips = owned
    return vocab, owned


def _decode(clips: ClipRecorder, key: str) -> np.ndarray:
    data = clips.sentence_flac(key)
    assert data is not None
    pcm, rate = sf.read(io.BytesIO(data), dtype="int16")
    assert rate == RATE and pcm.ndim == 1
    return pcm


def _feed(clips: ClipRecorder, source: str, pcm: np.ndarray, offset: int = 0) -> None:
    clips.frame(source, ORIGIN + offset / RATE, pcm.astype("float32") / 32768)
    clips.drain()


def _pulse(level: int) -> np.ndarray:
    pcm = np.full(1600, level, dtype=np.int16)
    pcm[0], pcm[-1] = level + 123, level - 456
    return pcm


def test_live_dialogue_preserves_short_gaps_and_shortens_long_ones(
    recorder: ClipRecorder,
) -> None:
    recorder.start("pc", "PC", session_id="s", session_origin=ORIGIN)
    audio = np.zeros(75216, dtype=np.int16)
    for start, level in ((3200, 2000), (36800, 4000), (70416, 6000)):
        audio[start : start + 1600] = _pulse(level)
    _feed(recorder, "pc", audio)
    recorder.mark("pc", "a", 11.2, 11.3)
    recorder.mark("pc", "b", 13.3, 13.4)
    recorder.mark("pc", "c", 15.401, 15.501)
    recorder.save_sentence("live", [("pc", key) for key in "abc"])
    pcm = _decode(recorder, "live")
    assert len(pcm) == 2 * 3200 + 3 * 1600 + 32000 + 6000
    np.testing.assert_array_equal(pcm[:38400], audio[:38400])
    assert not np.any(pcm[38400:44400])
    np.testing.assert_array_equal(pcm[44400:], audio[70416:])


@pytest.mark.parametrize(
    "gap,kept",
    [
        (100, 100),
        (3200, 3200),
        (8000, 8000),
        (31999, 31999),
        (32001, 6000),
        (32016, 6000),
        (-800, -800),
    ],
)
def test_dialogue_preserves_both_sources_and_timing(
    recorder: ClipRecorder, maps: dict[str, tuple[ClipTiming, ...]], gap: int, kept: int
) -> None:
    for source in ("pc", "mic"):
        recorder.start(source, source, session_id="s", session_origin=ORIGIN)
    # Different first packet times. Both sources use the app clock.
    left = np.full(8000, 4000, dtype=np.int16)
    right = np.full(8000, -4000, dtype=np.int16)
    left[3200:4800] = _pulse(11000)
    right[3200:4800] = _pulse(6000)
    _feed(recorder, "pc", left)
    _feed(recorder, "mic", right, 1600 + gap)
    recorder.mark("pc", "a", 11.2, 11.3)
    recorder.mark("mic", "b", 11.3 + gap / RATE, 11.4 + gap / RATE)
    recorder.save_sentence("both", [("pc", "a"), ("mic", "b")])
    pcm = _decode(recorder, "both")
    at = 4800 + kept
    assert len(pcm) == at + 1600 + 3200
    # Add simultaneous speech once per source, with no padding over speech.
    expected = np.zeros_like(pcm)
    expected[:4800] = left[:4800]
    expected[at:] += right[3200:]
    np.testing.assert_array_equal(pcm[:4800], expected[:4800])
    np.testing.assert_array_equal(pcm[at:], expected[at:])
    if gap > 0:
        pause = pcm[4800:at]
        assert np.abs(np.diff(pause)).max() <= 81
        if gap > 32000:
            assert pause[0] == 4000 and pause[-1] == -4000
            assert np.count_nonzero(np.abs(pause) < 4000) in (254, 256)
            assert np.abs(np.diff(pause)).max() <= 32
    assert maps["both"] == (
        ("pc", 179200, 180800, 3200, None),
        ("mic", 180800 + gap, 182400 + gap, at, None),
    )


def _legacy(
    clips: ClipRecorder, source: str, pcm: np.ndarray, *, missing: bool
) -> None:
    # Both margins exist even when the very last speech sample does not.
    blocks = (
        [(7123, flac(pcm[:38415])), (7123 + 38416, flac(pcm[38416:]))]
        if missing
        else [(7123, flac(pcm))]
    )
    seed_legacy_session(
        clips.store,
        Recording(source, "s", 0, ClipMode.SESSION, source, 0),
        blocks,
        origin=7123,
    )


@pytest.mark.parametrize("gap_ms", [1000, 2000])
def test_history_short_pause_keeps_room_tone(store: ClipStore, gap_ms: int) -> None:
    with closing(ClipRecorder(store)) as clips, closing(history_archive()) as history:
        last = replace(LAST, start_ms=300 + gap_ms, end_ms=400 + gap_ms)
        history.add_lines(HEADER, [FIRST, last])
        # A varying background makes skipped, repeated and silenced frames visible.
        audio = (300 + np.arange(9600 + gap_ms * 16) % 97).astype(np.int16)
        audio[3200:4800] = _pulse(5000)
        audio[-4800:-3200] = _pulse(-8000)
        _legacy(clips, "pc", audio, missing=False)
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            PARTS, "One Two", "", session_id="s", line_number=1, end_line_id="5"
        )
        np.testing.assert_array_equal(_decode(clips, saved.id), audio)


def test_live_save_keeps_the_recorded_pause_after_opus_closes(
    recorder: ClipRecorder,
) -> None:
    recorder.start("pc", "PC", session_id="s", session_origin=ORIGIN)
    audio = (2300 * np.sin(np.arange(25600) * 2 * np.pi * 440 / RATE)).astype(np.int16)
    audio[3200:4800] = _pulse(6000)
    audio[20800:22400] = _pulse(-8000)
    _feed(recorder, "pc", audio)
    recorder.mark("pc", "a", 11.2, 11.3)
    recorder.mark("pc", "b", 12.3, 12.4)
    with closing(history_archive()) as history:
        history.add_lines(HEADER, [FIRST, replace(LAST, start_ms=1300, end_ms=1400)])
        vocab, _ = _learning(recorder, history)
        saved = vocab.save_sentence(
            PARTS,
            "One Two",
            "",
            session_id="s",
            line_number=1,
            end_line_id="5",
            clip_start_ms=200,
            clip_end_ms=1400,
            captions=(("pc", "a"), ("pc", "b")),
        )
        assert recorder.sentence_flac(saved.id) is None
        recorder.stop("pc")
        pcm = _decode(recorder, saved.id)
        assert len(pcm) == 19200
        # Compare every 100 ms of the lossy gap against the original 440 Hz tone.
        for block in pcm[1600:-1600].reshape(10, 1600):
            assert abs(np.fft.rfft(block)[44]) > 1_000_000


@pytest.mark.parametrize(
    "case", ["dense", "sparse", "first", "last", "untimed", "unknown", "edge"]
)
def test_history_range_longer_than_parts(
    store: ClipStore, maps: dict[str, tuple[ClipTiming, ...]], case: str
) -> None:
    numbers = (1, 3, 7, 99, 1000000) if case == "sparse" else (1, 2, 3, 4, 5)
    rows = [
        replace(FIRST, number=n, start_ms=200 + i * 200, end_ms=300 + i * 200)
        for i, n in enumerate(numbers)
    ]
    if case == "first":
        rows.pop(0)
    if case == "last":
        rows.pop()
    if case == "untimed":
        rows[3] = replace(rows[3], end_ms=None)
    if case == "unknown":
        rows[3] = replace(rows[3], source_id="", by_you=True)
    # An unselected row beyond the endpoint cannot stand in for a missing row.
    rows.append(replace(LAST, number=numbers[-1] + 1, source_id="mic", by_you=True))
    audio = np.zeros(20800, dtype=np.int16)
    for i in range(5):
        audio[3200 + i * 3200 : 4800 + i * 3200] = _pulse(2000 + i * 1000)
    with (
        closing(ClipRecorder(store, on_timing=maps.__setitem__)) as clips,
        closing(history_archive()) as history,
    ):
        history.add_lines(HEADER, rows)
        if case == "edge":
            # Row four lacks its last sample, even though row five is complete.
            seed_legacy_session(
                store,
                Recording("pc", "s", 0, ClipMode.SESSION, "pc", 0),
                [(0, flac(audio[:14399])), (14400, flac(audio[14400:]))],
            )
        else:
            _legacy(clips, "pc", audio, missing=False)
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            PARTS,
            "One Two",
            "",
            session_id="s",
            line_number=1,
            end_line_id=str(numbers[-1]),
        )
        if case in ("dense", "sparse"):
            np.testing.assert_array_equal(_decode(clips, saved.id), audio)
            assert [turn.start for turn in maps[saved.id]] == [
                3200,
                6400,
                9600,
                12800,
                16000,
            ]
        else:
            assert clips.sentence_flac(saved.id) is None


@pytest.mark.parametrize("unselected_mic", [False, True])
def test_history_strip_skips_blank_lines_inside_a_recorded_pause(
    store: ClipStore,
    unselected_mic: bool,
) -> None:
    rows = [
        FIRST,
        *(
            replace(
                FIRST, number=n, original="", start_ms=n * 200, end_ms=n * 200 + 100
            )
            for n in (2, 3, 4)
        ),
        replace(LAST, start_ms=1300, end_ms=1400),
    ]
    if unselected_mic:
        rows[2] = replace(rows[2], source_id="mic", by_you=True)
    lines = build_strip_lines_from_session(rows)
    strip = SaveStripState(lines, 0, lines[-1].words[-1].index)
    payload = strip.build_save_payload()
    assert len(payload.parts) == 2 and payload.captions == (("pc", "1"), ("pc", "5"))
    assert (payload.clip_start_ms, payload.clip_end_ms) == (200, 1400)
    with closing(ClipRecorder(store)) as clips, closing(history_archive()) as history:
        history.add_lines(HEADER, rows)
        audio = np.full(25600, 300, dtype=np.int16)
        audio[3200:4800] = _pulse(5000)
        audio[20800:22400] = _pulse(-8000)
        _legacy(clips, "pc", audio, missing=False)
        _legacy(clips, "mic", np.full_like(audio, 12000), missing=False)
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            payload.parts,
            payload.original,
            payload.translation,
            session_id=payload.session_id,
            line_number=payload.line_number,
            start_line_id=payload.start_line_id,
            end_line_id=payload.end_line_id,
            clip_start_ms=payload.clip_start_ms,
            clip_end_ms=payload.clip_end_ms,
            captions=payload.captions,
        )
        if unselected_mic:
            assert clips.sentence_flac(saved.id) is None
        else:
            np.testing.assert_array_equal(_decode(clips, saved.id), audio[3200:22400])


@pytest.mark.parametrize("case", ["recent", "expired", "other"])
def test_live_short_pause_uses_only_the_shared_capture_window(
    store: ClipStore,
    case: str,
) -> None:
    with closing(ClipRecorder(store)) as clips:
        clips.set_clipping(True)
        audio = np.full(25600, 4000, dtype=np.int16)
        audio[3200:4800] = _pulse(5000)
        audio[20800:22400] = _pulse(-8000)
        _feed(clips, "pc", audio)
        other = "mic" if case == "other" else "pc"
        if case == "other":
            _feed(clips, "mic", -audio)
        clips.mark("pc", "a", 11.2, 11.3)
        clips.mark(other, "b", 12.3, 12.4)
        if case == "expired":
            # The frozen captions survive while new samples overwrite their window.
            _feed(clips, "pc", np.full_like(audio, 12000), 120 * RATE)
        clips.save_sentence("both", (("pc", "a"), (other, "b")))
        pcm = _decode(clips, "both")
        if case == "recent":
            np.testing.assert_array_equal(pcm, audio)
        else:
            # No shared window for the middle. Taper the two pads to silence.
            np.testing.assert_array_equal(pcm[:4800], audio[:4800])
            right = -audio if case == "other" else audio
            np.testing.assert_array_equal(pcm[20800:], right[20800:])
            assert pcm[4800] == 4000 and pcm[20799] == right[20799]
            assert not np.any(pcm[8000:17600])
            assert np.abs(np.diff(pcm[4800:20800])).max() <= 16


@pytest.mark.parametrize("by_you", [False, True])
def test_legacy_history_uses_header_only_for_listening_rows(
    store: ClipStore, by_you: bool
) -> None:
    with closing(ClipRecorder(store)) as clips, closing(history_archive()) as history:
        history.add_lines(
            HEADER,
            [
                replace(FIRST, source_id=""),
                replace(LAST, source_id="", by_you=by_you, start_ms=400, end_ms=500),
            ],
        )
        audio = np.zeros(11200, dtype=np.int16)
        audio[3200:4800] = _pulse(5000)
        audio[6400:8000] = _pulse(-8000)
        _legacy(clips, "pc", audio, missing=False)
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            PARTS, "One Two", "", session_id="s", line_number=1, end_line_id="5"
        )
        if by_you:
            assert clips.sentence_flac(saved.id) is None
        else:
            np.testing.assert_array_equal(_decode(clips, saved.id), audio)


@pytest.mark.parametrize("source", ["pc", "mic"])
@pytest.mark.parametrize("mode", ["legacy", "late", "missing"])
def test_history_dialogue_matches_live_and_preserves_old_clip(
    history_recorder: ClipRecorder,
    maps: dict[str, tuple[ClipTiming, ...]],
    source: str,
    mode: str,
) -> None:
    recorder = history_recorder
    audio = np.zeros(41616, dtype=np.int16)
    audio[3200:4800] = _pulse(5000)
    audio[36816:38416] = _pulse(-8000)
    tracks = {}
    for src in dict.fromkeys(("pc", source)):
        track = audio.copy()
        if source != "pc":
            if src == "pc":
                track[36816:] = 0
            else:
                track[:4800] = 0
        _feed(recorder, src, track)
        tracks[src] = track
    recorder.mark("pc", "a", 11.2, 11.3)
    recorder.mark(source, "b", 13.301, 13.401)
    recorder.save_sentence("live", [("pc", "a"), (source, "b")])
    live = _decode(recorder, "live")
    recorder.set_clipping(False)
    for src, track in tracks.items():
        if mode == "late":
            recorder.start(src, src, session_id="s", session_origin=ORIGIN)
            _feed(recorder, src, track[:38000] if src == source else track)
        else:
            _legacy(recorder, src, track, missing=mode == "missing" and src == source)
    with closing(history_archive()) as history:
        history.add_lines(
            HEADER, [FIRST, replace(LAST, source_id=source, by_you=source == "mic")]
        )
        vocab, owned = _learning(recorder, history)
        saved = vocab.save_sentence(
            PARTS, "One Two", "", session_id="s", line_number=1, end_line_id="5"
        )
        if mode == "missing":
            assert recorder.sentence_flac(saved.id) is None
            recorder.save_sentence_span(saved.id, "s", "pc", 200, 300)
            before = recorder.sentence_flac(saved.id)
            assert before is not None
            owned.replace_sentence(saved.id, ())
            assert recorder.sentence_flac(saved.id) == before
            return
        if mode == "late":
            assert recorder.sentence_flac(saved.id) is None
            if source != "pc":
                recorder.stop("pc")
                assert recorder.sentence_flac(saved.id) is None
            _feed(recorder, source, tracks[source][38000:], 38000)
            recorder.stop(source)
        pcm = _decode(recorder, saved.id)
        assert len(pcm) == 2 * 3200 + 2 * 1600 + 6000
        assert len(live) == len(pcm)
        assert maps[saved.id] == (
            ("pc", 3200, 4800, 3200, "s"),
            (source, 36816, 38416, 10800, "s"),
        )
        if mode == "legacy":
            np.testing.assert_array_equal(pcm, live)
        else:
            # Opus is lossy. Both pulse attacks and releases must survive.
            for edge in (3200, 4800, 10800, 12400):
                assert np.abs(np.diff(pcm[edge - 16 : edge + 16])).max() > 1500


@pytest.mark.parametrize(
    "fault", ["none", "untimed", "unknown", "unaligned", "conflict", "wrong", "missing"]
)
def test_history_needs_each_selected_row_and_its_clock(
    store: ClipStore, fault: str
) -> None:
    middle = replace(
        FIRST,
        number=3,
        original="You",
        by_you=True,
        source_id="" if fault == "unknown" else "mic",
        start_ms=None if fault == "untimed" else 500,
        end_ms=600,
    )
    with closing(ClipRecorder(store)) as clips, closing(history_archive()) as history:
        history.add_lines(HEADER, [FIRST, middle, LAST])
        track = np.zeros(41616, dtype=np.int16)
        track[3200:4800] = _pulse(4400)
        track[36816:38416] = _pulse(5000)
        _legacy(clips, "pc", track, missing=False)
        mic_epoch = 9180 if fault == "conflict" else 7123
        seed_legacy_session(
            store,
            Recording("voice", "s", 0, ClipMode.SESSION, "mic", 0),
            [(mic_epoch + 8000, flac(_pulse(-7000)))],
            origin=None if fault == "unaligned" else mic_epoch,
        )
        vocab, _ = _learning(clips, history)
        refs = [("pc", "1"), ("pc" if fault == "wrong" else "mic", "3"), ("pc", "5")]
        if fault == "missing":
            del refs[1]
        saved = vocab.save_sentence(
            (PARTS[0], SentencePart("You"), PARTS[1]),
            "One You Two",
            "",
            session_id="s",
            line_number=1,
            end_line_id="5",
            captions=refs,
        )
        if fault != "none":
            assert clips.sentence_flac(saved.id) is None
        else:
            # The middle speaker breaks the outer 2001 ms gap into short pauses.
            track[8000:9600] = _pulse(-7000)
            np.testing.assert_array_equal(_decode(clips, saved.id), track)


def test_history_keeps_trimmed_margins_across_a_long_unrecorded_gap(
    store: ClipStore, maps: dict[str, tuple[ClipTiming, ...]]
) -> None:
    with (
        closing(ClipRecorder(store, on_timing=maps.__setitem__)) as clips,
        closing(history_archive()) as history,
    ):
        history.add_lines(
            HEADER, [FIRST, replace(LAST, start_ms=150000, end_ms=150100)]
        )
        # Only 37 frames before the first word and 19 after the last.
        first = np.pad(_pulse(5000), (37, 0))
        last = np.pad(_pulse(-5000), (0, 19))
        seed_legacy_session(
            store,
            Recording("whole", "s", 0, ClipMode.SESSION, "pc", 0),
            [(3200 - 37, flac(first)), (2400000, flac(last))],
        )
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            PARTS, "One Two", "", session_id="s", line_number=1, end_line_id="5"
        )
        np.testing.assert_array_equal(
            _decode(clips, saved.id), np.r_[first, np.zeros(6000), last]
        )
        assert maps[saved.id] == (
            ("pc", 3200, 4800, 37, "s"),
            ("pc", 2400000, 2401600, 7637, "s"),
        )


def test_live_nested_and_overlapping_captions_keep_one_copy_of_speech(
    store: ClipStore,
) -> None:
    with closing(ClipRecorder(store)) as clips:
        clips.set_clipping(True)
        track = np.zeros(56000, dtype=np.int16)
        track[3200:4800] = _pulse(8000)
        track[51200:52800] = _pulse(11000)
        _feed(clips, "pc", track)
        # There is over two seconds of quiet *inside* the first caption.
        clips.mark("pc", "a", 11.2, 14.25)
        clips.mark("pc", "b", 11.25, 11.3)
        clips.mark("pc", "c", 14.2, 14.3)
        clips.save_sentence("kept", [("pc", key) for key in "bacc"])
        np.testing.assert_array_equal(_decode(clips, "kept"), track)


@pytest.mark.parametrize("drag", [True, False])
def test_archive_timed_selection_keeps_exact_word_borders(
    store: ClipStore, drag: bool
) -> None:
    with closing(ClipRecorder(store)) as clips, closing(history_archive()) as history:
        rows = [replace(FIRST, end_ms=1200), replace(LAST, start_ms=1200, end_ms=2200)]
        history.add_lines(HEADER, rows)
        track = np.arange(38400, dtype=np.int16)
        _legacy(clips, "pc", track, missing=False)
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            PARTS,
            "One Two",
            "",
            session_id="s",
            line_number=1,
            end_line_id="5",
            captions=(("pc", "1"), ("pc", "5")),
            clip_start_ms=300 if drag else 200,
            clip_end_ms=2100 if drag else 2200,
        )
        expected = track[4800 - 256 : 33600 + 256] if drag else track[3200:35200]
        np.testing.assert_array_equal(_decode(clips, saved.id), expected)


@pytest.mark.parametrize("trim", [False, True])
def test_nested_history_turn_never_expands_to_the_other_speaker(
    store: ClipStore, trim: bool
) -> None:
    with closing(ClipRecorder(store)) as clips, closing(history_archive()) as history:
        history.add_lines(
            HEADER,
            [
                replace(FIRST, end_ms=500),
                replace(LAST, source_id="mic", by_you=True, start_ms=300, end_ms=400),
            ],
        )
        pc = np.full(11200, 18000, dtype=np.int16)
        mic = np.full(11200, -6000, dtype=np.int16)
        mic[4800:6400] = 19000
        _legacy(clips, "pc", pc, missing=False)
        _legacy(clips, "mic", mic, missing=False)
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            PARTS,
            "One Two",
            "",
            session_id="s",
            line_number=1,
            end_line_id="5",
            captions=(("pc", "1"), ("mic", "5")),
            clip_start_ms=225 if trim else 200,
            clip_end_ms=475 if trim else 500,
        )
        expected = pc.copy()
        expected[4800:6400] = 32767
        lo, hi = (3600 - 256, 7600 + 256) if trim else (3200, 8000)
        np.testing.assert_array_equal(_decode(clips, saved.id), expected[lo:hi])


def test_one_live_reference_cannot_stand_in_for_two_selected_lines(
    store: ClipStore,
) -> None:
    with closing(ClipRecorder(store)) as clips, closing(history_archive()) as history:
        history.add_lines(HEADER, [FIRST, replace(LAST, source_id="", by_you=True)])
        clips.set_clipping(True)
        _feed(clips, "pc", np.zeros(8000, dtype=np.int16))
        clips.mark("pc", "a", 11.2, 11.3)
        vocab, _ = _learning(clips, history)
        saved = vocab.save_sentence(
            PARTS,
            "One Two",
            "",
            session_id="s",
            line_number=1,
            start_line_id="1",
            end_line_id="5",
            captions=(("pc", "a"),),
        )
        assert clips.sentence_flac(saved.id) is None


@pytest.mark.parametrize("action", ["exclude", "delete", "keep"])
def test_last_writer_respects_pending_dialogue_cancellation(
    recorder: ClipRecorder, action: str
) -> None:
    recorder.set_clipping(False)
    for src in ("pc", "mic"):
        recorder.start(src, src, session_id="s", session_origin=ORIGIN)
        _feed(recorder, src, np.full(41616, 5000, dtype=np.int16))
    with closing(history_archive()) as history:
        history.add_lines(HEADER, [FIRST, replace(LAST, source_id="mic", by_you=True)])
        vocab, owned = _learning(recorder, history)
        saved = vocab.save_sentence(
            PARTS,
            "One Two",
            "",
            session_id="s",
            line_number=1,
            end_line_id="5",
            captions=(("pc", "a"), ("mic", "b")),
        )
        recorder.stop("pc")
        recorder.drain()
        assert not recorder.store.has(saved.id)
        if action == "delete":
            owned.delete_sentence(saved.id)
        recorder.discard_session("s", keep_pending_spans=action != "exclude")
        recorder.drain()
        assert recorder.store.has(saved.id) == (action == "keep")
        if action == "keep":
            assert len(_decode(recorder, saved.id)) == 15600


def test_live_does_not_join_sources_recording_into_unrelated_sessions(
    recorder: ClipRecorder,
) -> None:
    for src, origin in (("pc", ORIGIN), ("mic", ORIGIN - 10)):
        recorder.start(src, src, session_id=src, session_origin=origin)
        _feed(recorder, src, np.zeros(8000, dtype=np.int16))
        recorder.mark(src, "a", 11.2, 11.3)
    recorder.save_sentence("mixed", [("pc", "a"), ("mic", "a")])
    assert recorder.sentence_flac("mixed") is None


@pytest.mark.parametrize("outcome", ["upgrade", "late_archive", "cancel"])
def test_late_capture_with_open_session_saves_immediately_and_upgrades(
    recorder: ClipRecorder, outcome: str
) -> None:
    if outcome == "late_archive":
        recorder.start("pc", "pc", session_id="s", session_origin=ORIGIN + 0.25)
    else:
        recorder.start("pc", "pc", session_id="s", session_origin=ORIGIN)
        recorder.set_clipping(False)
        _feed(recorder, "pc", np.full(4000, 2000, dtype=np.int16), offset=0)
        recorder.set_clipping(True)
    _feed(recorder, "pc", np.full(20000, 6000, dtype=np.int16), offset=4000)
    recorder.mark("pc", "a", ORIGIN + 0.2, ORIGIN + 1.2)
    recorder.save_sentence("s1", [("pc", "a")], spans=(("s", "pc", 200, 1200, "pc"),))
    recorder.drain()

    # Clamped clip is immediately saved/exportable while recording is still open.
    assert recorder.has("s1")
    clamped = _decode(recorder, "s1")
    assert len(clamped) >= 15200
    assert np.all(clamped[:200] == 6000)

    if outcome == "cancel":
        recorder.discard_session("s", keep_pending_spans=False)
    else:
        recorder.stop("pc")
    recorder.drain()

    assert recorder.has("s1")
    final = _decode(recorder, "s1")
    if outcome == "upgrade":
        # Archive covers 200..250 ms (level 2000) before the ring began.
        assert np.any(final[:1600] < 3000)
        assert len(final) > len(clamped)
    else:
        np.testing.assert_array_equal(final, clamped)
