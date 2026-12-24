"""Microphone dictation still works with legacy settings.

Retired controls stay hidden and saves preserve their keys. The driver
runs in a separate process because `main` creates its own QApplication.
"""

import os
import subprocess
import sys
from typing import Any

# Keep `tests/conftest.py`'s `NEEDS_QT` detector aware that this file runs
# Qt (in an offscreen subprocess), so environments without libGL skip it.
import PySide6.QtWidgets  # noqa: F401
import pytest
from tests.sandbox.dictation_journey import (
    DICTATION_KEY,
    OLD_SETTINGS,
    RETIRED_MODULES,
    RETIRED_NAMES,
    THEIRS_KEY,
    THEIRS_V2_KEY,
)
from tests.shell.probe import read_result

JOURNEY_TIMEOUT_SEC = 180

STAND_IN = "Stand-in caption, finished. "
"""What `tests.fake_server.caption_for` answers a finished speech frame
with, as typed: dictation's text needs no change."""


def held(journey: dict[str, Any], label: str) -> bool:
    """A stand-in capture called `label` was opened for a key's hold."""
    return any(
        capture[0] == label and any("dictation_mic.py" in at for at in capture[1:])
        for capture in journey["captures"]
    )


@pytest.fixture(scope="module", params=("separate", "shared"))
def journey(
    tmp_path_factory: pytest.TempPathFactory, request: pytest.FixtureRequest
) -> dict[str, Any]:
    work = tmp_path_factory.mktemp("dictation_journey")
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "tests.sandbox.dictation_journey",
            "--work-dir",
            str(work / "run"),
            *(["--shared-key"] if request.param == "shared" else []),
        ],
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"),
        capture_output=True,
        text=True,
        timeout=JOURNEY_TIMEOUT_SEC,
        check=False,
    )
    assert done.returncode == 0, (
        f"the journey failed (exit {done.returncode}):\n"
        f"STDOUT:\n{done.stdout[-3000:]}\nSTDERR:\n{done.stderr[-3000:]}"
    )
    found = read_result(done.stdout)
    assert "error" not in found, found["error"]
    found["shared_key"] = request.param == "shared"
    return found


def test_the_app_starts_and_quits_on_the_old_file(journey: dict[str, Any]) -> None:
    assert journey["exit_code"] in (0, None), journey["steps"]
    assert journey["steps"][-1] == "quit"
    gave_up = [s for s in journey["steps"] if s.startswith("gave up")]
    assert not gave_up, (journey["hold_timing"], journey["why"], journey.get("log"))
    assert DICTATION_KEY in journey["keys"]
    assert {THEIRS_KEY, THEIRS_V2_KEY}.isdisjoint(journey["keys"])


def test_hold_reports_mic_and_session_timing(journey: dict[str, Any]) -> None:
    timing = journey["hold_timing"]
    if "dictation" in journey["why"]:
        assert journey["why"]["dictation"]["hold_timing"] == timing
    assert set(timing) == {"key_down_ms", "mic_start_ms", "listening_ms", "key_up_ms"}
    for value in timing.values():
        assert type(value) is int and 0 <= value <= JOURNEY_TIMEOUT_SEC * 1000, timing
    assert timing["key_down_ms"] == 0 < timing["key_up_ms"]
    assert timing["mic_start_ms"] <= timing["key_up_ms"]


def test_the_dictation_key_records_and_types_what_was_heard(
    journey: dict[str, Any],
) -> None:
    # the hold opened the mic itself (`DictationMic`), not the mic's captions
    assert held(journey, "mic")
    assert journey["speech_sent"][0] == ["dictation", "finished"]
    # Australian spelling and a forced language in the file: unread, typed as heard
    assert journey["dictation typed"] == [STAND_IN]


def test_no_retired_control_or_dialog_is_left(journey: dict[str, Any]) -> None:
    names = set(journey["names"])
    # Settings was built, so the absences below mean something
    assert {"settings.dictation", "settings.dictation_key"} <= names
    assert "settings.hotkeys.respeak" not in names
    assert not names & set(RETIRED_NAMES)
    assert not [c for c in journey["classes"] if "Nudge" in c]
    assert not set(journey["modules"]) & set(RETIRED_MODULES)
    assert journey["dialogs"] == []  # no forced dictation-language dialog


def test_spelling_hints_stay_off_the_wire(journey: dict[str, Any]) -> None:
    assert journey["settings_sent"], journey["sent"]  # the session's settings went out
    for message in journey["sent"]:  # the file's hints: never sent
        assert not message.get("spelling_hints"), message["type"]


def test_the_retired_keys_stay_on_disk_through_the_save(
    journey: dict[str, Any],
) -> None:
    on_disk = journey["on_disk"]
    assert on_disk["interface_text_size"] == "larger"  # the driver's change: saved
    for key in (
        "dictation_language",
        "dictation_australian",
        "spelling_hints",
        "legacy_respeaking",
        "last_respeak_key",
        "last_respeak_key_v2",
        "type_theirs",
        "type_what",
    ):
        assert on_disk[key] == OLD_SETTINGS[key], key
    assert on_disk["respeak_key"] == ("" if journey["shared_key"] else THEIRS_KEY)
    assert on_disk["respeak_key_v2"] == (
        None if journey["shared_key"] else THEIRS_V2_KEY
    )
