"""Dictation's retired choices: Australian
spelling, a forced dictation language, spelling hints and translated typing
freeze at their defaults. A learner's file keeps every one of them on disk,
unchanged; the app no longer reads them.

Dictation is driven from the held key through `ui.dictation.Dictating`'s
real path to the text typed, with the mic, the session and the typing sink
standing in at the OS edge. What goes to the server is read from `main`'s
`listening_settings` through `connection.listening.settings`, the message
the session sends. Made-up words only: nothing from a real call."""

import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tools.settings_corpus.reopen import (
    LAST_RELEASE_REF,
    ReleaseSourceUnavailable,
    release_import_path,
    verify_round_trip_batch,
)

from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
from polyglotic_desktop.connection import listening
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import DICTATION, MIC
from polyglotic_desktop.core.listening.timing import TranscriptionRequest
from polyglotic_desktop.main import (
    Hub,
    Panels,
    languages_settings,
    session_languages,
    wire_caption_windows,
)
from polyglotic_desktop.main.settings_projection import listening_settings
from polyglotic_desktop.ports.capture import MicPiece
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.dictation import Dictating
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.views.placement import Rect

WINDOW = 0x100
LIMIT = 4
"""The session's target languages the server takes, for the message."""


@pytest.fixture(scope="module")
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    yield app


@pytest.fixture(autouse=True)
def close_the_tests_windows(qapp: QApplication) -> Iterator[None]:
    """Each test's top-level windows (the tray's menus, Settings) closed and
    deleted after it, as `tests/ui`'s own fixture does there."""
    before = {id(widget) for widget in qapp.topLevelWidgets()}
    yield
    for widget in qapp.topLevelWidgets():
        if shiboken6.isValid(widget) and id(widget) not in before:
            widget.close()
            widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


class StandInMic:
    """The mic at the OS edge: hands on the hold's one piece when asked."""

    def __init__(self) -> None:
        self.on_piece: Callable[[MicPiece], None] | None = None
        self.hold = 0

    def open(self, hold: int, on_piece: Callable[[MicPiece], None]) -> None:
        self.hold, self.on_piece = hold, on_piece

    def close(self, tail: float) -> None:
        pass

    def drop(self) -> None:
        pass

    def level(self) -> float:
        return 0.4


class Learner:
    """A learner's settings file, and dictation as the app runs it."""

    def __init__(self, folder: Path, stored: dict[str, object]) -> None:
        self.path = folder / "settings.json"
        self.path.write_text(json.dumps({"dictation": True, **stored}), "utf-8")
        self.written = self.path.read_bytes()
        self.store = JsonSettingsStore(self.path)
        self.settings = Settings(self.store)
        self.mic = StandInMic()
        self.sent: list[tuple[TranscriptionRequest, bytes]] = []
        self.typed: list[str] = []
        self.now = 100.0
        self.dictating = Dictating(
            self.settings,
            self.mic,
            lambda request, speech: self.sent.append((request, speech)),
            self._type,  # the typing sink, at the OS edge
            lambda: WINDOW,
            lambda _key: False,
            lambda _wanted: True,
            clock=lambda: self.now,
        )
        self.dictating.connection_changed(ConnectionState.LISTENING)

    def _type(self, text: str) -> bool:
        self.typed.append(text)
        return True

    def dictate(self, heard: str, label: str, qapp: QApplication) -> None:
        """Hold the key, speak, let go: the server hears `heard` and labels
        it `label`."""
        self.dictating.key_down()
        qapp.processEvents()
        self.now += 1.0
        self.dictating.key_up()
        qapp.processEvents()
        assert self.mic.on_piece is not None
        self.mic.on_piece(
            MicPiece(self.mic.hold, self.now - 1.0, self.now, b"ogg", True)
        )
        qapp.processEvents()
        request, _speech = self.sent[-1]
        self.dictating.answered(
            CaptionUpdate(
                request.caption_id,
                DICTATION,
                CaptionKind.FINISHED,
                (Clause(heard),),
                language=Language(label),
            )
        )
        qapp.processEvents()

    def on_disk(self) -> dict[str, object]:
        """The file as written: the store, closed, writes what it holds
        now and every save after at once."""
        self.store.close()
        stored = json.loads(self.path.read_text("utf-8"))
        assert isinstance(stored, dict)
        return stored

    def close(self) -> None:
        self.dictating.stop()
        shiboken6.delete(self.dictating)
        shiboken6.delete(self.settings)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    return tmp_path


def test_australian_in_the_file_types_what_was_heard(
    qapp: QApplication, folder: Path
) -> None:
    learner = Learner(folder, {"dictation_australian": True})
    try:
        learner.dictate("My favorite color.", "en", qapp)
        assert learner.typed == ["My favorite color. "]  # "color" stays "color"
        assert learner.on_disk()["dictation_australian"] is True
    finally:
        learner.close()


def test_dictation_language_in_the_file_is_detect(
    qapp: QApplication, folder: Path
) -> None:
    learner = Learner(folder, {"dictation_language": "en"})
    try:
        # The server hears it as Mandarin: Detect follows the label, so
        # English's filler rule doesn't apply - English set would take it out.
        learner.dictate("Um, my favorite color.", "zh", qapp)
        assert learner.typed == ["Um, my favorite color. "]
        chosen = listening_settings(learner.settings.value)
        assert chosen.spoken_language_of(DICTATION) is None  # heard as detected
        assert learner.on_disk()["dictation_language"] == "en"
    finally:
        learner.close()


