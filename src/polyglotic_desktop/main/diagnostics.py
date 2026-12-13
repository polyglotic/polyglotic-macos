# ruff: noqa: I001

"""Private startup diagnostics used by the command-line check modes."""

from __future__ import annotations

import contextlib
import gzip
import importlib.util
import json
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import qVersion
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop import tunable_config
from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.adapters.sqlite_learning import set_aside_in, unreadable_in
from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.listening.hotkeys import keys as hotkey_keys
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main.host import OsAdapters
from polyglotic_desktop.ports.capture import AudioCapture, PlayingApp
from polyglotic_desktop.ports.updates import Updater
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.core.listening.hotkeys import Platform
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.placement import Rect


def _diagnostic_open_url(request: Any, timeout: float) -> Any:
    from polyglotic_desktop.connection import tls

    return tls.urlopen(request, timeout)


@dataclass(frozen=True)
class StartupServices:
    """The ordinary startup operations reused by the install diagnostics."""

    installed: Callable[[], bool]
    this_copys_release: Callable[[], Any]
    programs_library_path: Callable[[], str]
    os_adapters: Callable[[], Any]
    learner_dictionary: Callable[[bool], str]
    learner_tools: Callable[..., Any]
    new_interface: Callable[..., Any]
    new_report: Callable[..., Any]
    installer_packs: Callable[[Path], Path]
    updater: Callable[[str], Updater]
    window_theme: Callable[[], Any]
    wire_caption_windows: Callable[..., Any]
    wire_transcripts: Callable[..., None]
    open_pack: Callable[..., Any]
    updates: str
    feed_keys: tuple[str, ...]
    rfc8032_test_1: tuple[str, bytes]
    lazy_exports: Mapping[str, tuple[str, str]]
    load_lazy_export: Callable[[str], Any]


class NoApps:
    """The apps with sound, for the install check: none - it looks at
    nothing on the PC."""

    def playing_apps(self) -> list[PlayingApp]:
        return []


def try_the_windows(
    interface: Any, desktop: DesktopApp, services: StartupServices
) -> list[str]:
    """Each of the new interface's windows built and shown once (offscreen,
    for the install check), wired as `main` wires them: a caption window,
    the joined window, a transcript and the lookup card, on two made-up
    sources. Returns the windows built, in that order."""
    app = QApplication.instance()
    windows, transcripts = interface.windows, interface.transcripts
    services.wire_caption_windows(windows, desktop, lambda: None)
    services.wire_transcripts(transcripts, desktop)
    first, second = SourceId("check-1"), SourceId("check-2")
    built: list[str] = []
    windows.set_captioned([("check-1", first)])
    transcripts.follow()
    if windows.windows["check-1"].isVisible():
        built.append("caption_window")
    windows.set_captioned([("check-1", first), ("check-2", second)])
    windows.join()
    joined = windows.joined_window
    if joined is not None and joined.isVisible():
        built.append("joined_window")
    windows.separate()
    transcripts.follow()
    transcripts.show("check-1")
    shown = transcripts.shown.get("check-1")
    if shown is not None and shown.isVisible():
        built.append("transcript")
    card = windows.card
    if card is not None:
        area = Rect(0, 0, 1280, 720)
        word = WordAt(
            "你好",
            LookupContext("你好"),
            (0, 2),
            Rect(100, 600, 40, 24),
            Rect(80, 590, 600, 44),
            area,
            (0, 0, 0, 2),
        )
        card.pin(word)
        if card.isVisible():
            built.append("lookup_card")
        card.close_card()
    if app is not None:
        app.processEvents()
    return built


CHECKBOX_TICK_INSET_PX = 3
"""Pixels inset from a checkbox indicator's edges (past its 1 px border and
3 px border-radius) when checking for the rendered SVG tick (647)."""
CHECKBOX_TICK_MIN_CONTRAST = 3.0
"""Minimum WCAG contrast against ACCENT for a pixel inside a checked box's
indicator: a missing SVG plugin paints solid ACCENT at 1:1 contrast (647)."""


