"""Start the app offscreen with legacy dictation and re-speaking settings.

    python -m tests.sandbox.dictation_journey --work-dir DIR --out OUT.json

Only the OS edge is stood in (`tests.shell.recorder`'s adapters, as the
shell net uses them): held keys hand their callbacks to this driver, the
mic hands on a synthetic tone, and typing lands in a list.
The server is `tests.fake_server.FakeServer`, which answers each speech
frame with a stand-in caption. Inside the app's own event loop the driver:

0. turns off the tray's "Caption my own speech" (the first caption window
   shows it by default, and dictation then types the mic's captions,
   which a synthetic tone never gets past speech detection);
1. holds dictation's key, lets go, and waits for the typed answer;
2. lists every widget's object name and class, and any dialog shown;
3. changes one setting (the interface's text size), so the file is saved;
4. quits through the app's own Quit.

OUT gets the hold timing, what was typed, what the server was sent and the
settings file after the quit, for `test_dictation_journey.py` to judge.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import sys
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog
from tests.fake_server import FakeServer
from tests.sandbox.dictation_timing import HoldTiming
from tests.shell import recorder as shell
from tests.shell.probe import send_result

from polyglotic_desktop.ports.capture import AudioCallback
from polyglotic_desktop.ui.app import ConnectionState

DICTATION_KEY = "right_ctrl"
THEIRS_KEY = "f9"
THEIRS_V2_KEY = "ctrl+alt+comma"

OLD_SETTINGS: dict[str, object] = {
    "dictation": True,
    "dictation_key": DICTATION_KEY,
    "dictation_language": "fr",
    "dictation_australian": True,
    "spelling_hints": ["Zorblat", "Quenvi"],
    "legacy_respeaking": True,
    "type_theirs": True,
    "respeak_key": THEIRS_KEY,
    "last_respeak_key": "f7",
    "respeak_key_v2": THEIRS_V2_KEY,
    "last_respeak_key_v2": "ctrl+alt+period",
    "type_what": "translation",
}
"""Synthetic settings with a valid non-default value for each retired key."""

RETIRED_NAMES = (
    "spoken_nudge",
    "spoken_nudge.question",
    "languages.spelling_hints",
    "settings.dictation_language",
    "settings.dictation_australian",
    "hotkeys.respeak_what",
    "settings.hotkeys.respeak_what",
)
"""The object names of the retired rows: none may exist any more."""

RETIRED_MODULES = (
    "polyglotic_desktop.ui.respeaking",
    "polyglotic_desktop.ui_next.spoken_nudge",
)
"""Legacy re-speaking and the nudge: deleted, so never loaded."""

HOLD_MS = 700
"""How long each key is held, in milliseconds: past dictation's too-short
hold, well inside one piece."""

WAIT_SEC = 20.0
"""How long the driver waits for each typed answer before giving up."""

LOGGED = re.compile(r"dictat|type_theirs|typing|session|connect|speech|rror|Traceback")
"""The app log's lines kept in OUT when a step gave up, to say why."""

TONE_SEC = 1.2
TONE_RATE = 16000
"""The stand-in mic delivers a tone at the capture rate (`VAD_SAMPLE_RATE`)."""


def tone() -> bytes:
    times = np.arange(int(TONE_SEC * TONE_RATE)) / TONE_RATE
    return (0.2 * np.sin(2 * np.pi * 220 * times)).astype("<f4").tobytes()


class ToneCapture:
    """A capture that hands on one synthetic tone when started."""

    def __init__(
        self, label: str, heard: list[str], timing: HoldTiming | None = None
    ) -> None:
        self.label, self.heard = label, heard
        self._timing = timing

    def start(self, on_audio: AudioCallback) -> None:
        self.heard.append(self.label)
        self.opened_by = [
            f"{Path(frame.filename).name}:{frame.lineno}"
            for frame in traceback.extract_stack()[-5:-1]
        ]
        if self._timing is not None and any(
            at.startswith("dictation_mic.py:") for at in self.opened_by
        ):
            self._timing.mic_started()
        on_audio(time.perf_counter(), tone())

    def stop(self) -> None:
        pass

    @property
    def capturing(self) -> str | None:
        return f"Stand-in {self.label}"

    @property
    def error(self) -> str | None:
        return None


