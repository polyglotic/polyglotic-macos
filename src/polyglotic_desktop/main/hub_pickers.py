"""Home's source picker, settings changes and sound device listing."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Protocol

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.hidden import Sight
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.main.settings_projection import captioned_apps
from polyglotic_desktop.ports.capture import PlayingApp, SoundDevices
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import (
    MAX_SOURCE_NAME,
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SYSTEM,
    AppSettings,
)
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.views.caption_window import LIMIT, WindowChoices
from polyglotic_desktop.ui_next.views.home import (
    AppRow,
    AppStatus,
    LiveSessionStats,
    Picker,
    addable,
    sample_state,
)


class PerAppCapture(Protocol):
    """The picker follows the current capture mode and can retry a failed trial."""

    on: bool

    @property
    def fell_back(self) -> bool: ...

    def try_again(self) -> None: ...


def capturing_apps(capture: bool | PerAppCapture) -> bool:
    return capture if isinstance(capture, bool) else capture.on


def sample_language(value: AppSettings, tools: LearningTools | None) -> str | None:
    """The language Home's sample is in: the one being learned - or, until
    one is chosen (the first run asks none: polyglotic-hq 293), the one
    whose dictionary runs."""
    if value.learning is not None or tools is None:
        return value.learning
    return tools.language


def _tr_app(text: str) -> str:
    """A source's own name, as today's interface translates it."""
    return QApplication.translate("DesktopApp", text)


def picker_of(
    value: AppSettings,
    found: Sequence[PlayingApp],
    per_app: bool,
    windows: CaptionWindows,
    hidden: bool,
    sample: tuple[bool, bool] = (False, False),
    sample_ended: bool = False,
    fell_back: bool = False,
    listening: bool = True,
    live_stats: Mapping[str, LiveSessionStats] | None = None,
    had_session: bool = False,
) -> Picker:
    """Home's app picker: a row per captioned app - the first LIMIT picked,
    and everything else beside one, or everything the PC plays - with its
    label, its colour, whether it's playing, and its window's language and
    my-speech mark; the apps with sound that could be added; and the
    sample (`sample`: whether there's one in the language learned, and
    whether it's on - polyglotic-hq 176; `sample_ended`: it played to its
    end, its window kept - 208). `fell_back`: capturing apps one by one
    was tried here and failed (decision 0076)."""
    colours = value.source_colors_for()
    rows = []
    for key, _ in captioned_apps(value, per_app, lambda name: SourceId(name)):
        if key == SOURCE_KEY_SYSTEM:
            status, own = (
                AppStatus.EVERYTHING,
                pc_or_mac(
                    _tr_app("Everything the PC plays"),
                    _tr_app("Everything the Mac plays"),
                ),
            )
        elif key == SOURCE_KEY_EVERYTHING_ELSE:
            status, own = AppStatus.EVERYTHING_ELSE, _tr_app("Everything else")
        else:
            same = [a for a in found if a.name == key]
            own = same[0].title if same else key
            status = (
                AppStatus.PLAYING
                if any(a.playing for a in same)
                else AppStatus.QUIET
                if same
                else AppStatus.NOT_OPEN
            )
        window = windows.windows.get(key)
        choices = (
            window.choices
            if window is not None
            else windows.stored.by_key.get(key, WindowChoices())
        )
        sight, paused_after = windows.sight(key)
        rows.append(
            AppRow(
                key,
                value.source_names.get(key) or own,
                colours.get(key) or value.source_colors_for([key])[key],
                status,
                choices.translate_into,
                choices.show_mic,
                sight,
                paused_after,
                live=(live_stats or {}).get(key),
            )
        )
    you = AppRow(
        SOURCE_KEY_MIC,
        value.source_names.get(SOURCE_KEY_MIC) or _tr_app("You"),
        colours[SOURCE_KEY_MIC],
        AppStatus.QUIET,
    )
    # with everything the PC plays, any app can be captioned instead - the
    # apps picked before it was chosen too (`adding_app`, 484)
    available = addable(
        [(a.name, a.title, a.playing) for a in found],
        () if value.whole_system else tuple(value.apps),
    )
    return Picker(
        you=you,
        captioned=tuple(rows),
        available=available,
        whole_system=value.whole_system,
        per_app=per_app,
        fell_back=fell_back and not per_app,
        hidden=hidden,
        everything_else=per_app and value.captions_everything_else,
        sample=sample_state(*sample, value.source_chosen, available, sample_ended),
        listening=listening,
        had_session=had_session,
    )


def hidden_line(rows: Sequence[AppRow]) -> tuple[list[str], int | None]:
    """What the tray says of hidden caption windows (polyglotic-hq 335):
    the apps they caption still, unseen, and - any paused - the longest
    time one was hidden before its listening paused (minutes)."""
    captioning = [row.label for row in rows if row.sight is Sight.CAPTIONING]
    paused = [
        row.paused_after
        for row in rows
        if row.sight is Sight.PAUSED and row.paused_after is not None
    ]
    return captioning, max(paused) if paused else None


def adding_app(value: AppSettings, name: str) -> dict[str, object] | None:
    """The settings change Home's + asks for: `name` captioned, with its
    colour fixed now (unticking another later won't change it) - or None
    at the limit (DECISIONS.md #53: 3 apps), or while everything else is
    captioned beside one app (it can be beside one only, #59). While
    everything the PC plays is captioned, `name` alone instead - one click
    from Home (polyglotic-hq 484): the apps picked before it was chosen
    aren't shown, so they don't come back with it."""
    if value.whole_system:
        value = replace(value, apps=())
    if name in value.apps or len(value.apps) >= LIMIT or value.captions_everything_else:
        return None
    colours = dict(value.source_colors)
    colours.setdefault(name, value.source_colors_for([name])[name])
    changes: dict[str, object] = {
        "apps": (*value.apps, name),
        "whole_system": False,
        "source_colors": colours,
    }
    if value.everything_else:  # kept while it didn't apply: not with this app
        changes["everything_else"] = False
    return changes


def everything_else_change(value: AppSettings, on: bool) -> dict[str, object] | None:
    """The settings change Home's "Also caption everything else" asks for:
    on with one app picked only (None otherwise), with its colour fixed now,
    as an app's is when it's added; or off."""
    if not on:
        return {"everything_else": False}
    if value.whole_system or len(value.apps) != 1:
        return None
    key = SOURCE_KEY_EVERYTHING_ELSE
    colours = dict(value.source_colors)
    on_now = replace(value, everything_else=True)
    colours.setdefault(key, on_now.source_colors_for()[key])
    return {"everything_else": True, "source_colors": colours}


def renaming(value: AppSettings, key: str, text: str, own: str) -> dict[str, object]:
    """The learner's name for a source; empty, or its own: none."""
    names = dict(value.source_names)
    name = text.strip()[:MAX_SOURCE_NAME]
    if name and name != own:
        names[key] = name
    else:
        names.pop(key, None)
    return {"source_names": names}


class DeviceLister(QObject):
    """The OS's speakers and mics, listed on a thread of their own
    (polyglotic-hq 563): a Mac's Core Audio took 1.9 s to list them, and
    the interface froze while Settings' Speakers list opened (523's sweep).
    A list made within `WAIT_MS` is handed over at once, as before (Windows
    lists them in 4-10 ms: measured 2026-11-16); a slower one when it's
    made, on the interface thread. One listing at a time: asked again
    meanwhile, each asker gets that one's."""

    WAIT_MS = 30
    """How long a look waits for the list, under a slot's 50 ms."""

    _listed = Signal(object)  # a SoundDevices, from the listing's thread

    def __init__(self, listing: Callable[[], SoundDevices]) -> None:
        super().__init__()
        self._listing = listing
        self._waiting: list[Callable[[SoundDevices], None]] = []
        self._listed.connect(self._hand_over)

    def look(self, found: Callable[[SoundDevices], None]) -> None:
        self._waiting.append(found)
        if len(self._waiting) > 1:
            return  # the listing running now hands it over
        made: list[SoundDevices] = []
        late = threading.Event()
        lock = threading.Lock()

        def run() -> None:
            try:
                devices = self._listing()
            except OSError:  # the OS's adapters say nothing instead
                devices = SoundDevices()
            with lock:
                made.append(devices)
            if late.is_set():
                with contextlib.suppress(RuntimeError):  # the app has closed
                    self._listed.emit(devices)

        thread = threading.Thread(target=run, name="sound devices", daemon=True)
        thread.start()
        thread.join(self.WAIT_MS / 1000)
        with lock:
            if not made:
                late.set()  # handed over by the thread, when it's done
                return
        self._hand_over(made[0])

    def _hand_over(self, devices: SoundDevices) -> None:
        waiting, self._waiting = self._waiting, []
        for found in waiting:
            found(devices)