def check_checkbox_tick(services: StartupServices) -> bool:
    """Prove Qt's SVG imageformat plugin renders a checked QCheckBox's tick
    (polyglotic-hq 647; 644 bug 1). Without `libqsvg.so` / `qsvg.dll`, QSS
    `image: url("...svg")` fails silently and the indicator is a solid ACCENT
    square with 1:1 contrast."""
    from PySide6.QtWidgets import QCheckBox, QStyle, QStyleOptionButton, QVBoxLayout

    from polyglotic_desktop.ui_next.views.contrast import contrast

    app = QApplication.instance()
    t = services.window_theme()
    host = QWidget()
    try:
        host.setStyleSheet(style.stylesheet(t))
        layout = QVBoxLayout(host)
        box = QCheckBox("", host)
        box.setChecked(True)
        layout.addWidget(box)
        host.resize(160, 48)
        host.show()
        if app is not None:
            app.processEvents()
        option = QStyleOptionButton()
        box.initStyleOption(option)
        rect = box.style().subElementRect(
            QStyle.SubElement.SE_CheckBoxIndicator, option, box
        )
        rect.moveTopLeft(box.mapTo(host, rect.topLeft()))
        image = host.grab().toImage().copy(rect)
        inset = CHECKBOX_TICK_INSET_PX
        if image.isNull() or image.width() <= inset * 2 or image.height() <= inset * 2:
            return False
        accent = t["ACCENT"]
        return any(
            contrast(image.pixelColor(x, y).name(), accent)
            >= CHECKBOX_TICK_MIN_CONTRAST
            for y in range(inset, image.height() - inset)
            for x in range(inset, image.width() - inset)
        )
    finally:
        host.close()
        host.deleteLater()
        if app is not None:
            app.processEvents()


def check_lazy_exports(services: StartupServices) -> dict[str, str]:
    """Import each `_LAZY_EXPORTS` target through `main.__getattr__` and fetch
    its attribute (HQ 2964). Returns any export names that failed, with their
    errors; empty when every lazy export loads cleanly."""
    failed: dict[str, str] = {}
    for name in sorted(services.lazy_exports):
        try:
            services.load_lazy_export(name)
        except Exception as e:  # noqa: BLE001 - reported: every failing export listed
            failed[name] = f"{type(e).__name__}: {e}"
    return failed


