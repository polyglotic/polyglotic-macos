"""State-owning controller for caption routing, hints, capture status, mic levels, and learning sync."""

from __future__ import annotations

import logging
import time
from collections.abc import Collection, Mapping
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.captions import CaptionKind
from polyglotic_desktop.core.listening.display import ListeningMark
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.settings import agreed_language
from polyglotic_desktop.core.listening.songs import heard_as_songs
from polyglotic_desktop.core.listening.sources import SAMPLE, SourceId
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared.language_rules import rules
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next import capture_status
from polyglotic_desktop.ui_next.kit.line_actions import save_hint
from polyglotic_desktop.ui_next.render.reading_lines import language_of
from polyglotic_desktop.ui_next.views.sound import level_of

if TYPE_CHECKING:
    from PySide6.QtCore import QTimer

    from polyglotic_desktop.core.lexicon.entries import DictionaryEntry
    from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
    from polyglotic_desktop.ports.capture import CaptureIssue
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.lookup_card import Action

ON_TOP_EVERY_SEC = 1.0
log = logging.getLogger("polyglotic_desktop.ui_next.caption_windows")


class CaptionHints:
    """Owns mic-level polling, caption hints, listening marks, and learning-action gating."""

    def __init__(self, manager: CaptionWindows, mic_levels: QTimer) -> None:
        self._manager = manager
        self.mic_levels = mic_levels
        self.mic_levels.timeout.connect(self.poll_mic_level)
        self.on_top_at = -ON_TOP_EVERY_SEC
        self.can_lookup_hint: dict[str, bool] = {}
        self.marks: dict[str, ListeningMark] = {}
        self.acting = False

    def reset_mark(self, key: str) -> None:
        self.marks[key] = ListeningMark()

    def clear_mark(self, key: str) -> None:
        self.marks.pop(key, None)

    def mic_changed(self) -> None:
        manager = self._manager
        manager.languages_changed.emit()
        manager.mic_wanted.emit(manager.show_mic_anywhere)
        self.sync_mic_levels()
        manager._state.say_sights()

    def sync_mic_levels(self) -> None:
        manager = self._manager
        if manager.show_mic_anywhere and not manager.out_of_sight:
            if not self.mic_levels.isActive():
                self.mic_levels.start()
            self.poll_mic_level()
        else:
            self.mic_levels.stop()
            for window in manager.windows.values():
                window._popovers.set_mic_level(None)

    def poll_mic_level(self) -> None:
        manager = self._manager
        level = level_of(manager.read_mic_peak())
        for window in manager.windows.values():
            window._popovers.set_mic_level(level if window.choices.show_mic else None)

    def targets(self) -> dict[SourceId, tuple[Language, ...]]:
        """Each source's target languages; the mic's unions every window showing it."""
        manager = self._manager
        found: dict[SourceId, tuple[Language, ...]] = {}
        mic: list[Language] = []
        shown = False
        for window in manager.windows.values():
            target = window.choices.target
            own = (target,) if target is not None else ()
            found[window.source] = own
            if window.choices.show_mic:
                shown = True
                mic += own
        if shown and manager.mic is not None:
            found[manager.mic] = tuple(dict.fromkeys(mic))
        return found

    def spoken_languages(self) -> dict[SourceId, Language | None]:
        """Each source's spoken language (None: Detect); the mic uses the agreed one."""
        manager = self._manager
        found: dict[SourceId, Language | None] = {}
        mic: list[Language | None] = []
        for window in manager.windows.values():
            found[window.source] = window.choices.spoken
            if window.choices.show_mic:
                mic.append(window.choices.spoken)
        if mic and manager.mic is not None:
            found[manager.mic] = agreed_language(mic)
        return found

    def songs_sources(self) -> frozenset[SourceId]:
        """Sources heard in songs mode: Lyrics on, music player, spoken Detect."""
        manager = self._manager
        return frozenset(
            window.source
            for window in manager.windows.values()
            if heard_as_songs(
                manager.lyrics, manager.music_player(window.key), window.choices.spoken
            )
        )

    def spoken_fallbacks(self) -> None:
        """Mark windows falling back to Detect on single-spoken-language servers."""
        manager = self._manager
        agreed = agreed_language(w.choices.spoken for w in manager.windows.values())
        for window in manager.windows.values():
            own = window.choices.spoken
            window.set_spoken_fallback(
                manager.spoken_per_source is False and own is not None and own != agreed
            )

    def apply_update(self, update: CaptionUpdate, *, now: float | None = None) -> None:
        """Deliver a caption update on the UI thread to every matching window."""
        manager = self._manager
        with spans.span("caption_windows.apply"):
            changed = False
            if manager.sights.any_hidden:
                self.heard_hidden(update)
            for window in manager.windows.values():
                shown = window.receive(update)
                changed = shown or changed
                if shown and update.kind is CaptionKind.FINISHED:
                    self.show_hint(window, update)
                    self.reading_hint(window, update)
            current = time.monotonic() if now is None else now
            if changed and current - self.on_top_at >= ON_TOP_EVERY_SEC:
                self.on_top_at = current
                manager.keep_on_top()

    def heard_hidden(self, update: CaptionUpdate) -> None:
        """Mark hidden windows captioning and raise them when show_on_speech is set."""
        manager = self._manager
        now = manager.clock()
        started = False
        for key, window in manager.windows.items():
            if update.source_id == window.source:
                started = manager.sights.captioned(key, now) or started
        if started and manager.show_on_speech and manager.hidden:
            log.info("caption windows shown: speech started in a hidden one")
            manager.show_wanted.emit()
        manager._state.say_sights()

    def show_hint(self, window: CaptionWindow, update: CaptionUpdate) -> None:
        """Teach each action once, starting on a finished caption."""
        manager = self._manager
        if manager.card is None or manager.learner is None:
            return
        host = window.host
        owner = host.columns[0] if host is not None and host.columns else window
        if any(
            manager.learner.has_dictionary(code)
            for code in (update.language, *update.languages_heard)
        ):
            self.can_lookup_hint[owner.key] = True
        if owner.notices.hint is not None:
            return
        text, key = self.next_hint(
            can_lookup=self.can_lookup_hint.get(owner.key, False)
        )
        owner.set_hint(text, key)

    def next_hint(self, *, can_lookup: bool = True) -> tuple[str | None, str]:
        manager = self._manager
        from polyglotic_desktop.ui_next.caption_window import panel_hint, word_hint

        if can_lookup and not manager.stored.looked_up:
            return word_hint(), ""
        if not manager.stored.saved_line:
            return save_hint(), manager.local_keys.line_key_label(LineKey.SAVE)
        if not manager.stored.opened_panel:
            return (
                panel_hint(),
                manager.local_keys.window_key_label(WindowAction.SIDE_PANEL),
            )
        return None, ""

    def reading_hint(self, window: CaptionWindow, update: CaptionUpdate) -> None:
        """Show the one-time reading-line tip after the learner's first lookup."""
        manager = self._manager
        if manager.stored.reading_hinted or (
            manager.card is not None and not manager.stored.looked_up
        ):
            return
        from polyglotic_desktop.ui_next.caption_window import (
            HINTED_LINES,
            READING_HINT_SEC,
        )
        from polyglotic_desktop.ui_next.caption_window import (
            reading_hint as reading_hint_text,
        )

        for language in (update.language, window.choices.target):
            code = language_of(language)
            if (
                code is not None
                and rules(code).reading in HINTED_LINES
                and code not in manager.look.reading_lines
                and window.reads(language)
            ):
                manager.stored.reading_hinted = True
                window.show_notice(reading_hint_text(code), READING_HINT_SEC)
                manager._save.start()
                return

    def advance_hint(self) -> None:
        manager = self._manager
        for window in manager.windows.values():
            if window.notices.hint is not None:
                text, key = self.next_hint(
                    can_lookup=self.can_lookup_hint.get(window.key, False)
                )
                window.set_hint(text, key)
        manager._save.start()

    def _mark_hint_done(self, field: str) -> None:
        stored = self._manager.stored
        if getattr(stored, field):
            return
        setattr(stored, field, True)
        self.advance_hint()

    def looked_up(self) -> None:
        self._mark_hint_done("looked_up")

    def saved_line(self) -> None:
        self._mark_hint_done("saved_line")

    def side_panel_opened(self) -> None:
        self._mark_hint_done("opened_panel")

    def show_capture_status(
        self,
        status: Mapping[SourceId, CaptureIssue | None],
        crostini: bool,
    ) -> None:
        for window in self._manager.windows.values():
            source = window.source
            issue = status.get(source)
            if (
                issue is None
                and window.mic is not None
                and window.mic in window.view.sources
            ):
                issue = status.get(window.mic)
                if issue:
                    source = window.mic
            if issue:
                message = capture_status.explanation(issue, mic=source == window.mic)
            elif window.source != SAMPLE and any(
                s in status for s in window.view.sources
            ):
                message = capture_status.listening_for_speech()
            elif crostini and window.source != SAMPLE:
                message = capture_status.chromebook_help()
            else:
                message = ""
            window._notice_display.set_capture_message(message)

    def heard(
        self,
        under_way: Collection[SourceId],
        *,
        now: float | None = None,
    ) -> None:
        """Update every window's listening mark from the sources currently speaking."""
        current = time.monotonic() if now is None else now
        for key, window in self._manager.windows.items():
            mark = self.marks[key]
            mark.heard([s for s in under_way if s in window.view.sources], current)
            window.set_listening(mark.showing(current))
            window.speaking = mark.speaking()

    def captioned(self, source_id: str, *, now: float | None = None) -> None:
        """Update listening marks when a finished or withdrawn caption arrives."""
        current = time.monotonic() if now is None else now
        for key, window in self._manager.windows.items():
            if source_id in window.view.sources:
                mark = self.marks[key]
                mark.captioned(SourceId(source_id), current)
                window.set_listening(mark.showing(current))

    def learning_action(self, action: Action) -> None:
        """Run a lookup-card learning action and repaint only matching entries."""
        self.acting = True
        try:
            with spans.span("caption_windows.learning_action"):
                entry = action()
        finally:
            self.acting = False
        if entry is not None:
            self.entry_changed(entry)

    def entry_changed(self, entry: DictionaryEntry) -> None:
        """Repaint captions holding `entry` across every window without relayout."""
        texts = tuple(t for t in (entry.headword, entry.traditional) if t)
        for window in self._manager.windows.values():
            window.entry_changed(entry.entry_id, texts)

    def learning_changed(self, what: str) -> None:
        """Redraw learning marks unless a lookup-card action handles the repaint."""
        if self.acting:
            return
        for window in self._manager.windows.values():
            window.learning_changed(what)
        if self._manager.card is not None:
            self._manager.card.refresh()
