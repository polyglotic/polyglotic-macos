"""Regression checks for the shell recorder's fake capture threading."""

from __future__ import annotations

import threading

from tests.shell.recorder import EventLog, _FakeCapture


def test_start_delivers_first_frame_off_main_thread() -> None:
    log = EventLog()
    capture = _FakeCapture(log, "system")
    entered = threading.Event()
    release = threading.Event()
    threads: list[threading.Thread] = []
    frames: list[tuple[float, int]] = []

    def on_audio(start: float, samples: bytes) -> None:
        threads.append(threading.current_thread())
        entered.set()
        assert release.wait(timeout=5.0)
        frames.append((start, len(samples)))

    capture.start(on_audio)
    assert entered.wait(timeout=5.0)
    assert threads == [threads[0]]
    assert threads[0] is not threading.main_thread()

    release.set()
    capture.stop()
    assert not threads[0].is_alive()
    assert frames == [(0.0, 1600 * 4)]
    assert log.start == ["capture.system.start"]
    assert log.stop == ["capture.system.stop"]


def test_stop_joins_active_worker_and_repeated_start_replaces_it() -> None:
    log = EventLog()
    capture = _FakeCapture(log, "mic")
    first_entered = threading.Event()
    first_release = threading.Event()
    second_done = threading.Event()
    seen: list[threading.Thread] = []
    calls = 0

    def on_audio(_start: float, _samples: bytes) -> None:
        nonlocal calls
        calls += 1
        seen.append(threading.current_thread())
        if calls == 1:
            first_entered.set()
            assert first_release.wait(timeout=5.0)
        else:
            second_done.set()

    capture.start(on_audio)
    assert first_entered.wait(timeout=5.0)
    first_release.set()
    capture.start(on_audio)
    assert not seen[0].is_alive()
    assert second_done.wait(timeout=5.0)
    capture.stop()
    assert not seen[1].is_alive()
    assert calls == 2


def test_level_zero_does_not_spawn_worker() -> None:
    log = EventLog()
    capture = _FakeCapture(log, "quiet", level=0.0)
    called = False

    def on_audio(_start: float, _samples: bytes) -> None:
        nonlocal called
        called = True

    capture.start(on_audio)
    capture.stop()
    assert not called
    assert log.start == ["capture.quiet.start"]
    assert log.stop == ["capture.quiet.stop"]
