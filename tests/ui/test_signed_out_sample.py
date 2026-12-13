"""Signed out, "Try it on a sample" plays with captions and sends nothing
(polyglotic-hq 1891; 1725 FINDINGS #5).

Each test runs the real app (`main.main`, as `tests.shell.recorder` runs
it) in a fresh offscreen Python, with `FakeServer` up, and turns the
sample on through Home's own sample button (the wired
`try_sample`). The track is a fixture written to the test's folder
(`sample_captions.track_path` points there); the sample's sound is the
recorder's fake, recorded, and its length is cut to a second so the whole
sample plays. Made-up text only.
"""

import contextlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import Any

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.sources import SAMPLE
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.ui import sample_captions

ROOT = Path(__file__).resolve().parents[2]
ZH, EN = Language("zh"), Language("en")
FIRST = "我们周末"
WHOLE = "我们周末一起去打游戏吧。"
MEANT = "Let's play games together this weekend."
SAMPLE_SECONDS = 1.0
TRACK: sample_captions.Track = [
    (
        0.1,
        CaptionUpdate(CaptionId("m1"), SAMPLE, CaptionKind.LIVE, (Clause(FIRST),), ZH),
    ),
    (
        0.4,
        CaptionUpdate(
            CaptionId("m1"),
            SAMPLE,
            CaptionKind.FINISHED,
            (
                Clause(
                    WHOLE,
                    {EN: MEANT},
                    {EN: (WordLink((2, 4), (30, 38), True, 0.9),)},
                ),
            ),
            ZH,
            (ZH,),
        ),
    ),
]


