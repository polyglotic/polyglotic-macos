"""Home's live sessions, source picker and sound commands."""

from __future__ import annotations

import contextlib
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from typing import Protocol

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.learning.vocabulary import Changed, Vocabulary
from polyglotic_desktop.core.listening.sources import (
    EVERYTHING_ELSE,
    MIC,
    WHOLE_SYSTEM,
    SourceId,
)
from polyglotic_desktop.core.releases.updates import UpdateNow
from polyglotic_desktop.main.hub_pickers import (
    DeviceLister,
    PerAppCapture,
    adding_app,
    capturing_apps,
    everything_else_change,
    hidden_line,
    picker_of,
    renaming,
    sample_language,
)
from polyglotic_desktop.main.settings_projection import captioned_apps, stop_captioning
from polyglotic_desktop.platform.sample import sample_file
from polyglotic_desktop.ports.capture import SoundDevices
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.apps_with_sound import AppsWithSound
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_MIC,
    SOURCE_KEY_SAMPLE,
    SOURCE_KEY_SYSTEM,
)
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.main_window import MainWindow as NextMainWindow
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.views.home import (
    HomeState,
    ListeningState,
    LiveSessionStats,
    LiveSessionTracker,
    Picker,
    PickerCommands,
    PickerView,
    every_window_paused,
    live_strip_state,
)
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadingsView,
    LanguagesView,
    LookView,
)
from polyglotic_desktop.ui_next.views.sound import Sound, SoundView


class _Panels(Protocol):
    look: LookView
    languages: LanguagesView
    japanese_readings: JapaneseReadingsView

    def change_bar_look(self, on: bool, readings: tuple[str, ...]) -> None: ...
    def follow_theme(self) -> None: ...
    def save_look(self) -> None: ...
    def in_use(self, leaving_out: str | None = None) -> list[str]: ...


class _Sources(Protocol):
    ids: dict[str, SourceId]
    sample_on: bool
    sample_kept: bool


def _tr_app(text: str) -> str:
    return QApplication.translate("DesktopApp", text)


class _LiveHost(PickerCommands, Protocol):
    desktop: DesktopApp
    windows: CaptionWindows
    apps: AppsWithSound
    panels: _Panels
    sources: _Sources | None
    sample: Callable[[bool], None] | None
    list_devices: Callable[[], SoundDevices]
    read_mic_peak: Callable[[], float | None]
    home: HomePage
    window: NextMainWindow
    picker: PickerView
    sound: SoundView
    update_found: UpdateNow | None
    _live_mono_clock: Callable[[], float]
    _live_wall_clock: Callable[[], datetime]
    _live_session_id_for: Callable[[str], str | None]

    def follow(self) -> None: ...


