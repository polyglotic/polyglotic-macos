"""`tools.samples captions` (polyglotic-hq 1891): a sample played through
the real speech pipeline and listening session against `FakeServer`, its
caption updates written as a track the signed-out sample plays. Each time
is the audio position the caption covers, so a fast replay writes what a
real-time one does. Made-up speech (a loud tone) and stand-in captions."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
import soundfile as sf
from tests.fake_server import FakeServer, caption_for
from tests.fakes import MemoryCredentialStore
from tests.test_end_to_end import speech
from tests.test_speech_pipeline import LoudnessDetector

from polyglotic_desktop.connection import protocol
from polyglotic_desktop.core.listening.captions import CaptionKind
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.replay import join
from polyglotic_desktop.ports.credentials import DeviceCredentials
from polyglotic_desktop.ui import sample_captions
from tools import samples

GAP = 1.5


def a_sample(folder: Path) -> Path:
    """Two stretches of speech with silence before, between and after."""
    path = folder / "zh.flac"
    audio = join([speech(1.0), speech(0.8)], gap=GAP)
    sf.write(path, audio, VAD_SAMPLE_RATE, subtype="PCM_16")
    return path


def made(
    sample: Path,
    speed: float | None,
    server: FakeServer | None = None,
    within: float = 60.0,
) -> sample_captions.Track:
    server = server or FakeServer()
    try:
        return samples.made_track(
            sample,
            "en",
            server.url,
            MemoryCredentialStore(DeviceCredentials("install", "pgd_" + "t" * 43)),
            speed=speed,
            detector=LoudnessDetector,
            within=within,
        )
    finally:
        server.stop()


def test_the_tool_writes_a_track_the_player_reads(tmp_path: Path) -> None:
    sample = a_sample(tmp_path)
    track = made(sample, None)
    finished = [u for _, u in track if u.kind is CaptionKind.FINISHED]
    assert len(finished) == 2, track  # each stretch of speech, finished
    path = sample_captions.track_path(sample, "en")
    path.write_text(sample_captions.dumps(track), encoding="utf-8")
    read = sample_captions.track(sample, "en")
    assert read is not None
    assert [at for at, _ in read] == [at for at, _ in track]
    assert [(u.caption_id, u.kind, u.clauses) for _, u in read] == [
        (u.caption_id, u.kind, u.clauses) for _, u in track
    ]
    # each finished caption at its speech's end in the audio: the second
    # stretch ends the gap and its own length after the first
    first, second = (at for at, u in read if u.kind is CaptionKind.FINISHED)
    assert first >= 1.0, read  # after the first stretch's second of speech
    assert abs(second - first - (GAP + 0.8)) < 0.1, (first, second)


def test_a_fast_replay_writes_the_same_times_as_real_time(tmp_path: Path) -> None:
    sample = a_sample(tmp_path)
    fast = made(sample, None)
    real = made(sample, 1.0)
    assert [(at, u.kind) for at, u in fast] == [(at, u.kind) for at, u in real]


class SlowServer(FakeServer):
    """Answers each speech frame `delay` seconds later, as a real server does."""

    delay = 0.5

    async def serve(self, websocket: Any) -> None:
        async def later(message: dict[str, Any]) -> None:
            await asyncio.sleep(self.delay)
            await websocket.send(json.dumps(message))

        async for data in websocket:
            received = self.record(data)
            if isinstance(received, protocol.SpeechHeader):
                asyncio.ensure_future(later(caption_for(received)))
            else:
                for answer in self.answers(received):
                    await websocket.send(json.dumps(answer))


def test_a_server_that_answers_late_still_gives_the_whole_track(
    tmp_path: Path,
) -> None:
    """Desk desktop-fd1 (2026-12-04): a real server answers later than at
    once; the tool waits for each finished caption it sent, not only for
    the replay to end."""
    sample = a_sample(tmp_path)
    slow = made(sample, None, server=SlowServer())
    at_once = made(sample, None)
    assert [(at, u.kind) for at, u in slow] == [(at, u.kind) for at, u in at_once]
    assert len([u for _, u in slow if u.kind is CaptionKind.FINISHED]) == 2


def test_a_server_that_never_answers_in_time_is_an_error_not_an_empty_track(
    tmp_path: Path,
) -> None:
    server = SlowServer()
    server.delay = 30.0
    with pytest.raises(TimeoutError):
        made(a_sample(tmp_path), None, server=server, within=3)