def drive(work_dir: str, out: str, case: str) -> None:
    """Run in the subprocess: start the app (signed out, or in for
    "signed_in"), wait for Home, turn the sample on, then as `case` says.
    Writes what the sample window showed, the sound's plays and stops, the
    track files looked for, and every request the server or HTTP saw."""
    import io
    import urllib.error

    import soundfile
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QPushButton
    from tests.shell import recorder as r

    from polyglotic_desktop.connection import tls
    from polyglotic_desktop.platform import sample

    work = Path(work_dir)
    main_mod = r.load_main_module(None, work)
    data = work / "data"
    dicts = r.make_sample_dictionaries(work / "dictionaries")
    updates = work / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    r.seed_data_folder(
        data,
        settings={
            "learning": "zh",
            "targets": ["en"],
            "whole_system": False,
            "apps": [],
            "first_run_step": "done",
        },
    )
    sample.SAMPLES = work
    soundfile.write(
        work / "zh.flac", [0.0] * int(SAMPLE_SECONDS * VAD_SAMPLE_RATE), VAD_SAMPLE_RATE
    )
    made = work / "zh.en.captions.json"
    track = [TRACK[0], (0.7, TRACK[1][1])] if case == "choose_source" else TRACK
    made.write_text(sample_captions.dumps(track), encoding="utf-8")
    looked_for: list[str] = []

    def track_path(found: Path, target: str) -> Path:
        looked_for.append(f"{found.stem}.{target}")
        return made if case != "no_track" else work / "none.captions.json"

    sample_captions.track_path = track_path  # type: ignore[assignment]
    sound: list[str] = []
    stops: list[float] = []

    class Sound(r._FakeSoundOut):
        def play(self, _audio: object, _rate: int) -> None:
            sound.append("play")

        def stop(self) -> None:
            stops.append(monotonic())
            sound.append("stop")

    r._FakeSoundOut = Sound  # type: ignore[misc]
    captures: list[str] = []  # the sample's capture started: the live path
    start_capture = sample.SampleCapture.start

    def started(self: sample.SampleCapture, on_audio: Any) -> None:
        captures.append("sample")
        start_capture(self, on_audio)

    sample.SampleCapture.start = started  # type: ignore[method-assign]
    http: list[str] = []

    def answer(request: Any, *_args: object, **_kwargs: object) -> object:
        url = request.full_url if hasattr(request, "full_url") else str(request)
        http.append(url)
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b"{}"))  # type: ignore[arg-type]

    tls.urlopen = answer  # type: ignore[assignment]
    state: dict[str, Any] = {}
    seen: dict[str, Any] = {"errors": []}
    server = r.FakeServer()

    def rows() -> list[str]:
        window = state["interface"].windows.windows.get("sample")
        if window is None:
            return []
        return [row.text for line in window.view.lines for row in line.rows]

    def guarded(step: Any) -> Any:
        def run() -> None:
            try:
                step()
            except Exception as error:  # noqa: BLE001 - written out for the test
                seen["errors"].append(repr(error))
                state["desktop"].quit.trigger()

        return run

    def run(_app: QApplication) -> None:
        wait_for_caption_until = 0.0
        chosen_at = 0.0

        def ready() -> None:
            hub = state.get("interface") and state["interface"].hub
            if not hub or hub.sample is None:
                QTimer.singleShot(20, ready)
                return
            QTimer.singleShot(300, guarded(start))

        def start() -> None:
            nonlocal wait_for_caption_until
            # Dismiss the startup sign-in prompt so Home and the overlay can show.
            if (
                case == "choose_source"
                and (dialog := QApplication.activeModalWidget()) is not None
            ):
                dialog.close()
            seen["before"] = {"http": len(http), "sockets": server.connections}
            home = state["interface"].hub.home
            sample_button = home.findChild(QPushButton, "picker.sample_button")
            assert sample_button is not None and sample_button.isEnabled()
            assert sample_button.property("kind") == "startCaptioning"
            sample_button.click()
            seen["on"] = state["interface"].hub.sources.sample_on
            seen["window_at_start"] = "sample" in state["interface"].windows.windows
            seen["sound_at_start"] = list(sound)
            wait_for_caption_until = monotonic() + 2
            QTimer.singleShot(10 if case == "choose_source" else 250, guarded(middle))

        def middle() -> None:
            nonlocal chosen_at
            seen["rows_first"] = rows()
            seen["connection"] = str(state["desktop"].connection)
            if case == "choose_source":
                interface = state["interface"]
                window = interface.windows.windows.get("sample")
                if (
                    window is None
                    or not window.isVisible()
                    or not shows(FIRST, seen["rows_first"])
                ) and monotonic() < wait_for_caption_until:
                    QTimer.singleShot(10, guarded(middle))
                    return
                seen["visible_before_choice"] = (
                    window is not None and window.isVisible()
                )
                chosen_at = monotonic()
                interface.hub.set_whole_system(True)
                seen["sound_at_choice"] = list(sound)
                seen["window_at_choice"] = "sample" in interface.windows.windows
                seen["sample_shown_at_choice"] = interface.hub.sources.sample_shown
                seen["http_at_choice"] = http[seen["before"]["http"] :]
                seen["sockets_at_choice"] = server.connections
                seen["captures_at_choice"] = list(captures)
            if case == "stop":
                state["interface"].hub.sample(False)
                seen["sound_at_stop"] = list(sound)
                seen["rows_at_stop"] = rows()
            QTimer.singleShot(1500, guarded(finish))

        def finish() -> None:
            hub = state["interface"].hub
            seen["rows_end"] = rows()
            seen["ended"] = hub.sources.sample_kept
            seen["on_at_end"] = hub.sources.sample_on
            seen["window_at_end"] = "sample" in state["interface"].windows.windows
            seen["sound"] = sound
            if chosen_at and stops:
                seen["first_stop_after_choice_ms"] = round(
                    (stops[0] - chosen_at) * 1000
                )
            seen["looked_for"] = looked_for
            seen["http"] = http
            seen["sockets"] = server.connections
            seen["captures"] = captures
            state["desktop"].quit.trigger()

        ready()

    try:
        fake_os = r._make_os_adapters(
            main_mod, r.EventLog(), data, os_name="linux-6", lock_held=False,
            signed_in=case == "signed_in", with_translocation=False,
            dictation=True, list_voices_at_start=False,
        )  # fmt: skip
        main_mod.os_adapters = lambda system=sys.platform: fake_os
        r._install_main_wrappers(
            main_mod, r.EventLog(), state,
            fake_updater=r._FakeUpdater(r.EventLog(), available=None, installed=False),
            on_linux_override=False, tray_available=True, on_exec=run, hang=None,
            work_dir=work,
        )  # fmt: skip
        r._install_run_health_wrappers(
            main_mod, r.EventLog(), state, work, short_freeze=False,
            crash_before_paint=False,
        )  # fmt: skip
        argv = [
            "--data", str(data), "--dictionaries", str(dicts),
            "--server", server.url, "--updates", str(updates),
        ]  # fmt: skip
        with contextlib.suppress(SystemExit):
            main_mod.main(argv)
    finally:
        server.stop()
    Path(out).write_text(json.dumps(seen, ensure_ascii=False), encoding="utf-8")


def shows(text: str, rows: list[str]) -> bool:
    """`text` in one of the rows (a live one ends in its ellipsis)."""
    return any(text in row for row in rows)


def run_app(case: str, tmp_path: Path) -> dict[str, Any]:
    out = tmp_path / f"{case}.json"
    code = (
        "import sys; from tests.ui.test_signed_out_sample import drive; "
        "drive(sys.argv[1], sys.argv[2], sys.argv[3])"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path / "run"), str(out), case],
        cwd=ROOT,
        env={**os.environ, "QT_QPA_PLATFORM": "offscreen"},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0 and out.is_file(), done.stderr[-3000:]
    found: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    assert found["errors"] == [], found["errors"]
    return found