class LiveController:
    """Track live sessions and project the current sources and sound onto Home."""

    def __init__(self, hub: _LiveHost, capture: bool | PerAppCapture) -> None:
        self._hub = hub
        self._app_capture = capture
        self._samples: dict[str | None, bool] = {}
        """Whether there's a sample, by language learned (`_has_sample`)."""
        self._retry_at: float | None = None
        """When the session tries to reconnect next (`time.monotonic`)."""
        self._live_tracker = LiveSessionTracker()
        self._live_baselines: dict[str, frozenset[str]] = {}
        self._live_sources: dict[str, SourceId] = {}
        self._devices = DeviceLister(lambda: hub.list_devices())
        self.session_key: str | None = None
        self._follow_depth = 0
        self._follow_pending = False

    def start(self) -> None:
        hub = self._hub
        desktop, windows = hub.desktop, hub.windows
        desktop.connection_changed.connect(self.connection_changed)
        desktop.pause.toggled.connect(hub.follow)
        desktop.hide_windows.toggled.connect(hub.follow)
        desktop.settings.changed.connect(hub.follow)
        windows.languages_changed.connect(hub.follow)
        windows.mic_wanted.connect(hub.follow)
        windows.sight_changed.connect(hub.follow)
        hub.apps.found.connect(hub.follow)
        hub.follow()

    @property
    def per_app(self) -> bool:
        return capturing_apps(self._app_capture)

    def learning_changed(self, what: str) -> None:
        if not self._live_tracker.active_keys():
            return
        if what == Changed.SENTENCES.value or (
            what in (Changed.EXPOSURES.value, Changed.STATUSES.value)
            and self._hub.home.isVisible()
        ):
            self.refresh_live_context()

    def _live_vocabularies(self) -> tuple[Vocabulary, ...]:
        tools = self._hub.desktop.tools
        if tools is None:
            return ()
        return tuple(dict.fromkeys(each.vocabulary for each in tools.every))

    def _snapshot_live_baseline(self) -> frozenset[str]:
        return frozenset(
            sentence.id
            for vocabulary in self._live_vocabularies()
            for sentence in vocabulary.sentences
        )

    def _source_id_for(self, key: str) -> SourceId | None:
        window = self._hub.windows.windows.get(key)
        if window is not None:
            return window.source
        if key == SOURCE_KEY_SYSTEM:
            return WHOLE_SYSTEM
        if key == SOURCE_KEY_EVERYTHING_ELSE:
            return EVERYTHING_ELSE
        if self._hub.sources is not None:
            return self._hub.sources.ids.get(key)
        return None

    def _live_counts_for(self, key: str) -> tuple[int, int]:
        source = self._source_id_for(key)
        if source is not None:
            self._live_sources[key] = source
        new_words = (
            self._hub.desktop.feed.record.unfamiliar_word_count(source)
            if source is not None
            else 0
        )
        vocabularies = self._live_vocabularies()
        if not vocabularies:
            return (0, new_words)
        baseline_sentences = self._live_baselines.setdefault(
            key, self._snapshot_live_baseline()
        )
        session_id = self._hub._live_session_id_for(
            source if source is not None else key
        )
        saved = 0
        for vocabulary in vocabularies:
            for sentence in vocabulary.sentences:
                if sentence.id in baseline_sentences:
                    continue
                if session_id is None or sentence.session_id in (None, session_id):
                    saved += 1
        return saved, new_words

    def _live_stats(
        self, captioned_keys: Sequence[str], listening: bool
    ) -> dict[str, LiveSessionStats]:
        if self._hub.desktop.connection in (
            ConnectionState.NOT_CONNECTED,
            ConnectionState.STOPPED,
        ):
            self._live_tracker.reset()
            self._live_baselines.clear()
            self._live_sources.clear()
            return {}
        mono_now = self._hub._live_mono_clock()
        wall_now = self._hub._live_wall_clock()
        self._live_tracker.sync(
            captioned_keys,
            listening=listening,
            mono_now=mono_now,
            wall_now=wall_now,
        )
        active = set(self._live_tracker.active_keys())
        for stale in tuple(self._live_baselines):
            if stale not in active:
                self._live_baselines.pop(stale, None)
        for stale in tuple(self._live_sources):
            if stale not in active:
                dropped = self._live_sources.pop(stale)
                self._hub.desktop.feed.record.clear_source_words(dropped)
        stats: dict[str, LiveSessionStats] = {}
        for key in captioned_keys:
            if key not in active:
                continue
            saved, new_words = self._live_counts_for(key)
            item = self._live_tracker.stats_for(
                key, mono_now=mono_now, saved_count=saved, new_word_count=new_words
            )
            if item is not None:
                stats[key] = item
        return stats

    def reset_live_context(self) -> None:
        if (
            self._live_tracker.active_keys()
            or self._live_baselines
            or self._live_sources
        ):
            self._live_tracker.reset()
            self._live_baselines.clear()
            self._live_sources.clear()
            self._hub.follow()

    def refresh_live_context(self) -> None:
        if self._live_tracker.active_keys():
            self._hub.follow()

    def picker_state(
        self, sample_on: bool = False, sample_kept: bool = False
    ) -> Picker:
        hub = self._hub
        capture = self._app_capture
        listening = (
            hub.desktop.connection is ConnectionState.LISTENING
            and not hub.desktop.pause.isChecked()
            and not hub.desktop.captions_are_failing
        )
        captioned_keys = tuple(
            key
            for key, _ in captioned_apps(
                hub.desktop.settings.value, self.per_app, lambda name: SourceId(name)
            )
        )
        value = hub.desktop.settings.value
        home_page = getattr(hub, "home", None)
        had_session = (
            getattr(hub, "_captions", 0) > 0
            or (home_page is not None and home_page.has_recent_sessions)
            or value.kept_session_notice_shown
            or value.start_with_windows_asked
            or any(key != SOURCE_KEY_SAMPLE for key in hub.windows.stored.by_key)
        )
        return picker_of(
            value,
            hub.apps.playing_apps(),
            self.per_app,
            hub.windows,
            hub.desktop.hide_windows.isChecked(),
            (
                hub.sample is not None
                and self._has_sample(sample_language(value, hub.desktop.tools)),
                sample_on,
            ),
            sample_kept,
            # Offer a retry after falling back to system audio (decision 0076).
            not isinstance(capture, bool) and capture.fell_back,
            listening,
            live_stats=self._live_stats(captioned_keys, listening),
            had_session=had_session,
        )

    def _has_sample(self, learning: str | None) -> bool:
        """Check for a bundled sample once per learning language.
        The app ships with its samples, so a settings change can
        reuse the result."""
        found = self._samples.get(learning)
        if found is None:
            found = self._samples[learning] = sample_file(learning) is not None
        return found

    def connection_changed(self, _state: object, retry_in: float | None) -> None:
        """The session's state changed: Home's countdown runs to the next
        try from now, not from whenever Home is next drawn."""
        now = time.monotonic()
        self._retry_at = now + retry_in if retry_in is not None else None
        if self._hub.desktop.connection is ConnectionState.SIGN_IN_NEEDED:
            self._hub.home.state.set_plan(None)  # the plan was the account's
        self._hub.follow()

    # -- Sound commands -------------------------------------------------------------

    def sound_state(self) -> Sound:
        """Home's Sound as the settings and the windows are now - the
        devices and the level as last found."""
        value = self._hub.desktop.settings.value
        kept = getattr(self._hub, "sound", None)
        return Sound(
            kept.value.devices if kept is not None else SoundDevices(),
            value.speaker_device,
            value.mic_device,
            value.whole_system,
            self._hub.windows.show_mic_everywhere,
            kept.value.level if kept is not None else None,
            self._hub.windows.show_mic_anywhere,
        )

    def set_speaker_device(self, device: str | None) -> None:
        self._hub.desktop.settings.update(speaker_device=device)

    def set_mic_device(self, device: str | None) -> None:
        self._hub.desktop.settings.update(mic_device=device)

    def set_my_speech(self, on: bool) -> None:
        """In every window, as the tray's "Caption my own speech"."""
        if on:
            if not self._hub.windows.windows:
                self._hub.desktop.caption_mic.setChecked(True)
            else:
                self._hub.windows.set_show_mic_everywhere(True)
        else:
            self._hub.windows.set_show_mic_everywhere(False)
            self._hub.desktop.caption_mic.setChecked(False)

    def look_for_devices(self, found: Callable[[SoundDevices], None]) -> None:
        self._devices.look(found)

    def mic_peak(self) -> float | None:
        return self._hub.read_mic_peak()

    @contextlib.contextmanager
    def _batch_follow(self) -> Iterator[None]:
        """Coalesce synchronous signal cascades into one `follow()` pass."""
        self._follow_depth += 1
        try:
            yield
        finally:
            self._follow_depth -= 1
            if self._follow_depth == 0 and self._follow_pending:
                self._follow_pending = False
                self._hub.follow()

    def follow(self) -> None:
        if self._follow_depth > 0:
            self._follow_pending = True
            return
        hub = self._hub
        value = hub.desktop.settings.value
        state = hub.desktop.connection
        sources = hub.sources
        sample_on = sources is not None and sources.sample_on
        sample_kept = sources is not None and sources.sample_kept
        picker = self.picker_state(sample_on, sample_kept)
        hub.picker.follow(picker)
        if sys.platform == "darwin":
            facts = hub.desktop.caption_facts()
            reason = ""
            if any(
                source != MIC and activity.not_allowed
                for source, activity in facts.activity.items()
            ):
                reason = QApplication.translate(
                    "Help", "Polyglotic isn't allowed to hear what the Mac plays"
                )
            elif hub.apps.scan_failed and value.source_chosen:
                reason = _tr_app(
                    "The Mac couldn't list audio sources. Check Screen & System Audio Recording in System Settings."
                )
            hub.home.state.show_capture_problem(reason)
        hub.sound.follow(self.sound_state())
        hub.home.show_joined(
            hub.windows.joined_window is not None, len(hub.windows.windows)
        )
        # A finished sample kept for lookups counts as inactive.
        kept = SOURCE_KEY_SAMPLE if sample_kept and not sample_on else None
        home_state = HomeState(
            connection=ListeningState(state.value),
            retry_at=self._retry_at,
            paused=hub.desktop.pause.isChecked(),
            # the sample playing is captioning: Home follows its session
            chosen=value.source_chosen or sample_on,
            languages=tuple(hub.panels.in_use(leaving_out=kept)),
            windows=sum(key != kept for key in hub.windows.windows),
            speech_shown=hub.windows.show_mic_anywhere,
            update_found=hub.update_found,
            unreachable=hub.desktop.unreachable,
            windows_paused_after=every_window_paused(picker.captioned),
        )
        hub.home.show_state(home_state)
        strip = live_strip_state(
            home_state,
            picker.captioned,
            joined=hub.windows.joined_window is not None,
        )
        self.session_key = strip.key
        hub.window.set_live_sessions(strip.sources, joined=strip.joined)
        hub.desktop.show_state_title(hub.home.state.title_label.text(), sample_on)
        hub.desktop.show_hidden(*hidden_line(picker.captioned))

    # -- the picker's commands ----------------------------------------------------------

    def start_captioning(self, app: str | None) -> None:
        """An explicit start also resumes a session the learner had paused."""
        if app is None:
            self._hub.set_whole_system(True)
        else:
            self._hub.add(app)
        if self._hub.desktop.settings.value.source_chosen:
            self._hub.desktop.pause.setChecked(False)

    def add(self, name: str) -> None:
        value = self._hub.desktop.settings.value
        changes = adding_app(value, name)
        if changes is not None:
            with self._batch_follow():
                if value.whole_system:
                    # Keep the system window's placement and language settings.
                    self._hub.windows.carry(SOURCE_KEY_SYSTEM, name)
                self._hub.desktop.settings.update(**changes)

    def remove(self, key: str) -> None:
        value = self._hub.desktop.settings.value
        with self._batch_follow():
            self._hub.desktop.settings.update(**stop_captioning(value, key))

    def stop_live_session(self, key: str) -> None:
        if key == SOURCE_KEY_SAMPLE:
            self._hub.try_sample(False)
        elif key:
            self._hub.remove(key)
        elif self._hub.desktop.settings.value.source_chosen:
            self._hub.remove(SOURCE_KEY_SYSTEM)
        else:
            self._hub.try_sample(False)

    def rename(self, key: str, text: str) -> None:
        own = next(
            (a.title for a in self._hub.apps.playing_apps() if a.name == key),
            {
                SOURCE_KEY_SYSTEM: pc_or_mac(
                    _tr_app("Everything the PC plays"),
                    _tr_app("Everything the Mac plays"),
                ),
                SOURCE_KEY_EVERYTHING_ELSE: _tr_app("Everything else"),
                SOURCE_KEY_MIC: _tr_app("You"),
            }.get(key, key),
        )
        value = self._hub.desktop.settings.value
        with self._batch_follow():
            self._hub.desktop.settings.update(**renaming(value, key, text, own))

    def recolour(self, key: str, colour: str) -> None:
        colours = dict(self._hub.desktop.settings.value.source_colors)
        colours[key] = colour
        with self._batch_follow():
            self._hub.desktop.settings.update(source_colors=colours)

    def show_window(self, key: str) -> None:
        """Show the requested caption window. If all are hidden, reveal
        them together as Ctrl+Alt+H would."""
        if self._hub.desktop.hide_windows.isChecked():
            self._hub.desktop.hide_windows.setChecked(False)
        else:
            self._hub.windows.show_window(key)

    def set_whole_system(self, on: bool) -> None:
        with self._batch_follow():
            self._hub.desktop.settings.update(whole_system=on)

    def set_everything_else(self, on: bool) -> None:
        changes = everything_else_change(self._hub.desktop.settings.value, on)
        if changes is not None:
            with self._batch_follow():
                self._hub.desktop.settings.update(**changes)

    def set_show_mic(self, key: str, on: bool) -> None:
        with self._batch_follow():
            self._hub.windows.set_show_mic(key, on)
            self._hub.follow()

    def set_translate_into(self, key: str, code: str) -> None:
        with self._batch_follow():
            self._hub.windows.set_language(key, code)
            self._hub.follow()

    def refresh(self) -> None:
        self._hub.apps.look()

    def try_sample(self, on: bool) -> None:
        if self._hub.sample is not None:
            self._hub.sample(on)

    def try_apps_again(self) -> None:
        """Try one-by-one app capture again once the runtime is wired."""
        if self._hub.sources is not None and not isinstance(self._app_capture, bool):
            self._app_capture.try_again()