def check_install(
    report: Path,
    dictionaries: Path,
    feed: str | None = None,
    learners: Path | None = None,
    tunables: Path | None = None,
    *,
    services: StartupServices,
) -> int:
    """Everything the app needs, built and tried once - Qt (offscreen, so no
    window appears), both dictionaries and the learner's data (in a
    temporary folder), the interface as `main` builds it (`new_interface`)
    and each of its windows (`try_the_windows`), the speech-detection model
    on a second of silence, the Opus encoder - with nothing shown,
    captured, sent or written outside that folder. Writes what it found to
    `report` as JSON; 0 if all of it worked. The release build runs it on
    the packed app to prove the bundle is whole, and to time a start:
    `window_seconds`, from the check's start (after Python's imports) to
    the main window's first paint, and `launch_seconds`, the same from the
    process's launch (the interpreter and the imports included); before
    the paint, one learner's dictionary and data, as a start opens (the
    English learner's are checked after it: polyglotic-hq 400) - the
    budget is `perf.budgets`' START_FROM_SOURCE from source and
    START_PACKED packed. A dictionary that's missing or can't be read is
    named in `dictionaries_out` with why, and fails the check - after
    everything else is built without it, as the app starts without it
    (polyglotic-hq 199). `learning_set_aside` names the learning data
    files set aside in the learner's data folder (`learners`, else the app's),
    each because it couldn't be read (polyglotic-hq 206) - only listed,
    never opened; the app starts with a new one, so the check passes.
    `learning_unreadable` gives, per learning store there, how many rows
    the start leaves out because they can't be read - counts only, read
    without writing (polyglotic-hq 207); the check passes, as the app
    starts without them, unless a store has too many and the app would
    refuse it (`learning_refused`, the store and its table).

    With `feed` (`--updates`), an installed copy also looks there for an
    update and downloads it - never applies it: CI installs a build on its
    runner and proves the updater reads a feed it packed."""
    started = time.perf_counter()
    found: dict[str, object] = {"frozen": services.installed()}
    try:
        release = services.this_copys_release()
        found.update(version=release.version, channel=release.channel)
        existing = QApplication.instance()
        app = (
            existing
            if isinstance(existing, QApplication)
            else QApplication(["polyglotic", "-platform", "offscreen"])
        )
        found["qt"] = qVersion()
        # a link's browser loads the system's libraries, not the app's (561)
        found["programs_library_path"] = services.programs_library_path()
        if sys.platform.startswith("linux"):  # and none of the loader's own (574)
            from polyglotic_desktop.platform.linux import system as linux

            found["programs_loader_variables"] = linux.loader_variables()
        # the learning stores and the settings are closed before the folder
        # is removed, even when a step fails (Windows can't delete an open
        # SQLite file);
        # anything still open is left to Windows' temporary-files clean-up
        # rather than failing the check
        with (
            tempfile.TemporaryDirectory(
                prefix="polyglotic-check-", ignore_cleanup_errors=True
            ) as folder,
            contextlib.ExitStack() as closing,
        ):
            data = Path(folder)
            # one learner before the window, as a start opens one (`main`:
            # another language learned opens after the first paint); the
            # English learner's dictionary is checked after the timing, not
            # in it - it was timed as part of a wait no one has (400)
            tools, chinese = services.learner_tools(
                dictionaries, False, data / "chinese"
            )
            closing.callback(chinese.close)
            # what's missing is named before the window, so a step that fails
            # without its dictionaries still says why (the English learner's
            # is added after the timing, below)
            found["dictionaries"] = [
                file.name for file in sorted(dictionaries.glob("*.sqlite"))
            ]
            out: dict[str, str] = {}
            if (problem := tools.dictionary_problem) is not None:
                out[f"{services.learner_dictionary(False)}.sqlite"] = problem.value
            found["dictionaries_out"] = out
            store = JsonSettingsStore(data / "settings.json")
            # closed last, as `main` closes it: a save still being written on
            # its thread made the folder again after its removal, and left
            # settings.json in it (polyglotic-hq 578)
            closing.callback(store.close)
            tunable_config.load(learners or data, tunables, store.load())
            desktop = DesktopApp(store, tools, NoApps())
            closing.callback(desktop.close)
            interface = services.new_interface(desktop, store, tools, per_app=True)
            closing.callback(interface.close)
            interface.hub.window.show()  # offscreen: a first paint, seen by no one
            app.processEvents()
            painted = time.perf_counter()
            found["window_seconds"] = round(painted - started, 3)
            english_tools, english = services.learner_tools(
                dictionaries, True, data / "english"
            )
            closing.callback(english.close)
            if (problem := english_tools.dictionary_problem) is not None:
                out[f"{services.learner_dictionary(True)}.sqlite"] = problem.value
            # from the launch to the paint: the clock read now, less the time
            # since the paint (the English learner's opening isn't in it)
            since_paint = time.perf_counter() - painted
            found["launch_seconds"] = round(
                services.os_adapters().seconds_since_launch() - since_paint, 3
            )
            # the Microsoft Store's package it runs from, if any (decision 0056)
            found["store_package"] = services.os_adapters().store_package()
            learner_data = learners or services.os_adapters().data_folder()
            found["learning_set_aside"] = set_aside_in(learner_data)
            unreadable = unreadable_in(learner_data)
            found["learning_unreadable"] = {
                name: rows for name, (rows, _) in unreadable.items()
            }
            refused = {name: table for name, (_, table) in unreadable.items() if table}
            found["learning_refused"] = refused
            # imported after the window, as main() has it
            import numpy as np

            from polyglotic_desktop.adapters.signed_feed import (
                FeedNotTrusted,
                public_keys,
                verify,
            )
            from polyglotic_desktop.platform.opus import encode_ogg_opus
            from polyglotic_desktop.platform.speech_detection import (
                SpeechDetector,
                load_model,
            )

            silence = np.zeros(16_000, dtype=np.float32)
            frames = SpeechDetector(load_model()).feed(0.0, silence)
            found["speech_frames"] = sum(frame.speech for frame in frames)
            found["opus_bytes"] = len(encode_ogg_opus(silence))
            found["ready_seconds"] = round(time.perf_counter() - started, 3)
            found["windows"] = try_the_windows(interface, desktop, services)
            found["checkbox_tick"] = check_checkbox_tick(services)
            key, signature = (
                services.rfc8032_test_1
            )  # the signed feed's check works here
            verify(b"", signature, public_keys([key]))
            try:
                verify(b"x", signature, public_keys([key]))
            except FeedNotTrusted:
                found["feed_signature_check"] = True
            found["dictionary_pack"] = try_a_pack(learner_data, services)
            found["installer_packs"] = try_the_installers_packs(
                services.installer_packs(dictionaries), services
            )
            lazy_failed = check_lazy_exports(services)
            found["lazy_exports"] = sorted(services.lazy_exports)
            found["lazy_exports_failed"] = lazy_failed
            installer = services.updater(feed or services.updates)
            found["installed"] = installer.installed()
            if feed is not None and found["installed"]:
                update = installer.find(None, False)
                found["update_found"] = update.version if update else None
                if update is not None:
                    installer.download(update)
                    found["update_downloaded"] = True
        pack = found.get("dictionary_pack", {})
        pack_ok = isinstance(pack, dict) and all(
            pack.get(k) == v for k, v in PACK_CHECKED.items()
        )
        tick_ok = found.get("checkbox_tick") is True
        found["ok"] = (
            not out and not refused and pack_ok and tick_ok and not lazy_failed
        )
        if lazy_failed:
            found["error"] = "lazy exports failed: " + ", ".join(sorted(lazy_failed))
        if not tick_ok:
            found["error"] = (
                "a checked check box didn't draw its tick (missing SVG plugin)"
            )
        if not pack_ok:
            found["error"] = "a dictionary pack can't be opened and looked up in"
        if out:
            found["error"] = "dictionaries out: " + ", ".join(sorted(out))
        elif refused:
            found["error"] = "learning data refused: " + ", ".join(sorted(refused))
    except Exception as e:  # noqa: BLE001 - reported: a windowless app has no console
        found.update(ok=False, error=f"{type(e).__name__}: {e}")
    report.write_text(json.dumps(found, indent=2), encoding="utf-8")
    return 0 if found["ok"] else 1


