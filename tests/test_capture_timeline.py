"""Packet timing and device selection without native audio libraries."""

import pytest

from polyglotic_desktop.platform.timeline import (
    MAX_FILL_SEC,
    Stamper,
    Timeline,
    wanted_device,
)

SR = 16000


def samples(seconds: float) -> bytes:
    return b"\x01\x00\x00\x00" * round(seconds * SR)


def seconds(data: bytes) -> float:
    return len(data) / 4 / SR


def test_continuous_packets_pass_through() -> None:
    timeline = Timeline()
    out = timeline.packet(10.0, samples(0.01)) + timeline.packet(10.0101, samples(0.01))
    assert [start for start, _ in out] == pytest.approx([10.0, 10.01])
    assert timeline.end == pytest.approx(10.02)


def test_a_gap_becomes_silence() -> None:
    timeline = Timeline()
    timeline.packet(10.0, samples(0.01))
    out = timeline.packet(10.51, samples(0.01))
    (gap_start, gap), (start, _) = out
    assert gap_start == pytest.approx(10.01) and seconds(gap) == pytest.approx(0.5)
    assert set(gap) == {0} and start == pytest.approx(10.51)


def test_a_long_outage_is_filled_only_partly_then_skipped() -> None:
    timeline = Timeline()
    timeline.packet(10.0, samples(0.01))
    (_, gap), (start, _) = timeline.packet(70.0, samples(0.01))
    assert seconds(gap) == pytest.approx(MAX_FILL_SEC) and start == pytest.approx(70.0)


def test_an_overlap_is_dropped_so_time_only_moves_forward() -> None:
    timeline = Timeline()
    timeline.packet(10.0, samples(0.5))
    ((start, rest),) = timeline.packet(10.3, samples(0.3))
    assert start == pytest.approx(10.5) and seconds(rest) == pytest.approx(0.1)
    assert timeline.packet(10.0, samples(0.1)) == []


def test_idle_fills_silence_up_to_shortly_before_now() -> None:
    timeline = Timeline()
    assert timeline.idle(5.0) == []  # nothing captured yet
    timeline.packet(10.0, samples(0.01))
    assert timeline.idle(10.12) == []  # within the margin
    ((start, gap),) = timeline.idle(11.0)
    assert start == pytest.approx(10.01) and seconds(gap) == pytest.approx(0.74)


def test_an_ending_source_gets_enough_silence_to_finish_its_speech() -> None:
    timeline = Timeline()
    assert timeline.ending() == []  # nothing captured: nothing to finish
    timeline.packet(10.0, samples(0.5))
    ((start, tail),) = timeline.ending()
    assert start == pytest.approx(10.5) and set(tail) == {0}
    assert seconds(tail) > 0.8  # the pause that finishes a speech segment


def test_wanted_device_follows_the_proof_of_concept() -> None:
    assert wanted_device("usb", lambda: ["usb", "jack"], lambda: "jack") == "usb"
    assert wanted_device("usb", lambda: ["jack"], lambda: "jack") == "jack"  # unplugged
    assert wanted_device(None, lambda: ["usb", "jack"], lambda: "jack") == "jack"

    def broken() -> list[str]:
        raise OSError("no audio service")

    assert wanted_device("usb", broken, lambda: "jack") is None


def test_stamps_count_on_through_jittery_arrivals() -> None:
    stamp = Stamper()
    first = stamp(10.010, 0.010)
    second = stamp(10.035, 0.010)  # arrived 15ms late
    third = stamp(10.028, 0.010)
    assert first == pytest.approx(10.0)
    assert second == pytest.approx(10.01) and third == pytest.approx(10.02)


def test_stamps_start_again_after_a_stall() -> None:
    stamp = Stamper()
    stamp(10.01, 0.01)
    assert stamp(11.0, 0.01) == pytest.approx(10.99)  # 1s lost: from its arrival