def test_spelling_hints_in_the_file_stay_off_the_wire_but_the_field_stays(
    qapp: QApplication, folder: Path
) -> None:
    hints = ["Zorblat", "Quenvi"]  # made-up names
    learner = Learner(folder, {"spelling_hints": hints})
    try:
        sent = listening.settings(listening_settings(learner.settings.value), LIMIT)
        assert sent.spelling_hints == ()
        assert "spelling_hints" in sent.model_dump()  # the field stays
        # a change in the Languages panel saves the file: the hints stay
        value = learner.settings.value
        panel = session_languages(value, ("en",))
        assert not hasattr(panel, "spelling_hints")  # the row was removed
        learner.settings.update(
            **{**languages_settings(value, panel), "mandarin_script": "traditional"}
        )
        assert learner.on_disk()["mandarin_script"] == "traditional"
        assert learner.on_disk()["spelling_hints"] == hints
    finally:
        learner.close()


class Startup:
    """`StartWithWindows` in memory, at the OS edge."""

    def __init__(self, on: bool) -> None:
        self.on = on
        self.asked: list[bool] = []

    def enabled(self) -> bool:
        return self.on

    def set_enabled(self, on: bool) -> None:
        self.asked.append(on)
        self.on = on


def test_tray_offers_start_at_sign_in_and_no_show_delay(qapp: QApplication) -> None:
    store = MemorySettingsStore({"apps": ["Web Browser"], "show_delay": True})
    desktop = DesktopApp(store, None, FakeAppList())
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    wire_caption_windows(windows, desktop, lambda: None)
    assert desktop.apps is not None
    hub = Hub(desktop, windows, Panels(desktop.settings, windows), desktop.apps, True)
    try:
        menu = desktop.tray_menu
        named = {a.objectName(): a for a in menu.actions()}
        assert "captions.delay" not in named  # Show delay: gone from the tray
        item = named["app.start_at_sign_in"]
        assert not item.isVisible()  # the OS can't start this copy: not offered
        startup = Startup(on=True)
        hub.use_startup(startup)
        assert item.isVisible() and item.isCheckable() and item.isChecked()
        item.trigger()  # the learner unticks it in the tray
        assert startup.asked == [False] and not item.isChecked()
        assert not hub.settings.start_at_sign_in.switch.isChecked()  # Settings too
        hub.settings.start_at_sign_in.switch.click()  # and Settings' switch
        assert startup.asked == [False, True] and item.isChecked()
        assert store.values["show_delay"] is True  # kept in the file, unread
    finally:
        hub.close()
        windows.close()
        desktop.close()


CORPUS = Path(__file__).resolve().parents[1] / "tools" / "settings_corpus" / "files"
DORMANT: dict[str, object] = {
    "legacy_respeaking": True,
    "last_respeak_key": "f9",
    "dictation_language": "yue",
    "dictation_australian": True,
    "type_what": "translation",
    "spelling_hints": ["Zorblat"],
    "show_delay": True,
}
"""Every retired dictation choice, at a valid value that isn't its default."""
MIGRATED = ("max_wait_for_text",)
"""What this build already moves on in a 0.1.4 file before this unit: an
untouched 3 s wait for text follows today's default, so it isn't this unit's
value to keep."""


def test_old_file_with_every_dictation_key_loads_and_keeps_them(
    qapp: QApplication, folder: Path
) -> None:
    old = json.loads((CORPUS / "03_v0_1_4_dictation_lab.json").read_text("utf-8"))
    learner = Learner(folder, {**old, **DORMANT})
    before = json.loads(learner.written)
    try:
        learner.settings.update(dictation=True)  # off in this file: turned on
        learner.dictate("Hello there.", "en", qapp)
        assert learner.typed == ["Hello there. "]
        learner.settings.update(interface_text_size="larger")
        after = learner.on_disk()
        assert after["interface_text_size"] == "larger"
        changed = {
            key: (value, after.get(key))
            for key, value in before.items()
            if key not in ("dictation", "interface_text_size")  # the two changed
            and key not in MIGRATED
            and json.dumps(after.get(key), sort_keys=True)
            != json.dumps(value, sort_keys=True)
        }
        assert changed == {}
    finally:
        learner.close()


@pytest.fixture(scope="module")
def last_release_src(release_source_root: Path) -> Path:
    # Dictation only uses a locally available writer, without provisioning.
    try:
        return release_import_path(
            LAST_RELEASE_REF, release_source_root / LAST_RELEASE_REF, provision=False
        )
    except ReleaseSourceUnavailable as exc:
        if os.environ.get("GITHUB_REPOSITORY", "").endswith("/polyglotic-desktop"):
            pytest.fail(str(exc))
        pytest.skip(str(exc))


def test_this_builds_dictation_keys_reopen_in_the_last_release(
    qapp: QApplication, folder: Path, last_release_src: Path
) -> None:
    learner = Learner(folder, dict(DORMANT))
    try:
        learner.settings.update(interface_text_size="larger")  # this build writes
        written = learner.on_disk()
    finally:
        learner.close()
    failures = verify_round_trip_batch(
        last_release_src, [("1871 dictation keys", written)], folder / "reopen"
    )
    assert failures == []