CHECK_CAPTURE_SEC = 5.0
"""How long `check_capture` listens to each source."""


class _Heard:
    """What a capture delivered to `check_capture`: counts and the loudest
    sample, never the audio (an `AudioCallback`)."""

    def __init__(self) -> None:
        self.pieces = 0
        self.samples = 0
        self.peak = 0.0

    def __call__(self, start: float, samples: bytes) -> None:
        import numpy as np  # as check_install has it: after the start's imports

        audio = np.frombuffer(samples, dtype="<f4")
        self.pieces += 1
        self.samples += len(audio)
        if len(audio):
            self.peak = max(self.peak, float(np.max(np.abs(audio))))


def check_capture(
    report: Path,
    os_name: str,
    sources: Mapping[str, Callable[[], AudioCapture]],
    seconds: float = CHECK_CAPTURE_SEC,
) -> int:
    """The packed app's capture, tried once on GitHub's Mac (polyglotic-hq
    412): each of `sources` (everything the Mac plays, the default mic)
    started for `seconds` while the job plays a FLEURS clip, so a run
    proves the capture's native libraries (catap's, PortAudio's) load
    inside the app bundle and hear sound. Writes, per source, how much
    audio came, its loudest sample, the capture's name and error - never
    the audio - to `report` as JSON; 0 if every source heard sound.
    Refused on Windows (`os_name` "windows-..."): there it would hear the
    PC it runs on, and the self-hosted runners are the user's own."""
    found: dict[str, object] = {"os": os_name, "seconds": seconds}
    heard_all = False
    if os_name.startswith("windows"):
        found["error"] = "refused on Windows: it would hear this PC"
    else:
        heard_all = True
        for name, make in sources.items():
            heard = _Heard()
            each: dict[str, object] = {}
            try:
                capture = make()
                capture.start(heard)
                time.sleep(seconds / 2)
                each["capturing"] = capture.capturing
                time.sleep(seconds / 2)
                each["error"] = capture.error
                capture.stop()
            except Exception as e:  # noqa: BLE001 - reported by type: it's the point
                each["error"] = type(e).__name__
            each.update(
                pieces=heard.pieces,
                seconds=round(heard.samples / VAD_SAMPLE_RATE, 2),
                peak=round(heard.peak, 4),
                heard=heard.peak > 0,
            )
            heard_all = heard_all and heard.peak > 0
            found[name] = each
    found["ok"] = heard_all
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(found, indent=2), encoding="utf-8")
    return 0 if heard_all else 1


