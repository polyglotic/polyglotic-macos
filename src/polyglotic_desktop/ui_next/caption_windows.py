"""Coordinate caption windows and their shared lookup card.

Each source keeps its choices by key across joins and splits. `main` uses
the windows' language and microphone choices to configure capture and
translation. Music players start on Detect because forcing a spoken
language can turn music into spurious words.

Keep captions above always-on-top games without activating the windows.
A blocking dialog must stay reachable even on desktops that cannot lower
a window, so temporarily hide the overlays. Only the learner's Hide starts
the timers that can pause listening.

Never log caption text.
"""

from __future__ import annotations

import html
import logging
import time
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid

from polyglotic_desktop.app.settings import SettingsSection
from polyglotic_desktop.core.listening.hidden import HiddenWindows
from polyglotic_desktop.core.listening.settling import SETTLE_AFTER_SEC
from polyglotic_desktop.ui_next.caption_windows_parts.hints import (
    ON_TOP_EVERY_SEC as _ON_TOP_EVERY_SEC,
)
from polyglotic_desktop.ui_next.caption_windows_parts.hints import CaptionHints
from polyglotic_desktop.ui_next.caption_windows_parts.layout import (
    ACCENT,
    CaptionLayout,
)
from polyglotic_desktop.ui_next.caption_windows_parts.state import CaptionState
from polyglotic_desktop.ui_next.kit.above_all import work_areas
from polyglotic_desktop.ui_next.kit.languages import taken_off, target_languages
from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys, SavedOccurrences
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.views.app_choices import AppChoice
from polyglotic_desktop.ui_next.views.caption_window import (
    NOTICE_SEC,
    STORED_KEY,
    CaptionLook,
    LineChoices,
    Notice,
)
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.migration import stored_windows
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.respeaking import MIC_LEVEL_MS
from polyglotic_desktop.ui_next.views.sentences import SentenceVocabulary

if TYPE_CHECKING:
    from PySide6.QtCore import QPoint

    from polyglotic_desktop.core.collections import CollectionStore
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.core.lexicon.entries import DictionaryEntry
    from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
    from polyglotic_desktop.core.listening.hidden import Sight
    from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
    from polyglotic_desktop.core.shared.open_beta import UsageMeter
    from polyglotic_desktop.ports.capture import CaptureIssue
    from polyglotic_desktop.ports.history import LineRef, SessionLine
    from polyglotic_desktop.ports.settings import SettingsStore
    from polyglotic_desktop.ports.system import KeyState, OnTop
    from polyglotic_desktop.ports.word_breaks import WordBreaks
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.kit.pointer_watch import PointerWatch
    from polyglotic_desktop.ui_next.session_review import SessionReview
    from polyglotic_desktop.ui_next.views.word_actions import WordActions

__all__ = [
    "ACCENT",
    "DIALOG_CHECK_MS",
    "HIDDEN_TICK_MS",
    "ON_TOP_EVERY_SEC",
    "SAVE_AFTER_MS",
    "CaptionWindows",
]

ON_TOP_EVERY_SEC = _ON_TOP_EVERY_SEC
SAVE_AFTER_MS = 400
HIDDEN_TICK_MS = 1000
DIALOG_CHECK_MS = 250


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindows", text)


log = logging.getLogger(__name__)