class HeldKey:
    """The OS's held key: registered, its callbacks kept for the driver."""

    def start(self) -> bool:
        return True

    def stop(self) -> None:
        pass


def run(work_dir: Path, *, shared_key: bool = False) -> dict[str, Any]:
    main_mod = shell.load_main_module(None, work_dir)
    log = shell.EventLog()
    state: dict[str, Any] = {}
    data = work_dir / "data"
    dicts = shell.make_sample_dictionaries(work_dir / "dictionaries")
    updates = work_dir / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    old_file: dict[str, object] = {
        "learning": "zh",
        "whole_system": False,
        "apps": [],
        "first_run_step": "done",
        **OLD_SETTINGS,
    }
    if shared_key:
        old_file.update(respeak_key="", respeak_key_v2=None)
    old_file["changed"] = sorted(old_file)  # each a choice, as a 0.1.8+ file says
    shell.use_memory_stores(main_mod)
    shell.seed_data_folder(data, settings=old_file, with_consent=False)
    keys: dict[str, tuple[Callable[[], None], Callable[[], None]]] = {}
    typed: list[str] = []
    heard: list[str] = []
    timing = HoldTiming()
    found: dict[str, Any] = {"typed": typed, "heard": heard, "steps": [], "why": {}}

    def hold_key(
        key: str,
        down: Callable[[], None],
        up: Callable[[], None],
        _other: Callable[[], None],
    ) -> HeldKey:
        keys[key] = (down, up)
        return HeldKey()

    def type_text(text: str) -> bool:
        typed.append(text)
        return True

    captures: list[ToneCapture] = []

    def opened(capture: ToneCapture) -> ToneCapture:
        captures.append(capture)
        return capture

    server = FakeServer()
    base = shell._make_os_adapters(main_mod, log, data, dictation=True)
    system = dataclasses.replace(
        base,
        hold_key=hold_key,
        type_text=type_text,
        keyboard_window=lambda: 0x100,
        mic_capture=lambda _device: opened(ToneCapture("mic", heard, timing)),
    )
    main_mod.boot.os_adapters = lambda system_name=sys.platform: system

    def step(name: str) -> None:
        found["steps"].append(name)

    def diagnosis() -> dict[str, object]:
        """Where things stood: each typing's stage and outcome, what the
        server was sent and the connection."""
        found_now: dict[str, object] = {
            "hold_timing": timing.snapshot(),
            "sent": server.types(),
            "speech": len(server.speech),
            "connection": str(state["desktop"].connection),
        }
        if (typing := state.get("dictating")) is not None:
            found_now["dictating"] = (
                f"{typing.dictation.stage} {typing.dictation.said}"
                f" live={sorted(typing._live)} shared={sorted(typing._shared)}"
            )
        found_now["captures"] = opened_by()
        found_now["windows"] = [
            f"{key} {window.source} visible={window.isVisible()}"
            for key, window in state["interface"].windows.windows.items()
        ]
        return found_now

    def opened_by() -> list[list[str]]:
        """Each stand-in capture started: its label, then where from."""
        return [[c.label, *getattr(c, "opened_by", ())] for c in captures]

    def wait_then(
        done: Callable[[], bool], then: Callable[[], None], what: str
    ) -> None:
        began = time.monotonic()

        def look() -> None:
            if done():
                then()
            elif time.monotonic() - began > WAIT_SEC:
                step(f"gave up waiting for {what}")
                found["why"][what] = diagnosis()
                then()  # the rest of the journey still says what it can
            else:
                QTimer.singleShot(100, look)

        look()

    def hold(key: str, then: Callable[[], None]) -> None:
        down, up = keys[key]
        step(f"hold {key}")
        desktop = state["desktop"]
        desktop.connection_changed.connect(
            lambda connection, _retry_in: timing.connection_changed(
                listening=connection is ConnectionState.LISTENING
            )
        )
        timing.key_down(listening=desktop.connection is ConnectionState.LISTENING)
        down()

        def let_go() -> None:
            timing.key_up()
            up()
            then()

        QTimer.singleShot(HOLD_MS, let_go)

    def look_around() -> None:
        found["hold_timing"] = timing.snapshot()
        app = QApplication.instance()
        assert app is not None
        widgets = QApplication.allWidgets()
        found["names"] = sorted({w.objectName() for w in widgets if w.objectName()})
        found["classes"] = sorted({type(w).__name__ for w in widgets})
        found["dialogs"] = [
            type(w).__name__
            for w in QApplication.topLevelWidgets()
            if isinstance(w, QDialog) and w.isVisible()
        ]
        found["settings_sent"] = server.of_type("settings")
        found["sent"] = [m for m in server.messages if m.get("type") != "speech"]
        found["modules"] = sorted(m for m in sys.modules if m.startswith("polyglotic"))
        found["speech_sent"] = [
            (header.source.id, header.kind) for header, _audio in server.speech
        ]
        step("looked around")
        state["desktop"].settings.update(interface_text_size="larger")
        quit_app()

    def quit_app() -> None:
        step("quit")
        state["desktop"].quit.trigger()

    def drive(_app: QApplication) -> None:
        try:
            wait_then(
                lambda: DICTATION_KEY in keys,
                my_speech_off,
                "the keys",
            )
        except Exception:  # noqa: BLE001 - said in OUT, then quit
            found["error"] = traceback.format_exc()
            quit_app()

    def typed_while(what: str, then: Callable[[], None]) -> Callable[[], None]:
        """Wait for `what` to type once, keep what it typed, then go on."""
        before = len(typed)

        def kept() -> None:
            found[f"{what} typed"] = typed[before:]
            then()

        return lambda: wait_then(lambda: len(typed) > before, kept, what)

    def my_speech_off() -> None:
        step("caption my own speech off")
        own_speech = state["desktop"].caption_mic  # the tray's item
        if own_speech.isChecked():
            own_speech.trigger()
        wait_then(
            lambda: not state["desktop"].settings.value.caption_mic,
            dictate,
            "the mic's captions off",
        )

    def dictate() -> None:
        hold(DICTATION_KEY, typed_while("dictation", look_around))

    shell._install_main_wrappers(
        main_mod,
        log,
        state,
        fake_updater=shell._FakeUpdater(log, available=None, installed=False),
        on_linux_override=False,
        tray_available=True,
        on_exec=drive,
        work_dir=work_dir,
    )
    argv = [
        "--data",
        str(data),
        "--dictionaries",
        str(dicts),
        "--server",
        server.url,
        "--updates",
        str(updates),
    ]
    exit_code: int | str | None = None
    try:
        main_mod.main(argv)
    except SystemExit as ended:
        exit_code = ended.code if isinstance(ended.code, int) else str(ended.code)
    finally:
        server.stop()
        updates_obj = state.get("updates")
        if updates_obj is not None and not updates_obj._worker._shutdown:
            updates_obj._worker.shutdown(wait=False, cancel_futures=True)
    found["exit_code"] = exit_code
    found["keys"] = sorted(keys)
    found["captures"] = opened_by()
    found["on_disk"] = json.loads((data / "settings.json").read_text("utf-8"))
    log_file = data / "logs" / "polyglotic.log"
    if found["why"] and log_file.exists():
        lines = log_file.read_text("utf-8", errors="replace").splitlines()
        found["log"] = [line[-300:] for line in lines if LOGGED.search(line)][-60:]
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, required=True)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--shared-key", action="store_true")
    args = parser.parse_args()
    found = run(args.work_dir, shared_key=args.shared_key)
    if args.out is None:
        send_result(found)
    else:
        args.out.write_text(json.dumps(found, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