def check_parity(report: Path, system: OsAdapters, os_name: str) -> int:
    """The Mac's hotkeys, voices and login item from inside the packed app,
    on GitHub's Mac (polyglotic-hq 428): Carbon, AVFoundation and
    ServiceManagement load in the bundle; ⌃⌘L, P and H are taken and given
    back; the voices are listed; and macOS takes the app as a login item
    and lets it go again - each state macOS gives as it goes. Writes what
    was found (never a word said) to `report` as JSON; 0 if nothing raised
    and the login item was added and taken off. Refused off a Mac: on
    Windows it would change the PC's own Run key and hotkeys."""
    found: dict[str, object] = {"os": os_name}
    ok = False
    if not os_name.startswith("macos"):
        found["error"] = "refused off a Mac: it would change this PC's sign-in"
    else:
        from polyglotic_desktop.platform.macos import startup, voices

        ok = True

        def hotkeys_taken() -> object:
            keys = system.hotkeys(
                {
                    str(key): lambda: None
                    for key in hotkey_keys({}, Platform.MAC).values()
                    if key
                }
            )
            taken = keys.start()
            keys.stop()
            return taken

        service = startup.MainAppService()
        steps: dict[str, Callable[[], object]] = {
            "hotkeys_taken": hotkeys_taken,
            "voices": lambda: len(voices.MacVoices().found()),
            "status_before": service.status,
            "register": service.register,
            "status_registered": service.status,
            "unregister": service.unregister,
            "status_after": service.status,
        }
        for name, step in steps.items():
            try:
                found[name] = step()
            except Exception as e:  # noqa: BLE001 - reported by type: it's the point
                found[name] = f"{type(e).__name__}: {e}"
                ok = False
        ok = (
            ok
            and found.get("register") == 0
            and found.get("unregister") == 0
            and found.get("status_after") == startup.NOT_REGISTERED
        )
    found["ok"] = ok
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(found, indent=2), encoding="utf-8")
    return 0 if ok else 1


NOT_ANYONES = "0000-0000-0000-0000"
"""An invite code of the right shape that is no one's: `--check-tls` signs
in with it to hear the server's own "that code isn't valid"."""