class CaptionWindows(QObject):
    record_wanted = Signal(object, bool)
    window_closed = Signal(object)
    clip_failed = Signal(str)
    history_saved = Signal(str)
    history_write_failed = Signal()
    history_discard_failed = Signal()
    look_changed = Signal()
    labels_changed = Signal()
    languages_changed = Signal()
    mic_wanted = Signal(bool)
    lock_wanted = Signal()
    unlock_wanted = Signal()
    unlock_told = Signal()
    hide_wanted = Signal()
    stop_wanted = Signal(str)
    report_wanted = Signal()
    transcript_wanted = Signal(str, object)
    transcript_toggle_wanted = Signal(str)
    transcript_line_wanted = Signal(str, object)
    edit_line_wanted = Signal(str, object)
    all_settings_wanted = Signal()
    saved_sentences_wanted = Signal()
    saved_sentence_wanted = Signal(str, str)
    panel_wanted = Signal(str)
    opacity_wanted = Signal(float)
    on_top_wanted = Signal(bool)
    links_wanted = Signal(bool, tuple)
    lyrics_wanted = Signal(bool)
    app_wanted = Signal(str, str)
    second_language_wanted = Signal(str, str)
    joined_changed = Signal(bool)
    front_changed = Signal()
    paused_changed = Signal()
    sight_changed = Signal()
    show_wanted = Signal()
    set_up_done = Signal()
    long_lines_wanted = Signal(str)
    upgrade_wanted = Signal()
    translations_wanted = Signal()

    def __init__(
        self,
        store: SettingsStore | None,
        mic: SourceId | None = None,
        areas: Callable[[], list[Rect]] = work_areas,
        parent: QObject | None = None,
        keys: KeyState | None = None,
        learner: Learner | None = None,
        on_top: OnTop | None = None,
        offer_set_up: bool = False,
        watch_pointer: bool = False,
    ) -> None:
        super().__init__(parent)
        self.offer_set_up = offer_set_up
        self.recording_available = False
        self.timestamp_mode = "local"
        self.keys = keys
        self.on_top = on_top
        self.front_changed.connect(self.keep_on_top, Qt.ConnectionType.QueuedConnection)
        self.learner = learner
        self.line_speaker: LineSpeaker | None = None
        self.saved_occurrences = SavedOccurrences()
        self.local_keys = LocalKeys()
        self.session_review: SessionReview | None = None
        self.on_closed_session_end: Callable[[str, int, int], None] | None = None
        self.line_for: Callable[[object], LineRef | None] = lambda _: None
        self.archive_row_for: Callable[[LineRef], SessionLine | None] = lambda _: None
        self.sentence_vocabulary: SentenceVocabulary = self._current_sentence_vocabulary
        refresh_cursor = getattr(on_top, "refresh_panel_cursor", None)
        panel_cursor = refresh_cursor if watch_pointer else None
        # Preserve QTimer child creation order (going, dialog_open, mic_levels, hidden_tick, save).
        going = QTimer(self, singleShot=True, interval=round(NOTICE_SEC * 1000))
        dialog_open = QTimer(self, interval=DIALOG_CHECK_MS)
        mic_levels = QTimer(self, interval=MIC_LEVEL_MS.value)
        hidden_tick = QTimer(self, interval=HIDDEN_TICK_MS)
        self._save = QTimer(self, singleShot=True, interval=SAVE_AFTER_MS)
        self._save.timeout.connect(self.save_now)
        self._hints = CaptionHints(self, mic_levels)
        self._layout = CaptionLayout(self, panel_cursor, is_valid=isValid)
        self._state = CaptionState(
            self,
            going=going,
            dialog_open=dialog_open,
            hidden_tick=hidden_tick,
            modal_open=lambda: QApplication.modalWindow() is not None,
        )
        self.card = (
            LookupCard(learner, keys, act=self._hints.learning_action)
            if learner is not None
            else None
        )
        if self.card is not None:
            # Re-lift after show or flag changes (macOS resets NSWindow.level).
            self.card.opened.connect(self._state.card_on_top)
            self.card.opened.connect(self._hints.looked_up)
            self.saved_occurrences.changed.connect(self.card.refresh_sentence)
        self.pointer_watch: PointerWatch | None = None
        if watch_pointer:
            from polyglotic_desktop.ui_next.kit.pointer_watch import PointerWatch

            self.pointer_watch = PointerWatch(self._state.under_the_mouse, self)
            self.pointer_watch.start()
        self._settings = SettingsSection(store)
        read = stored_windows(self._settings.values)
        self.taken_off = taken_off(
            c.translate_into for c in [read.last, *read.by_key.values()]
        )
        self.stored = read.only_offered({str(c) for c in target_languages()})
        self.mic = mic
        self.windows: dict[str, CaptionWindow] = {}
        self.say_it: SelectionReading | None = None
        self._reporting = False
        self._usage: UsageMeter | None = None
        self.joined_window: JoinedWindow | None = None
        self.pointer: Callable[[], QPoint] = QCursor.pos
        self.look, self.settle_after = CaptionLook(), SETTLE_AFTER_SEC
        self.second_languages: dict[Language, Language] = {}
        self.spoken_per_source: bool | None = None
        self.labels: dict[SourceId, SourceLabel] = {}
        self.you = "You"
        self.locked = self.tell_how_to_unlock = self.unlock_spot = False
        self.unlock_keys, self.live_keys, self.record_keys = "Ctrl+Alt+L", "", ""
        self.app_choices: Callable[[str], list[AppChoice]] = lambda key: []
        self.music_player: Callable[[str], bool] = lambda key: False
        self.lyrics = self.hidden = self.paused = self.minutes_used = False
        self.failing = self.unstable = self.busy = self.signed_out = self.aside = False
        self.connection: tuple[Notice | None, float | None] = (None, None)
        self._areas = areas
        self.reading: Callable[[str], bool] = lambda key: False
        self.clock: Callable[[], float] = time.monotonic
        self.word_breaks: WordBreaks | None = None
        self.word_actions: WordActions | None = None
        self.collections: CollectionStore | None = None
        self.preset_my_speech: bool | None = None
        self.read_mic_peak: Callable[[], float | None] = lambda: None
        self.show_on_speech = self.look.show_on_speech
        self.sights = HiddenWindows(self.look.pause_hidden_after)
        self.save_preset_language: Callable[[str, str, str], None] | None = None
        self.original_only = False
        self.line_choices = LineChoices()
        if (self.stored.first_use and self.stored.by_key) or self.taken_off:
            self.save_now()  # Avoid repeating migration on the next launch.

    # -- which windows ----------------------------------------------------------------

    def finish_session_end(self) -> None:
        self._layout.finish_session_end()

    def show_session_end(
        self,
        *,
        kept: Mapping[str, tuple[int, Callable[[], None]]],
        excluded_sources: frozenset[str] = frozenset(),
        saved: int = 0,
        new_words: int = 0,
        review: Callable[[str, SourceId], None] | None = None,
        on_window_closed: Callable[[], None] | None = None,
    ) -> None:
        self._layout.show_session_end(
            kept=kept,
            excluded_sources=excluded_sources,
            saved=saved,
            new_words=new_words,
            review=review,
            on_window_closed=on_window_closed,
        )

    def set_captioned(self, captioned: Sequence[tuple[str, SourceId]]) -> None:
        self._layout.set_captioned(captioned)

    def use_say_it(self, reading: SelectionReading) -> None:
        self.say_it = reading
        for window in self.windows.values():
            window.use_say_it(reading)

    def set_word_actions(self, actions: WordActions | None) -> None:
        self.word_actions = actions
        for window in self.windows.values():
            window.word_actions = actions

    def set_collections(self, collections: CollectionStore | None) -> None:
        self.collections = collections
        if self.card is not None:
            self.card.set_collections(collections)
        for window in self.windows.values():
            window.collections = collections  # type: ignore[attr-defined]

    def _current_sentence_vocabulary(
        self, language: str | None, save: Callable[[Vocabulary | None], None]
    ) -> None:
        learner = self.learner
        save(learner.of(language).vocabulary if learner is not None else None)

    # -- joined or separate -----------------------------------------------------------

    def join(self, key: str | None = None) -> None:
        self._layout.join(key)

    def separate(self) -> None:
        self._layout.separate()

    # -- what is left of the presets --------------------------------------------------

    def set_preset_my_speech(self, my_speech: bool | None) -> None:
        self.preset_my_speech = my_speech

    def set_line_choices(self, choices: LineChoices) -> None:
        self._layout.set_line_choices(choices)

    def set_original_only(self, on: bool) -> None:
        self._layout.set_original_only(on)

    def set_preset_languages(self, languages: Mapping[str, Mapping[str, str]]) -> None:
        self._layout.set_preset_languages(languages)

    def set_language_size(
        self, window: CaptionWindow, language: str, size: float
    ) -> None:
        self._layout.set_language_size(window, language, size)

    def set_asks_set_up(self, on: bool) -> None:
        self._layout.set_asks_set_up(on)

    def recent_spoken(self) -> tuple[str, ...]:
        return self.stored.recent_spoken

    def save_now(self) -> None:
        self._save.stop()
        self._settings.save(lambda: {STORED_KEY: self.stored.to_stored()})

    @property
    def show_mic_anywhere(self) -> bool:
        return any(w.choices.show_mic for w in self.windows.values())

    @property
    def show_mic_everywhere(self) -> bool:
        return bool(self.windows) and all(
            w.choices.show_mic for w in self.windows.values()
        )

    def show_window(self, key: str) -> None:
        window = self.windows.get(key)
        if window is not None and not self.out_of_sight:
            log.info("caption window %d shown from Home", window.index)
            window.show()
            self._state.card_on_top()

    def open_bar_controls(self) -> None:
        self._state.open_bar_controls()

    def set_language(self, key: str, code: str) -> None:
        window = self.windows.get(key)
        if window is not None:
            window.set_language(code)

    def set_show_mic(self, key: str, on: bool) -> None:
        window = self.windows.get(key)
        if window is not None:
            window.set_show_mic(on)

    def reset_places(self) -> None:
        for window in self.windows.values():
            window.reset_position()
        if self.joined_window is not None:
            self.joined_window.reset_position()

    def set_reporting(self, on: bool) -> None:
        self._reporting = on
        for window in self.windows.values():
            window.set_reporting(on)

    def show_usage(self, meter: UsageMeter | None) -> None:
        self._usage = meter
        for window in self.windows.values():
            window.set_usage(meter)

    def set_show_mic_everywhere(self, on: bool) -> None:
        for window in self.windows.values():
            window.set_show_mic(on)

    def targets(self) -> dict[SourceId, tuple[Language, ...]]:
        return self._hints.targets()

    def spoken_languages(self) -> dict[SourceId, Language | None]:
        return self._hints.spoken_languages()

    def songs_sources(self) -> frozenset[SourceId]:
        return self._hints.songs_sources()

    def set_lyrics(self, on: bool) -> None:
        self.lyrics = on
        for window in self.windows.values():
            window.set_lyrics(on)

    def set_spoken_per_source(self, used: bool) -> None:
        self.spoken_per_source = used
        self._hints.spoken_fallbacks()

    def set_spoken_everywhere(self, code: str | None) -> None:
        for window in self.windows.values():
            if not self.music_player(window.key):
                base = self.stored.by_key[window.key]
                self.stored.by_key[window.key] = replace(base, spoken_language=code)
                window.set_spoken_language(code)
        self._save.start()

    # -- captions ---------------------------------------------------------------------

    def apply(self, update: CaptionUpdate) -> None:
        self._hints.apply_update(update, now=time.monotonic())

    def side_panel_opened(self) -> None:
        self._hints.side_panel_opened()

    def mark_pc_voice_noticed(self) -> None:
        if self.stored.pc_voice_noticed:
            return
        self.stored.pc_voice_noticed = True
        self._save.start()

    def show_capture_status(
        self, status: Mapping[SourceId, CaptureIssue | None], crostini: bool
    ) -> None:
        self._hints.show_capture_status(status, crostini)

    def heard(self, under_way: Collection[SourceId]) -> None:
        self._hints.heard(under_way, now=time.monotonic())

    def captioned(self, source_id: str) -> None:
        self._hints.captioned(source_id, now=time.monotonic())

    # -- above a game that is itself always on top ------------------------------------

    def keep_on_top(self) -> None:
        self._state.keep_on_top()

    # -- the session's, for every window ----------------------------------------------

    def entry_changed(self, entry: DictionaryEntry) -> None:
        self._hints.entry_changed(entry)

    def dictionary_ready(self) -> None:
        for window in self.windows.values():
            window.dictionary_ready()

    def learning_changed(self, what: str) -> None:
        self._hints.learning_changed(what)

    def restyle(self) -> None:
        for window in self.windows.values():
            window.restyle()
        if self.joined_window is not None:
            self.joined_window.restyle()

    @contextmanager
    def batch_settings(self) -> Iterator[None]:
        with ExitStack() as stack:
            for window in self.windows.values():
                stack.enter_context(window.batch_settings())
            yield

    def set_look(self, look: CaptionLook) -> None:
        self._state.set_look(look)

    def set_settle_after(self, seconds: float) -> None:
        self.settle_after = seconds
        for window in self.windows.values():
            window.view.set_settle_after(seconds)

    def set_second_languages(self, seconds: Mapping[Language, Language]) -> None:
        if dict(seconds) == self.second_languages:
            return
        self.second_languages = dict(seconds)
        for window in self.windows.values():
            window.set_second_languages(self.second_languages)

    def set_labels(self, labels: Mapping[SourceId, SourceLabel], you: str) -> None:
        if dict(labels) == self.labels and you == self.you:
            return
        self.labels, self.you = dict(labels), you
        for window in self.windows.values():
            window.set_labels(self.labels, you)
        self.labels_changed.emit()

    def set_paused(self, paused: bool) -> None:
        self.paused = paused
        for window in self.windows.values():
            window.set_paused(paused)

    def set_connection(self, notice: Notice | None, retry_in: float | None) -> None:
        self._state.set_connection(notice, retry_in)

    def set_minutes_used(self, used: bool) -> None:
        self.minutes_used = used
        for window in self.windows.values():
            window.set_minutes_used(used)

    def set_failing(self, failing: bool) -> None:
        self.failing = failing
        for window in self.windows.values():
            window.set_failing(failing)

    def set_unstable(self, unstable: bool) -> None:
        self.unstable = unstable
        for window in self.windows.values():
            window.set_unstable(unstable)

    def set_busy(self, busy: bool) -> None:
        self._state.set_busy(busy)

    def show_notice(self, text: str) -> None:
        for window in self.windows.values():
            window.show_notice(text)

    def show_kept_notice(self, open_settings: Callable[[], None]) -> bool:
        return self._state.show_kept_notice(open_settings)

    def offer_upgrade(self, text: str) -> None:
        plus = html.escape(_tr("Get Plus"))
        line = (
            f'{html.escape(text)} &nbsp;<a href="upgrade" style="color: {ACCENT};'
            f' text-decoration: none; font-weight: 600;">{plus}</a>'
        )
        for window in self.windows.values():
            window.show_notice(line)

    def set_live_keys(self, keys: str) -> None:
        self.live_keys = keys
        for window in self.windows.values():
            window.set_live_keys(keys)

    def set_record_keys(self, keys: str) -> None:
        self.record_keys = keys
        for window in self.windows.values():
            window.record_button.set_shortcut(keys)

    def go_live(self) -> None:
        for window in self.windows.values():
            window.go_live()

    def step_text(self, steps: int) -> None:
        self._state.step_text(steps)

    def set_locked(self, locked: bool) -> None:
        self._state.set_locked(locked)

    def set_timestamp_mode(self, mode: str) -> None:
        mode = mode if mode in ("local", "elapsed", "both") else "local"
        if mode == self.timestamp_mode:
            return
        self.timestamp_mode = mode
        for window in self.windows.values():
            window.set_timestamp_mode(mode)
        self.look_changed.emit()

    def set_unlock_spot(self, on: bool) -> None:
        self.unlock_spot = on
        for window in self.windows.values():
            window.unlock_spot.catch(on)

    def set_unlock_keys(self, keys: str) -> None:
        self.unlock_keys = keys
        for window in self.windows.values():
            window.set_unlock_keys(keys)
        if self.joined_window is not None:
            self.joined_window.set_unlock_keys(keys)

    def carry(self, old: str, new: str) -> None:
        if (found := self.stored.by_key.get(old)) is not None:
            self.stored.by_key[new] = found
            self._save.start()

    def set_hidden(self, hidden: bool) -> None:
        self._state.set_hidden(hidden)

    def tick(self) -> None:
        self._state.tick()

    def paused_sources(self) -> frozenset[SourceId]:
        return self._state.paused_sources()

    def sight(self, key: str) -> tuple[Sight, int | None]:
        return self._state.sight(key)

    @property
    def out_of_sight(self) -> bool:
        return self.hidden or self.signed_out or self.aside

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() is QEvent.Type.WindowBlocked:
            QTimer.singleShot(0, self, self._state.step_aside)
        return False

    def close(self) -> None:
        self._state.close_all()
