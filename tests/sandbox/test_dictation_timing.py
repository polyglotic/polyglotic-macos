"""One synthetic hold, driven without Qt or a real clock."""

import json

from tests.sandbox.dictation_timing import HoldTiming


def test_hold_timing_distinguishes_missed_mic_and_late_session() -> None:
    now = 1234.0
    missed = HoldTiming(lambda: now)
    missed.mic_started()
    missed.connection_changed(listening=True)
    assert missed.snapshot() == {
        "key_down_ms": None,
        "mic_start_ms": None,
        "listening_ms": None,
        "key_up_ms": None,
    }
    missed.key_down(listening=False)
    now += 0.125
    missed.connection_changed(listening=True)
    now += 0.5
    missed.key_up()
    now += 0.125
    missed.mic_started()
    missed.connection_changed(listening=True)
    assert json.loads(json.dumps(missed.snapshot())) == {
        "key_down_ms": 0,
        "mic_start_ms": None,
        "listening_ms": 125,
        "key_up_ms": 625,
    }

    late = HoldTiming(lambda: now)
    late.key_down(listening=False)
    now += 0.025
    late.mic_started()
    late.connection_changed(listening=False)
    now += 0.675
    late.key_up()
    assert late.snapshot() == {
        "key_down_ms": 0,
        "mic_start_ms": 25,
        "listening_ms": None,
        "key_up_ms": 700,
    }
    now += 0.25
    late.connection_changed(listening=True)
    now += 0.5
    late.connection_changed(listening=True)
    assert late.snapshot() == {
        "key_down_ms": 0,
        "mic_start_ms": 25,
        "listening_ms": 950,
        "key_up_ms": 700,
    }

    ready = HoldTiming(lambda: now)
    ready.key_down(listening=True)
    assert ready.snapshot() == {
        "key_down_ms": 0,
        "mic_start_ms": None,
        "listening_ms": 0,
        "key_up_ms": None,
    }
    ready.mic_started()
    now += 0.7
    ready.mic_started()
    ready.key_up()
    now += 0.1
    ready.key_down(listening=False)
    ready.key_up()
    ready.connection_changed(listening=False)
    ready.connection_changed(listening=True)
    assert ready.snapshot() == {
        "key_down_ms": 0,
        "mic_start_ms": 0,
        "listening_ms": 0,
        "key_up_ms": 700,
    }