class _NoCredentials:
    """`--check-tls`'s credential store: nothing kept, nothing saved."""

    def load(self) -> None:
        return None

    def install_id(self) -> None:
        return None

    def save(self, credentials: object) -> None:
        pass

    def forget(self) -> None:
        pass


def check_tls(report: Path, server: str, app: AppInfo) -> int:
    """Secure connections from this copy to `server` (polyglotic-hq 512,
    run on GitHub's Mac): the roots this copy trusts (`tls.roots`), the
    server's `/health` over `tls.urlopen`, and sign-in's own path with a
    code that's no one's (`NOT_ANYONES`), expecting the server's answer
    that it isn't valid - not a network failure - and the session's own
    WebSocket opened over `wss://` (`session_reached`, polyglotic-hq 523:
    the path captions take, through asyncio's handshake, not urllib's).
    Nothing is saved; no token can come back. Writes what was found to
    `report` as JSON; 0 if all three reached the server."""
    found = tls_found(server, app)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(found, indent=2), encoding="utf-8")
    return 0 if found["ok"] else 1


def tls_found(server: str, app: AppInfo) -> dict[str, object]:
    """What `check_tls` finds, its "ok" with it."""
    import urllib.request

    from polyglotic_desktop.connection import sign_in, tls
    from polyglotic_desktop.core.shared.client import USER_AGENT

    found: dict[str, object] = {"server": server, "roots": tls.roots()}
    health = urllib.request.Request(
        f"{server}/health", headers={"User-Agent": USER_AGENT}
    )
    try:
        with tls.urlopen(health, sign_in.TIMEOUT_SEC) as response:
            found["health"] = response.status
    except Exception as e:  # noqa: BLE001 - reported by type: it's the point
        found["health"] = f"{type(e).__name__}: {e}"
    answer = sign_in.redeem(server, NOT_ANYONES, _NoCredentials(), app)
    found["sign_in"] = type(answer).__name__
    if isinstance(answer, sign_in.RedeemFailed):
        found["sign_in_failed"] = {
            "why": answer.why,
            "unreachable": str(answer.unreachable),
        }
    found["session"] = session_reached(server, sign_in.TIMEOUT_SEC)
    found["ok"] = (
        found["health"] == 200
        and isinstance(answer, sign_in.InviteNotValid)
        and found["session"] == "opened"
    )
    return found


NOT_ANYONES_TOKEN = "pgd_" + "0" * 43
"""A device token of the right shape that is no one's: `--check-release`
sends a report with it to hear the server's own "that token isn't valid"."""


def check_release(
    report: Path,
    server: str,
    updates: str,
    channel: str,
    app: AppInfo,
    *,
    services: StartupServices,
) -> int:
    """The built app's own requests through Cloudflare, before a release is
    published (polyglotic-hq 563; 2026-11-11: Cloudflare's edge refused
    Python's own user agent with a 403, and every installed copy failed to
    sign in): `check_tls`'s three on `server` - its health, sign-in's path,
    the session's WebSocket - then the update feed as this copy reads it
    from `updates` (`feed_read`), and a report sent as this copy sends one
    (`report_answered`). No account, no code and no token of anyone's:
    each is one that's no one's, and our server's own refusal of it is the
    answer wanted - not Cloudflare's, nor a network failure. Nothing is
    saved. Writes what was found to `report` as JSON; 0 if every part
    reached our servers."""
    found = tls_found(server, app)
    tls_ok = found.pop("ok")
    found.update(updates=updates, channel=channel)
    feed = feed_read(updates, channel, services.feed_keys)
    found["feed"] = feed
    found["report"] = report_answered(server, app, services)
    found["ok"] = (
        bool(tls_ok)
        and feed.get("signature") == "verified"
        and feed.get("package") in (200, 206)
        and found["report"] == "token_not_valid"
    )
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(found, indent=2), encoding="utf-8")
    return 0 if found["ok"] else 1


