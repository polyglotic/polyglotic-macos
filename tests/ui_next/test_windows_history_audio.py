"""Kept public audio through Windows capture, History Play and the device queue."""

from __future__ import annotations

import ctypes
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import Mock, patch

import numpy as np
import pytest
import soundfile as sf

if sys.platform != "win32":
    pytest.skip("Windows audio transport", allow_module_level=True)

from tests.test_windows_capture import _FakeCapture, _FakeStream

from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.platform.speaking import SpeakerThread
from polyglotic_desktop.platform.windows import voices
from polyglotic_desktop.ports.clips import ClipMode

PUBLIC = Path(__file__).parents[1] / "audio" / "fleurs-en-10098964113747380446.flac"


class DelayedPackets(_FakeStream):
    """The event timed out but a packet arrived before GetNextPacketSize."""

    def __init__(self, pcm: bytes, origin: float) -> None:
        super().__init__()
        self.pcm = pcm
        self.origin = origin
        self.offset = 0
        self.done = Event()

    def wait(self) -> bool:
        return False

    def packets(self) -> list[tuple[float, bytes]]:
        if self.offset >= len(self.pcm):
            self.done.set()
            time.sleep(0.01)
            return []
        first = self.offset
        self.offset += 640  # a 10 ms, mono float packet
        return [(self.origin + first / 64000, self.pcm[first : self.offset])]


def test_a_capture_timeout_with_audio_waiting_keeps_every_sample(
    tmp_path: Path,
) -> None:
    pcm, rate = sf.read(PUBLIC, frames=16000, dtype="float32")
    origin = time.perf_counter()
    stream = DelayedPackets(pcm.tobytes(), origin)
    capture = _FakeCapture()
    capture.stream = stream
    audio = SessionAudio(tmp_path / "audio")
    recorder = ClipRecorder(
        ClipStore(tmp_path / "clips.sqlite"),
        session_audio=audio,
        clock=lambda: origin,
        session_origin=origin,
    )
    received = bytearray()

    def frame(at: float, packet: bytes) -> None:
        if not received:
            time.sleep(0.32)  # caption work as the next packets accumulate
        received.extend(packet)
        recorder.frame("app", at, np.frombuffer(packet, dtype="<f4"))

    try:
        recorder.start("app", "Public", ClipMode.SESSION, session_id="test")
        capture.start(frame)
        assert stream.done.wait(4)
        capture.stop()
        recorder.stop("app")
        recorder.drain()
        assert np.array_equal(np.frombuffer(received, dtype="<f4"), pcm)
        [opus] = (audio.root / "test").glob("*.opus")
        assert sf.info(opus).frames == rate
    finally:
        capture.stop()
        recorder.close()


class CaptureWinMM:
    """Render submitted WinMM buffers in order against a real-time device clock."""

    def __init__(self) -> None:
        self.opens = 0
        self.ends_at = 0.0
        self.gaps: list[int] = []
        self.blocks: list[bytes] = []
        self.depth = 0
        self.inflight: list[tuple[float, Any]] = []

    def waveOutOpen(self, device: Any, *_args: Any) -> int:
        self.opens += 1
        device._obj.value = self.opens
        return 0

    def waveOutPrepareHeader(self, *_args: Any) -> int:
        return 0

    def waveOutWrite(self, _device: Any, pointer: Any, _size: int) -> int:
        header = pointer._obj
        self.tick()
        now = time.perf_counter()
        if self.blocks:
            self.gaps.append(round(max(0.0, now - self.ends_at) * 16000))
        self.blocks.append(ctypes.string_at(header.lpData, header.dwBufferLength))
        self.ends_at = max(now, self.ends_at) + header.dwBufferLength / 32000
        self.inflight.append((self.ends_at, header))
        self.depth = max(self.depth, len(self.inflight))
        return 0

    def tick(self) -> None:
        while self.inflight and self.inflight[0][0] <= time.perf_counter():
            self.inflight.pop(0)[1].dwFlags |= 1

    def waveOutUnprepareHeader(self, *_args: Any) -> int:
        return 0

    def waveOutReset(self, *_args: Any) -> int:
        for _, header in self.inflight:
            header.dwFlags |= 1
        self.inflight.clear()
        return 0

    def waveOutClose(self, *_args: Any) -> int:
        return 0


def test_history_play_streams_sample_continuously_across_lines(
    qapp: Any, tmp_path: Path
) -> None:
    from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
    from polyglotic_desktop.core.history import KeepFor, Retention
    from polyglotic_desktop.ports.history import SessionHeader, SessionLine
    from polyglotic_desktop.ui_next.archive_presentation import PLAYING_LINE_ROLE
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

    pcm, _ = sf.read(PUBLIC, frames=19200, dtype="float32")
    audio = SessionAudio(tmp_path / "audio")
    writer = audio.open("test", "app", "Public", 0)
    writer.write(pcm)
    writer.close()
    recorded = audio.recorded_session("test")
    assert recorded is not None
    device = CaptureWinMM()
    speaker = SpeakerThread(Mock(), voices.WaveOut)
    now = datetime(2026, 12, 11, tzinfo=UTC)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=now
    )
    stamp = now.isoformat()
    header = SessionHeader(
        "test", stamp, stamp, "app", "Public", "en", "Talk", "", True
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                "test",
                i + 1,
                stamp,
                text,
                "",
                spoken_language="en",
                start_ms=i * 600,
                end_ms=(i + 1) * 600,
            )
            for i, text in enumerate(("First line", "Second line"))
        ],
    )
    player = SessionPlayback(recorded, speaker, lambda *_: None)
    page = SessionPage(archive, header, playback=player, look=CaptionLook())
    with patch.object(voices, "_winmm", device):
        try:
            page.show()
            qapp.processEvents()
            player.play.click()
            highlighted: set[int] = set()

            def finished() -> bool:
                device.tick()
                highlighted.update(
                    i
                    for i in range(2)
                    if page.transcript.item(i).data(PLAYING_LINE_ROLE)
                )
                return bool(device.blocks) and player.play.text() == "Play"

            deadline = time.perf_counter() + 5
            while not finished() and time.perf_counter() < deadline:
                qapp.processEvents()
                time.sleep(0.002)
            assert finished()
            assert highlighted == {0, 1}
            assert device.opens == 1
            assert device.depth == 2 and max(device.gaps) == 0
            reference, _ = sf.read(writer.path, dtype="float32")
            expected = np.rint(np.clip(reference, -1, 32767 / 32768) * 32768)
            actual = np.frombuffer(b"".join(device.blocks), dtype="<i2")
            np.testing.assert_array_equal(actual, expected)
        finally:
            speaker.close()
            page.close()
            archive.close()
