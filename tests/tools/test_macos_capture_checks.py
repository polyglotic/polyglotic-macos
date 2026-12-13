"""The macOS job's capture part (polyglotic-hq 412): how it judges what a
capture heard, its verdicts and its plan - here on any OS; the captures
themselves run on GitHub's macOS machine (.github/workflows/macos.yml)."""

import json
import os
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from polyglotic_desktop.platform.macos import apps, capture
from polyglotic_desktop.platform.macos.capture import Format, Resampler, mono_float
from polyglotic_desktop.platform.replay import read_clip
from polyglotic_desktop.platform.sample import sample_file
from tools import macos_capture_checks as checks
from tools import macos_measure


def through_a_tap(audio: np.ndarray, rate: int = 16_000) -> np.ndarray:
    """`audio` as a tap delivers it: played at 48kHz in stereo, mixed down
    and resampled to 16kHz in 10 ms pieces, as capture.py does."""
    up = np.interp(
        np.arange(round(len(audio) * 48_000 / rate)) * (rate / 48_000),
        np.arange(len(audio)),
        audio,
    ).astype(np.float32)
    stereo = np.repeat(up, 2).astype("<f4").tobytes()
    form = Format(48_000.0, 2)
    resampler = Resampler(48_000.0)
    out = [
        resampler(mono_float(stereo[i : i + 480 * 8], form))
        for i in range(0, len(stereo), 480 * 8)
    ]
    return np.concatenate(out)


def fleurs() -> np.ndarray:
    sample = sample_file("zh")
    assert sample is not None
    return np.asarray(read_clip(sample), dtype=np.float32)


def test_a_capture_of_the_clip_follows_its_loudness_and_noise_does_not() -> None:
    """411's check 4: "compare the energy envelope with the clip". The tap
    starts at an unknown moment, so a stretch of it is matched anywhere in
    what played."""
    clip = fleurs()
    heard = np.concatenate([np.zeros(8_000, np.float32), through_a_tap(clip[40_000:])])
    played = checks.envelope(clip, 16_000)
    assert checks.likeness(checks.envelope(heard, 16_000), played) >= 0.9
    noise = np.random.default_rng(4).normal(0, 0.1, len(heard)).astype(np.float32)
    assert checks.likeness(checks.envelope(noise, 16_000), played) < checks.LIKE
    assert checks.likeness(np.zeros(100), played) == 0.0


def test_a_tap_that_started_late_and_ran_past_the_clip_follows_it() -> None:
    """polyglotic-hq 419: the app tap started about 1.5 s into a clip played
    once and listened past its end, so it heard more than the clip; judged
    only at lags where one held the other whole, it scored r = 0.14."""
    clip = fleurs()
    late = 24_000
    heard = np.concatenate(
        [through_a_tap(clip[late:]), np.zeros(late + 9_000, np.float32)]
    )
    assert len(heard) > len(clip)
    played = checks.envelope(clip, 16_000)
    assert checks.likeness(checks.envelope(heard, 16_000), played) >= 0.9
    noise = np.random.default_rng(5).normal(0, 0.1, len(heard)).astype(np.float32)
    assert checks.likeness(checks.envelope(noise, 16_000), played) < checks.LIKE


def test_a_short_stretch_of_a_looped_clip_is_found_in_the_loop() -> None:
    """The global, device and mic taps listen 10 s to the clip looped."""
    clip = fleurs()
    loop = checks.looped(clip, 16_000, 90)
    assert len(loop) == 90 * 16_000
    stretch = through_a_tap(loop[33 * 16_000 : 43 * 16_000])
    like = checks.likeness(
        checks.envelope(stretch, 16_000), checks.envelope(loop, 16_000)
    )
    assert like >= 0.9


def test_each_players_tone_is_told_apart_after_the_tap() -> None:
    """411's check 6: the first player's 1kHz, the second's 3kHz."""
    both = checks.tone(1000, 2) * 0 + checks.tone(3000, 2)
    heard = through_a_tap(both, 48_000)
    low, high = (checks.tone_level(heard, 16_000, hz) for hz in checks.TONES)
    assert high == pytest.approx(0.3, abs=0.03)
    assert low < 0.005
    assert checks.everything_else_verdict(False, low, high, True)[0] == checks.PASS
    assert checks.everything_else_verdict(False, high, high, True)[0] == checks.FAIL