def feed_read(
    updates: str, channel: str, feed_keys: tuple[str, ...]
) -> dict[str, object]:
    """`channel`'s update feed from `updates` as this copy's updater reads
    it (`adapters.signed_feed`, the app's own name in each request): the
    feed and its signature, checked against the keys built in
    (`FEED_KEYS`), and the first byte of its newest full package - the one
    an update downloads. What each answered."""
    import urllib.request

    from polyglotic_desktop.adapters import signed_feed
    from polyglotic_desktop.core.shared.client import HEADERS

    base = updates if updates.endswith("/") else updates + "/"
    name = f"releases.{channel}.json"
    found: dict[str, object] = {}
    try:
        feed = signed_feed.fetch(base + name, _diagnostic_open_url)
        signature = signed_feed.fetch(base + name + ".sig", _diagnostic_open_url)
        signed_feed.verify(
            signed_feed.signed_message(channel, feed),
            signature,
            signed_feed.public_keys(feed_keys),
        )
        found["signature"] = "verified"
        newest = signed_feed.newest_full_package(feed)
        found["newest"] = newest["Version"]
        first_byte = urllib.request.Request(
            base + str(newest["FileName"]), headers={**HEADERS, "Range": "bytes=0-0"}
        )
        with _diagnostic_open_url(first_byte, signed_feed.TIMEOUT_SEC) as response:
            found["package"] = response.status
    except Exception as e:  # noqa: BLE001 - reported by type: it's the point
        found["error"] = f"{type(e).__name__}: {e}"
    return found


def report_answered(server: str, app: AppInfo, services: StartupServices) -> str:
    """A report sent to `server` as "Report a problem" sends one
    (`connection.feedback`: its address, its headers, a body the protocol
    accepts), with a token that's no one's (`NOT_ANYONES_TOKEN`): the error
    our server answered ("token_not_valid" is the one wanted), or what
    stopped it. Nothing is kept: the server refuses it before reading on."""
    import urllib.error
    import urllib.request

    from polyglotic_desktop.connection import tls
    from polyglotic_desktop.connection.feedback import report_request

    sent = services.new_report("problem", "release check", None, None, app, None)
    request = report_request(server, NOT_ANYONES_TOKEN, sent)
    try:
        with tls.urlopen(request, 30.0) as response:
            return f"accepted ({response.status}) with a token that is no one's"
    except urllib.error.HTTPError as error:
        try:
            said = json.loads(error.read(4096))
        except ValueError:
            said = None
        code = said.get("error") if isinstance(said, dict) else None
        return str(code) if code else f"HTTP {error.code}, not our server's answer"
    except Exception as e:  # noqa: BLE001 - reported by type: it's the point
        return f"{type(e).__name__}: {e}"


def session_reached(server: str, seconds: float) -> str:
    """The session's WebSocket (`session_url`) opened from this copy as a
    listening session opens it - connection.tls's context, websockets'
    handshake, the app's own name - and closed at once, before any `hello`
    (polyglotic-hq 523): "opened", or why not, by the error's type. Nothing
    is sent; the server sees a connection that ends unspoken."""
    import asyncio

    from websockets.asyncio.client import connect

    from polyglotic_desktop.connection import tls
    from polyglotic_desktop.connection.session import session_url
    from polyglotic_desktop.core.shared.client import USER_AGENT

    url = session_url(server)

    async def opened() -> str:
        secure = tls.context() if url.startswith("wss://") else None
        async with connect(
            url,
            open_timeout=seconds,
            ping_interval=None,
            compression=None,
            user_agent_header=USER_AGENT,
            ssl=secure,
        ):
            return "opened"

    try:
        return asyncio.run(opened())
    except Exception as e:  # noqa: BLE001 - reported by type: it's the point
        return f"{type(e).__name__}: {e}"