def test_signed_out_the_sample_shows_its_made_captions_in_its_window(
    tmp_path: Path,
) -> None:
    seen = run_app("made", tmp_path)
    assert seen["on"] and seen["window_at_start"]
    assert seen["sound_at_start"] == ["play"]
    assert shows(FIRST, seen["rows_first"]), seen["rows_first"]
    assert shows(WHOLE, seen["rows_end"]) and shows(MEANT, seen["rows_end"]), seen
    # the sound played out: as signed in, its window stays for lookups
    assert seen["ended"] and not seen["on_at_end"] and seen["window_at_end"]
    assert seen["sound"] == ["play"]


def test_signed_out_nothing_is_sent(tmp_path: Path) -> None:
    seen = run_app("made", tmp_path)
    assert seen["ended"], seen  # the whole sample played
    # from turning it on to its end; before it, start-up's own requests (the
    # marketing default, signed out too) aren't the sample's
    assert seen["captures"] == []  # no capture, so no speech pipeline source
    assert "CONNECTING" not in seen["connection"], seen["connection"]  # no session
    sent = seen["http"][seen["before"]["http"] :]
    assert sent == [] and seen["sockets"] == seen["before"]["sockets"] == 0, seen


def test_signed_in_the_sample_still_goes_through_the_live_path(tmp_path: Path) -> None:
    seen = run_app("signed_in", tmp_path)
    assert seen["on"] and seen["window_at_start"]
    assert seen["sound_at_start"] == ["play"] and seen["captures"] == ["sample"]
    assert seen["looked_for"] == []  # the track is never loaded
    assert not shows(FIRST, seen["rows_end"]) and not shows(WHOLE, seen["rows_end"])


def test_stopping_the_sample_stops_its_sound_and_its_captions(tmp_path: Path) -> None:
    seen = run_app("stop", tmp_path)
    assert shows(FIRST, seen["rows_first"])
    assert seen["sound_at_stop"] == ["play", "stop"]  # at once
    assert seen["rows_at_stop"] == [] and seen["rows_end"] == []  # its window went
    assert not seen["ended"] and not seen["window_at_end"]
    assert seen["sound"] == ["play", "stop"]  # nothing after


def test_choosing_a_source_stops_the_signed_out_sample_immediately(
    tmp_path: Path,
) -> None:
    seen = run_app("choose_source", tmp_path)
    assert seen["visible_before_choice"] and shows(FIRST, seen["rows_first"]), seen
    assert not shows(WHOLE, seen["rows_first"]), seen["rows_first"]
    assert seen["sound_at_choice"] == ["play", "stop"], seen
    assert not seen["window_at_choice"] and not seen["sample_shown_at_choice"], seen
    assert seen["captures_at_choice"] == seen["http_at_choice"] == [], seen
    assert seen["sockets_at_choice"] == seen["before"]["sockets"] == 0, seen
    assert not seen["window_at_end"] and not seen["on_at_end"] and not seen["ended"], (
        seen
    )
    assert seen["sound"] == ["play", "stop"], seen
    assert seen["captures"] == seen["http"][seen["before"]["http"] :] == [], seen
    assert seen["sockets"] == 0, seen


def test_stopping_during_a_caption_leaves_no_timer_to_rearm() -> None:
    pending: list[Callable[[], None]] = []
    sound: list[str] = []

    def later(_ms: int, run: Callable[[], None]) -> Callable[[], None]:
        pending.append(run)
        return lambda: None

    def show(_update: CaptionUpdate) -> None:
        playback.stop()

    def play() -> Callable[[], None]:
        sound.append("play")
        return lambda: sound.append("stop")

    playback = sample_captions.MadeCaptions(show, lambda: sound.append("ended"), later)
    playback.start(TRACK, SAMPLE_SECONDS, play)
    pending.pop(0)()
    assert sound == ["play", "stop"]
    assert pending == [] and not playback.playing


def test_without_a_track_signed_out_is_as_today(tmp_path: Path) -> None:
    seen = run_app("no_track", tmp_path)
    assert seen["on"] and seen["window_at_start"]  # its window opens, as today
    assert seen["sound"] == [] and seen["rows_end"] == []  # and stays empty
    assert not seen["ended"]
    assert seen["captures"] == seen["http"][seen["before"]["http"] :] == [], seen
    assert seen["sockets"] == seen["before"]["sockets"] == 0, seen


def test_a_track_round_trips_through_its_file(tmp_path: Path) -> None:
    path = sample_captions.track_path(tmp_path / "zh.flac", "en")
    assert path.name == "zh.en.captions.json"
    path.write_text(sample_captions.dumps(TRACK), encoding="utf-8")
    assert sample_captions.track(tmp_path / "zh.flac", "en") == TRACK
    assert sample_captions.track(tmp_path / "zh.flac", "fr") is None