def test_two_players_core_audio_calls_one_app_must_both_be_left_out() -> None:
    """Two copies of one app (one bundle ID) are one app to Polyglotic, so
    everything else leaves both out; and with no tap yet heard in the run,
    silence proves nothing."""
    assert checks.everything_else_verdict(True, 0.0, 0.001, True)[0] == checks.PASS
    assert checks.everything_else_verdict(True, 0.0, 0.2, True)[0] == checks.FAIL
    assert checks.everything_else_verdict(False, 0.0, 0.0, False)[0] == checks.UNKNOWN


@pytest.mark.parametrize(
    ("peak", "like", "error", "outcome"),
    [
        (0.3, 0.95, None, checks.PASS),
        (0.3, 0.95, "The app has closed.", checks.PASS),  # afplay finished
        (0.3, 0.2, None, checks.FAIL),  # sound, but not the clip's
        (0.0, None, None, checks.FAIL),
        (0.0, None, "not allowed", checks.UNKNOWN),  # the grant wasn't honoured
        (0.3, 0.95, "Couldn't start the tap: OSError", checks.FAIL),
    ],
)
def test_a_capture_of_something_playing_is_judged(
    peak: float, like: float | None, error: str | None, outcome: str
) -> None:
    assert checks.heard_verdict(peak, like, error)[0] == outcome


@pytest.mark.parametrize(
    ("peak", "after", "playing", "outcome"),
    [
        (0.0, 10.6, True, checks.PASS),  # 411's 5: within about 11 s
        (0.0, 14.0, True, checks.FAIL),
        (0.0, None, True, checks.FAIL),  # zeros, and never said
        (0.2, None, True, checks.UNKNOWN),  # the rows' removal didn't take
        (0.0, None, False, checks.UNKNOWN),  # no tap was opened
    ],
)
def test_the_permission_taken_away_must_be_said_within_about_eleven_seconds(
    peak: float, after: float | None, playing: bool, outcome: str
) -> None:
    assert checks.not_allowed_verdict(peak, after, playing, None)[0] == outcome


def test_the_clocks_drift_is_a_slope_and_restarts_are_counted() -> None:
    """411's check 9: 5 ms a minute, seen through jitter, after the first
    seconds."""
    rng = np.random.default_rng(9)
    lags = [
        (t, 0.1 + 0.005 * t / 60 + rng.normal(0, 0.002))
        for t in np.arange(0, 180, 0.01)
    ]
    assert checks.drift_ms_a_minute(lags) == pytest.approx(5.0, abs=0.2)
    assert checks.drift_ms_a_minute(lags[:100]) is None  # all inside the settling
    assert checks.drift_verdict(True, 3, 3.0)[0] == checks.PASS
    assert checks.drift_verdict(True, 30, 3.0)[0] == checks.FAIL
    assert checks.drift_verdict(False, 0, 3.0)[0] == checks.UNKNOWN


def test_only_a_fail_fails_the_job() -> None:
    unknown = checks.Result("mic", checks.UNKNOWN, "")
    passed = checks.Result("apps", checks.PASS, "")
    assert checks.exit_code([unknown, passed]) == 0
    assert checks.exit_code([unknown, checks.Result("drift", checks.FAIL, "")]) == 1
    found = checks.report([unknown, passed], {"macos": "26.1"})
    assert found["summary"] == {"pass": 1, "fail": 0, "unknown": 1}
    assert found["checks"][0] == {"check": "mic", "outcome": "unknown", "said": "",
                                  "facts": {}}  # fmt: skip