PACK_CHECKED = {
    "unpacked": True,
    "opened": True,
    "found": "рука",
    "vietnamese": ["Học sinh", "đi"],
}
"""What `try_a_pack` finds when a downloaded pack works in this build -
with or without simplemma (the installed app is without: decision 0123,
which the release build's own check holds it to) - and Vietnamese's own
split, plain Python, joining a line's syllables into its pack's words."""


def try_a_pack(folder: Path, services: StartupServices) -> dict[str, object]:
    """A dictionary pack as a download leaves it, tried in this build
    (decisions 0122, 0123): a small Russian pack written, gzipped, unpacked
    as a download is, opened, and an inflected word looked up through its
    own table; then a small Vietnamese pack's line split into its words -
    so a release can't leave out what packs need (298 found the word
    splits left out)."""
    from polyglotic_desktop.adapters.pack_downloads import _unpack
    from polyglotic_desktop.adapters.sqlite_dictionary import write_dictionary
    from polyglotic_desktop.ports.dictionary import EntryRecord

    found: dict[str, object] = {}
    folder.mkdir(parents=True, exist_ok=True)
    built = folder / "check-pack.sqlite"
    record = EntryRecord("wiktru:1", "рука", "", "рука́", ("hand",), 1, ())
    write_dictionary(
        built,
        {
            "dictionary": "wiktru",
            "language": "ru",
            "tier": "basic",
            "meanings_language": "en",
            "pack_version": "1",
        },
        [record],
        {"рука": ["wiktru:1"]},
        lemmas={"руку": "рука"},
    )
    packed = folder / "check-pack.sqlite.gz"
    packed.write_bytes(gzip.compress(built.read_bytes()))
    unpacked = folder / "check-pack-unpacked.sqlite"
    _unpack(packed, unpacked, built.stat().st_size, lambda _: None)
    found["unpacked"] = unpacked.read_bytes() == built.read_bytes()
    dictionary, file = services.open_pack(unpacked, "ru")
    try:
        found["opened"] = True
        entries = dictionary.lookup("Руку")
        found["found"] = entries[0].headword if entries else None
    finally:
        file.close()
    found["simplemma"] = importlib.util.find_spec("simplemma") is not None
    vietnamese = folder / "check-pack-vi.sqlite"
    write_dictionary(
        vietnamese,
        {"dictionary": "wiktvi", "language": "vi", "tier": "basic"},
        [
            EntryRecord("wiktvi:1", "học sinh", "", "", ("pupil",), 2, ()),
            EntryRecord("wiktvi:2", "đi", "", "", ("to go",), 1, ()),
        ],
        {"học sinh": ["wiktvi:1"], "đi": ["wiktvi:2"]},
    )
    dictionary, file = services.open_pack(vietnamese, "vi")
    try:  # its syllables joined into the pack's words (decision 0121)
        line = "Học sinh đi"
        found["vietnamese"] = [line[a:b] for a, b in dictionary.words(line)]
    finally:
        file.close()
    for path in (built, packed, unpacked, vietnamese):
        path.unlink(missing_ok=True)
    return found


INSTALLER_PACK_WORDS = {"ru": "руку", "es": "casas", "fr": "hommes", "ja": "食べ"}
"""A word each pack finds through its own table (an inflected form)."""


def try_the_installers_packs(folder: Path, services: StartupServices) -> dict[str, str]:
    """The packs a `--packs` build carries (decision 0124), each opened and
    a word of its language looked up: language/meanings -> its version and
    the entry found (`?` if none) - empty for a build without."""
    from polyglotic_desktop.adapters.pack_downloads import PackFolder

    found = {}
    for (language, meanings), (pack, path) in sorted(
        PackFolder(folder).installed().items()
    ):
        dictionary, file = services.open_pack(path, language)
        try:
            word = INSTALLER_PACK_WORDS.get(language, "")
            entries = dictionary.lookup(word) if word else []
            headword = entries[0].headword if entries else "?"
        finally:
            file.close()
        found[f"{language}/{meanings}"] = f"{pack.version}: {word} -> {headword}"
    return found
