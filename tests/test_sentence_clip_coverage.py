"""A saved sentence needs recorded speech at both edges, even with padding."""

import io
from collections.abc import Iterator
from contextlib import closing, nullcontext
from unittest.mock import Mock, patch

import numpy as np
import pytest
import soundfile as sf
from tests import legacy_clips
from tests.sqlite_files import MemoryDatabase, disposable_directory

from polyglotic_desktop.platform import clip_store
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording


@pytest.fixture
def store() -> Iterator[clip_store.ClipStore]:
    database = MemoryDatabase()
    path = Mock(spec_set=["exists"])
    path.exists.return_value = True
    sqlite = database.sqlite_for(path)
    with (
        closing(database.connect()),
        patch.object(clip_store, "sqlite3", sqlite),
        patch.object(legacy_clips, "sqlite3", sqlite),
    ):
        yield clip_store.ClipStore(path)


@pytest.fixture(params=["flac", "opus"])
def clips(
    request: pytest.FixtureRequest, store: clip_store.ClipStore
) -> Iterator[ClipRecorder]:
    # Only Opus needs files to exercise real sidecar timing and bounded seeks.
    with disposable_directory() if request.param == "opus" else nullcontext() as root:
        audio = SessionAudio(root) if root is not None else None
        with closing(
            ClipRecorder(store, session_audio=audio, clock=lambda: 0.0)
        ) as recorder:
            yield recorder


def _tone(first: int, stop: int) -> np.ndarray:
    return (0.5 * np.cos(2 * np.pi * 437 * np.arange(first, stop) / 16000)).astype(
        "float32"
    )


def _record(clips: ClipRecorder, *blocks: tuple[int, int]) -> np.ndarray:
    """Seed half-open History frame ranges and independently decode the source."""
    expected = np.zeros(blocks[-1][1], dtype=np.int16)
    legacy = []
    origin = 7123
    for start, stop in blocks:
        samples = _tone(start, stop)
        if clips.session_audio is None:
            pcm = np.rint(samples * 32768).astype(np.int16)
            legacy.append((origin + start, clip_store.flac(pcm)))
        else:
            assert start % 16 == 0
            with closing(
                clips.session_audio.open("s", "app", "Synthetic", start // 16)
            ) as writer:
                writer.write(samples)
            decoded, rate = sf.read(writer.path, dtype="float32")
            assert rate == 16000
            pcm = np.rint(decoded * 32768).astype(np.int16)
        expected[start:stop] = pcm
    if legacy:
        legacy_clips.seed_legacy_session(
            clips.store,
            Recording("session", "s", 0, ClipMode.SESSION, "app", 0),
            legacy,
            origin=origin,
        )
    return expected


def _decode(data: bytes | None) -> np.ndarray:
    assert data is not None
    pcm, rate = sf.read(io.BytesIO(data), dtype="int16")
    assert rate == 16000
    return pcm


def _reject(
    clips: ClipRecorder, start: int, end: int, margin: int | None = None
) -> None:
    clips.save_sentence_span("kept", "s", "app", 800, 1400, margin_ms=0)
    clips.drain()
    before = clips.sentence_flac("kept")
    assert len(_decode(before)) == 9600
    clips.save_sentence_span(
        "kept", "s", "app", start, end, margin_ms=margin, replace=True
    )
    clips.save_sentence_span("new", "s", "app", start, end, margin_ms=margin)
    clips.drain()
    assert clips.sentence_flac("kept") == before
    assert clips.sentence_flac("new") is None
    assert not clips.has("new")


def test_missing_tail_cannot_be_paid_for_by_leading_padding(
    clips: ClipRecorder,
) -> None:
    _record(clips, (0, 38400))
    _reject(clips, 1200, 2500)


def test_missing_start_cannot_be_paid_for_by_trailing_padding(
    clips: ClipRecorder,
) -> None:
    _record(clips, (6400, 38400))
    _reject(clips, 300, 1600)


@pytest.mark.parametrize("margin", [None, 0])
def test_one_frame_missing_at_end(clips: ClipRecorder, margin: int | None) -> None:
    _record(clips, (0, 38399))
    _reject(clips, 1200, 2400, margin)


def test_one_frame_missing_at_start(store: clip_store.ClipStore) -> None:
    # Legacy positions have sample precision. Opus starts use whole milliseconds.
    with closing(ClipRecorder(store)) as clips:
        _record(clips, (6401, 38400))
        _reject(clips, 400, 1600)


@pytest.mark.parametrize("start,end", [(1200, 1800), (600, 1200)])
def test_padding_across_a_pause_cannot_supply_a_speech_edge(
    clips: ClipRecorder, start: int, end: int
) -> None:
    _record(clips, (0, 17600), (20800, 38400))
    _reject(clips, start, end)


@pytest.mark.parametrize(
    "start,end,first,stop", [(400, 1500, 6400, 27200), (1200, 2400, 16000, 38400)]
)
def test_only_unavailable_padding_is_trimmed(
    clips: ClipRecorder, start: int, end: int, first: int, stop: int
) -> None:
    expected = _record(clips, (6400, 38400))
    clips.save_sentence_span("kept", "s", "app", 800, 1400, margin_ms=0)
    clips.drain()
    clips.save_sentence_span("kept", "s", "app", start, end, replace=True)
    clips.drain()
    np.testing.assert_array_equal(
        _decode(clips.sentence_flac("kept")), expected[first:stop]
    )


def test_recorded_edges_preserve_an_internal_pause(clips: ClipRecorder) -> None:
    expected = _record(clips, (6400, 17600), (20800, 38401))
    clips.save_sentence_span("full", "s", "app", 400, 2400)
    clips.drain()
    np.testing.assert_array_equal(_decode(clips.sentence_flac("full")), expected[6400:])


@pytest.mark.parametrize("clips", ["opus"], indirect=True)
def test_resampled_edges_use_history_frames(clips: ClipRecorder) -> None:
    assert clips.session_audio is not None
    folder = clips.session_audio.root / "s"
    folder.mkdir()
    path = folder / "stretch.opus"
    samples = np.repeat(_tone(6400, 38400), 3)
    sf.write(path, samples, 48000, format="OGG", subtype="OPUS")
    path.with_suffix(".json").write_text(
        '{"source":"app","start_ms":400,"end_ms":2400}', encoding="utf-8"
    )
    _reject(clips, 1200, 2500)
    clips.save_sentence_span("full", "s", "app", 400, 2400)
    clips.drain()
    pcm = _decode(clips.sentence_flac("full"))
    assert len(pcm) == 32000
    for edge in (pcm[:1600], pcm[-1600:]):
        assert np.max(np.abs(edge)) > 10000


@pytest.mark.parametrize("clips", ["opus"], indirect=True)
def test_pending_edges_checked_when_recording_finishes(clips: ClipRecorder) -> None:
    clips.start("app", "Synthetic", session_id="s", session_origin=0)
    clips.frame("app", 0, _tone(0, 32000))
    clips.save_sentence_span("complete", "s", "app", 1200, 2400)
    clips.save_sentence_span("short", "s", "app", 1200, 2500)
    clips.drain()
    assert clips.sentence_flac("complete") is None
    clips.frame("app", 2, _tone(32000, 38400))
    clips.stop("app")
    clips.drain()
    pcm = _decode(clips.sentence_flac("complete"))
    assert len(pcm) == 22400 and np.any(pcm[-1600:])
    assert clips.sentence_flac("short") is None