def test_the_permission_is_taken_away_last_and_the_packed_app_only_when_given(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Run the granted checks before the denied and never-asked cases.
    The latter restores the permission before a fresh picker and tap
    (polyglotic-hq 419 found the never-asked tap's open could be held).
    """
    assert checks.main(["out.json", "--dry-run", "--app", "dist/Polyglotic.app"]) == 0
    steps = capsys.readouterr().out.splitlines()
    assert steps[-3].startswith("not_allowed:") and "denied" in steps[-3]
    assert steps[-2].startswith("not_asked:") and "written back" in steps[-2]
    assert steps[-1].startswith("permission_restored:") and "fresh process" in steps[-1]
    assert any(s.startswith("packed:") for s in steps)
    assert not any(s.startswith("packed:") for s in checks.plan(None, 3))
    assert not [s for s in steps if s.startswith(("killall", "pkill"))]


@pytest.mark.parametrize("picker", ["unavailable", "absent", "idle", "playing"])
def test_the_child_records_the_pickers_state_before_opening_the_tap(
    picker: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture_pid = os.getpid() + 1
    source = apps.AudioProcess(
        1,
        fixture_pid,
        "example.player",
        "Player fixture",
        picker == "playing",
        "/Applications/Fixture.app/Contents/MacOS/Fixture",
    )
    listed = [] if picker == "absent" else [source]
    snapshot = SimpleNamespace(read=lambda: (listed, picker == "unavailable"))
    monkeypatch.setattr(apps, "audio_processes", snapshot)
    monkeypatch.setattr(checks, "time", SimpleNamespace(sleep=lambda _seconds: None))
    monkeypatch.setattr(checks, "write_wav", lambda path, _audio, _rate: path)

    @contextmanager
    def playing(_program: str, _wav: Path):
        yield SimpleNamespace(pid=fixture_pid)

    monkeypatch.setattr(checks, "playing", playing)
    captured: list[tuple[int, str]] = []

    def tap(pid: int, name: str) -> object:
        captured.append((pid, name))
        return object()

    monkeypatch.setattr(capture, "AppCapture", tap)
    monkeypatch.setattr(checks, "listen", lambda _tap, _seconds: checks.Listened())
    report = tmp_path / "child.json"
    assert checks.child_picker_tap(report) == 0
    found = json.loads(report.read_text(encoding="utf-8"))
    assert found["picker"] == picker
    assert found["playing"] is (picker == "playing")
    assert captured == (
        [(fixture_pid, "example.player")] if picker == "playing" else []
    )


def permission_run(tmp_path: Path) -> checks.Run:
    run = checks.Run.__new__(checks.Run)
    run.out = tmp_path / "capture.json"
    run.work = tmp_path / "scratch"
    run.work.mkdir()
    run.results = []
    run.facts = {}
    return run


@pytest.mark.parametrize(
    ("check", "picker", "peak", "like", "error", "outcome", "reason"),
    [
        (
            "not_allowed",
            "unavailable",
            0.0,
            None,
            None,
            "unknown",
            "picker was unavailable",
        ),
        ("not_allowed", "absent", 0.0, None, None, "unknown", "absent from the picker"),
        ("not_allowed", "idle", 0.0, None, None, "unknown", "fixture player as quiet"),
        (
            "not_allowed",
            "playing",
            0.0,
            None,
            "not allowed",
            "pass",
            "NOT_ALLOWED after",
        ),
        (
            "not_allowed",
            "playing",
            0.2,
            None,
            None,
            "unknown",
            "didn't take the permission away",
        ),
        ("permission_restored", "playing", 0.2, 0.9, None, "pass", "sound (peak"),
        (
            "permission_restored",
            "playing",
            0.2,
            0.2,
            None,
            "fail",
            "doesn't follow the clip",
        ),
        (
            "permission_restored",
            "playing",
            0.2,
            0.9,
            "not allowed",
            "fail",
            "still says NOT_ALLOWED",
        ),
        ("permission_restored", "playing", 0.2, None, None, "unknown", "no comparison"),
    ],
)
def test_the_harness_keeps_picker_and_permission_outcomes_separate(
    check: str,
    picker: str,
    peak: float,
    like: float | None,
    error: str | None,
    outcome: str,
    reason: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = permission_run(tmp_path)
    monkeypatch.setattr(run, "grant", lambda allowed=True: None)

    def shell(args: list[str], _seconds: int) -> dict[str, bool]:
        assert args[:3] == [sys.executable, "-m", "tools.macos_capture_checks"]
        assert args[-1] == "--child-picker-tap"
        child = Path(args[-2])
        assert child.parent == run.work
        child.write_text(
            json.dumps(
                {
                    "picker": picker,
                    "playing": picker == "playing",
                    "peak": peak,
                    "like": like,
                    "not_allowed_after": 10.6,
                    "error": error,
                }
            ),
            encoding="utf-8",
        )
        return {"ok": True}

    monkeypatch.setattr(checks, "sh", shell)
    getattr(run, check)()
    (result,) = run.results
    assert result.outcome == outcome and reason in result.said
    assert (
        json.loads(
            (tmp_path / f"{check.replace('_', '-')}.json").read_text(encoding="utf-8")
        )["picker"]
        == picker
    )


def test_the_restored_picker_and_tap_run_in_a_fresh_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = permission_run(tmp_path)
    steps: list[str] = []

    monkeypatch.setattr(
        checks, "sys", SimpleNamespace(platform="darwin", executable=sys.executable)
    )
    monkeypatch.setattr(checks, "Run", lambda *_args: run)
    monkeypatch.setattr(
        run, "blackhole", lambda: setattr(run, "blackhole_uid", "fixture")
    )
    for method in ("one_app", "everything_else", "while_looped"):
        monkeypatch.setattr(run, method, lambda: None)
    monkeypatch.setattr(
        run, "grant", lambda allowed=True: steps.append("grant" if allowed else "deny")
    )
    monkeypatch.setattr(run, "revoke", lambda: steps.append("revoke"))

    def shell(args: list[str], _seconds: int) -> dict[str, bool]:
        child = Path(args[-2])
        assert args[-1] == "--child-picker-tap" and not child.exists()
        steps.append(child.name)
        sound = child.name == "permission-restored.json"
        child.write_text(
            json.dumps(
                {
                    "picker": "playing",
                    "playing": True,
                    "peak": 0.4 if sound else 0.0,
                    "like": 0.8 if sound else None,
                    "not_allowed_after": None if sound else 10.6,
                    "error": None if sound else "not allowed",
                }
            ),
            encoding="utf-8",
        )
        return {"ok": True}

    monkeypatch.setattr(checks, "sh", shell)
    assert checks.main([str(run.out)]) == 0
    assert steps == [
        "grant",
        "deny",
        "not-allowed.json",
        "revoke",
        "not-asked.json",
        "grant",
        "permission-restored.json",
    ]
    assert [r.outcome for r in run.results] == ["pass", "pass", "pass"]


def test_the_second_player_is_afplays_bytes_without_its_restricted_flag(
    tmp_path: Path,
) -> None:
    """polyglotic-hq 419: `shutil.copy2` also copies a file's flags, and
    macOS refuses /usr/bin's restricted flag on the copy (run 1's
    PermissionError); the bytes alone, made runnable, are the second app."""
    afplay = tmp_path / "afplay"
    afplay.write_bytes(b"\xcf\xfa\xed\xfe a player")
    copy = checks.second_player(str(afplay), tmp_path)
    assert copy.name == "afplay-second" and copy.read_bytes() == afplay.read_bytes()
    assert sys.platform == "win32" or os.access(copy, os.X_OK)


def test_a_denied_row_says_denied() -> None:
    """The check's "Don't Allow": the grant's row, denied (auth_value 0) by
    the user's answer (auth_reason 2)."""
    allowed = macos_measure.grant("io.polyglotic.desktop", 0, 1)
    denied = macos_measure.grant("io.polyglotic.desktop", 0, 1, allowed=False)
    assert ",0,2,4,1," in allowed and ",0,0,2,1," in denied
    assert allowed.replace(",0,2,4,1,", ",0,0,2,1,") == denied


def test_a_capture_thread_is_found_where_it_waits() -> None:
    """What holds a capture that never opened is kept as the thread's
    stack: file names and functions, nothing else."""
    release = threading.Event()
    thread = threading.Thread(target=release.wait, name="AppCapture opening")
    thread.start()
    try:
        found = checks.stacks("AppCapture")
    finally:
        release.set()
        thread.join()
    (frames,) = found.values()
    assert any(":wait:" in f for f in frames)
    assert not any("/" in f or "\\" in f for f in frames)


@pytest.mark.skipif(__import__("sys").platform == "darwin", reason="runs it on a Mac")
def test_off_a_mac_it_runs_nothing(tmp_path: Path) -> None:
    assert checks.main([str(tmp_path / "out.json")]) == 2
    assert not (tmp_path / "out.json").exists()
