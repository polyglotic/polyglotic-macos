"""Play the sample with captions while signed out without sending anything."""

import json
import os
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from time import monotonic
from typing import Any
from unittest.mock import Mock

import pytest
from tests.shell.offscreen import OffscreenApp, run_journey
from tests.shell.probe import send_result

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


@pytest.fixture(scope="module", name="shell_inputs")
def share_shell_inputs(bundled_dictionaries: Path) -> Iterator[None]:
    """Share only immutable inputs between fresh shell processes."""
    from tests.shell import recorder

    from polyglotic_desktop.ui.theme import MARGIN
    from polyglotic_desktop.ui_next.kit import style

    colours = (MARGIN.light.ACCENT_TEXT, MARGIN.dark.ACCENT_TEXT)
    ticks = {colour: style.tick(colour) for colour in colours}
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(recorder.TICKS_ENV, json.dumps(ticks))
        patch.setenv(recorder.DICTIONARY_TEMPLATE_ENV, str(bundled_dictionaries))
        # Speech detection otherwise opens a telemetry SQLite store per child.
        patch.setenv("ORT_DISABLE_TELEMETRY", "1")
        yield


def single_launch(work: str, settings: Mapping[str, object]) -> OffscreenApp:
    """In a disposable child, load the startup profile but keep later edits in memory."""
    from tests.shell import recorder

    def dictionaries(folder: Path) -> Path:
        recorder.link_sample_dictionaries(
            folder, Path(os.environ[recorder.DICTIONARY_TEMPLATE_ENV])
        )
        return folder

    health = recorder._install_run_health_wrappers

    def observe_health(
        main: Any, log: Any, state: Any, work_dir: Path, **options: Any
    ) -> None:
        # Only the shell quit-deadline tests need a timestamp file.
        health(main, log, state, None, **options)

    patch = pytest.MonkeyPatch()
    patch.setattr(recorder, "_install_run_health_wrappers", observe_health)
    recorder.recording_outputs(patch, persist_settings=False)
    patch.setattr(recorder, "make_sample_dictionaries", dictionaries)
    return OffscreenApp(work, settings)


def drive(work_dir: str, case: str) -> None:
    """Run in the subprocess: start the app (signed out, or in for
    "signed_in"), wait for Home, turn the sample on, then as `case` says.
    Reports what the sample window showed, the sound's plays and stops, the
    track files looked for, and every request the server or HTTP saw."""
    import io
    import urllib.error

    import soundfile
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QPushButton
    from tests.shell import recorder as r

    from polyglotic_desktop.connection import tls
    from polyglotic_desktop.platform import sample

    journey = single_launch(
        work_dir,
        {
            "learning": "zh",
            "targets": ["en"],
            "whole_system": False,
            "apps": [],
            "first_run_step": "done",
            "history_enabled": False,
        },
    )
    # Keep sample discovery, FLAC decoding and timed playback real. Only
    # substitute the bytes for the bundled clip so playback lasts one second.
    audio = io.BytesIO()
    soundfile.write(
        audio,
        [0.0] * int(SAMPLE_SECONDS * VAD_SAMPLE_RATE),
        VAD_SAMPLE_RATE,
        format="FLAC",
    )
    read = soundfile.read

    def read_audio(file: object, *args: Any, **kwargs: Any) -> Any:
        if file == str(sample.SAMPLES / "zh.flac"):
            file = io.BytesIO(audio.getvalue())
        return read(file, *args, **kwargs)

    soundfile.read = read_audio
    looked_for: list[str] = []

    def track_path(found: Path, target: str) -> Path:
        looked_for.append(f"{found.stem}.{target}")
        track = [TRACK[0], (0.7, TRACK[1][1])] if case == "choose_source" else TRACK
        made = Mock(spec=Path)
        made.is_file.return_value = case != "no_track"
        made.read_text.return_value = sample_captions.dumps(track)
        return made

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
    state = journey.state
    seen: dict[str, Any] = {"errors": []}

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
            seen["before"] = {"http": len(http), "sockets": journey.server.connections}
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
                seen["sockets_at_choice"] = journey.server.connections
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
            seen["sockets"] = journey.server.connections
            seen["captures"] = captures
            state["desktop"].quit.trigger()

        ready()

    journey.run(run, signed_in=case == "signed_in")
    send_result(seen)


def shows(text: str, rows: list[str]) -> bool:
    """`text` in one of the rows (a live one ends in its ellipsis)."""
    return any(text in row for row in rows)


def run_app(case: str, tmp_path: Path) -> dict[str, Any]:
    code = (
        "import sys; from tests.ui.test_signed_out_sample import drive; "
        "drive(sys.argv[1], sys.argv[2])"
    )
    found = run_journey(tmp_path, code, case)
    assert found["errors"] == [], found["errors"]
    return found


@pytest.mark.row(80)
@pytest.mark.usefixtures("shell_inputs")
def test_signed_out_the_sample_shows_its_made_captions_without_sending_anything(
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

    # from turning it on to its end; before it, start-up's own requests (the
    # marketing default, signed out too) aren't the sample's
    assert seen["captures"] == []  # no capture, so no speech pipeline source
    assert "CONNECTING" not in seen["connection"], seen["connection"]  # no session
    sent = seen["http"][seen["before"]["http"] :]
    assert sent == [] and seen["sockets"] == seen["before"]["sockets"] == 0, seen


@pytest.mark.usefixtures("shell_inputs")
def test_signed_in_the_sample_still_goes_through_the_live_path(
    tmp_path: Path,
) -> None:
    seen = run_app("signed_in", tmp_path)
    assert seen["on"] and seen["window_at_start"]
    assert seen["sound_at_start"] == ["play"] and seen["captures"] == ["sample"]
    assert seen["looked_for"] == []  # the track is never loaded
    assert not shows(FIRST, seen["rows_end"]) and not shows(WHOLE, seen["rows_end"])


@pytest.mark.usefixtures("shell_inputs")
def test_stopping_the_sample_stops_its_sound_and_its_captions(tmp_path: Path) -> None:
    seen = run_app("stop", tmp_path)
    assert shows(FIRST, seen["rows_first"])
    assert seen["sound_at_stop"] == ["play", "stop"]  # at once
    assert seen["rows_at_stop"] == [] and seen["rows_end"] == []  # its window went
    assert not seen["ended"] and not seen["window_at_end"]
    assert seen["sound"] == ["play", "stop"]  # nothing after


@pytest.mark.usefixtures("shell_inputs")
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


@pytest.mark.usefixtures("shell_inputs")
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
