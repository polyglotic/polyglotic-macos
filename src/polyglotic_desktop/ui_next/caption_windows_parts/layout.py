"""State-owning controller for caption window lifecycle, joining, placement, and per-window choices."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from functools import partial
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.sources import SAMPLE, SourceId, SourceLabel
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.caption_window import (
    LIMIT,
    ORIGINAL_ONLY,
    JoinedChoices,
    Language,
    LineChoices,
)
from polyglotic_desktop.ui_next.views.captions import CAPTION_TEXT_SIZES
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.end_session import EndSessionCard
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow

ACCENT = "#7c9cff"
log = logging.getLogger("polyglotic_desktop.ui_next.caption_windows")


class CaptionLayout:
    """Owns window ordering, spare joined host, end-session cards, and preset overrides."""

    def __init__(
        self,
        manager: CaptionWindows,
        panel_cursor: Callable[[int], bool] | None,
        *,
        is_valid: Callable[[object], bool],
    ) -> None:
        self._manager = manager
        self._is_valid = is_valid
        self.panel_cursor = panel_cursor
        self.order: list[str] = []
        self.spare_joined: JoinedWindow | None = None
        self.end_cards: dict[str, EndSessionCard] = {}
        self.end_kept_keys: set[str] = set()
        self.end_closed_notify: Callable[[], None] | None = None
        self.closed_end_notify: Callable[[], None] | None = None
        self.preset_languages: Mapping[str, Mapping[str, str]] = {}
        self.applying_preset_languages = False

    def ordered(self) -> list[CaptionWindow]:
        windows = self._manager.windows
        return [windows[key] for key in self.order if key in windows]

    def finish_session_end(self) -> None:
        """Commit and clear any open session-end decision, even after windows closed."""
        for card in self.end_cards.values():
            if self._is_valid(card):
                card.finish()
        self.end_cards.clear()
        self.end_kept_keys.clear()
        self.end_closed_notify = None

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
        """Show each window the outcome of its own archived session."""
        manager = self._manager
        self.finish_session_end()
        closed_notify, self.closed_end_notify = (
            on_window_closed or self.closed_end_notify,
            None,
        )
        if not manager.windows:
            return
        from polyglotic_desktop.ui_next.end_session import EndSessionCard

        self.end_closed_notify = closed_notify if kept else None
        for key, window in manager.windows.items():
            open_review = (
                partial(review, window.key, window.source)
                if review is not None
                else None
            )
            if (session := kept.get(window.source)) is not None:
                count, delete = session
                card = EndSessionCard(
                    window,
                    count,
                    kept=True,
                    delete=delete,
                    saved=saved,
                    new_words=new_words,
                    review=open_review,
                )
                self.end_kept_keys.add(key)
            elif window.source in excluded_sources:
                card = EndSessionCard(
                    window,
                    None,
                    kept=False,
                    delete=lambda: None,
                    saved=saved,
                    new_words=new_words,
                    review=open_review,
                )
            else:
                continue
            card.show()
            card.raise_()
            self.end_cards[key] = card

    def set_captioned(self, captioned: Sequence[tuple[str, SourceId]]) -> None:
        """Open windows for the first LIMIT captioned sources and close any others."""
        manager = self._manager
        wanted = list(dict(captioned).items())[:LIMIT]
        self.order = [key for key, _ in wanted]
        keys = {key for key, _ in wanted}
        changed = False
        closing = [
            (key, manager.windows.pop(key))
            for key in [k for k in manager.windows if k not in keys]
        ]
        for key, window in closing:
            self.close_window(key, window)
            changed = True
        for index, (key, source) in enumerate(wanted):
            found = manager.windows.get(key)
            if found is not None and found.source == source:
                continue
            if found is not None:
                self.close_window(key, manager.windows.pop(key))
            manager.windows[key] = self.open_window(key, source, index)
            changed = True
        if not changed:
            return
        manager.stored.first_use = False  # windows from now on are new ones
        for window in manager.windows.values():
            window.windows = len(manager.windows)
            self.apply_original(window)  # a new one: as every window shows
        self.arrange()
        manager._hints.spoken_fallbacks()
        manager.languages_changed.emit()
        manager.mic_wanted.emit(manager.show_mic_anywhere)
        manager._hints.sync_mic_levels()
        manager._state.say_sights()

    def _attach_resize_hint(self, target: CaptionWindow | JoinedWindow) -> None:
        if self.panel_cursor is not None:
            from polyglotic_desktop.ui_next.kit.resize_handle import PanelResizeCursor

            target.resize_hint = PanelResizeCursor(target, self.panel_cursor)

    def _discard_host(self, host: JoinedWindow) -> None:
        host.removeEventFilter(self._manager)
        host.close()
        host.deleteLater()

    def open_window(self, key: str, source: SourceId, index: int) -> CaptionWindow:
        manager = self._manager
        from polyglotic_desktop.ui_next.caption_window import CaptionWindow

        choices = manager.stored.by_key.get(key)
        if choices is None:
            choices = manager.stored.by_key[key] = manager.stored.for_new(
                index,
                key,
                manager.offer_set_up,
                manager.music_player(key),
                my_speech=manager.preset_my_speech,
            )
            manager._save.start()
        label = manager.labels.get(source) or SourceLabel(key, ACCENT)
        window = CaptionWindow(
            key,
            source,
            choices,
            label,
            replace(manager.look, opacity=choices.opacity),
            index,
            manager.mic,
            manager._areas,
            keys=manager.keys,
            learner=manager.learner,
            card=manager.card,
            recording_available=manager.recording_available,
            saved_occurrences=manager.saved_occurrences,
            local_keys=manager.local_keys,
        )
        window.view.word_breaks = manager.word_breaks
        window.word_actions = manager.word_actions
        window.collections = manager.collections  # type: ignore[attr-defined]
        if not manager.look.on_top:
            window.set_always_on_top(False)
        self._attach_resize_hint(window)
        if manager.save_preset_language is not None:
            window.save_preset_language = partial(manager.save_preset_language, key)
        with window.batch_settings():
            self._wire_window(window, key, source, choices)
        self._wire_window_history(window)
        return window  # shown by arrange: on its own, or as a column

    def _wire_window(
        self,
        window: CaptionWindow,
        key: str,
        source: SourceId,
        choices: object,
    ) -> None:
        manager = self._manager
        window.view.set_settle_after(manager.settle_after)
        window.set_second_languages(manager.second_languages)
        window.set_labels(manager.labels, manager.you)
        window.set_paused(manager.paused)
        window.set_minutes_used(manager.minutes_used)
        window.set_failing(manager.failing)
        window.set_unstable(manager.unstable)
        window.set_connection(*manager.connection)
        window.set_unlock_keys(manager.unlock_keys)
        window.set_live_keys(manager.live_keys)
        window.record_button.set_shortcut(manager.record_keys)
        window.unlock_spot.catch(manager.unlock_spot)
        window.set_locked(manager.locked)
        window.set_timestamp_mode(manager.timestamp_mode)
        window.record_button.clicked.connect(
            lambda checked: manager.record_wanted.emit(window, checked)
        )
        window.use_say_it(manager.say_it)
        window.music_player = manager.music_player(key)
        window.set_lyrics(manager.lyrics)
        window.lyrics_wanted.connect(manager.lyrics_wanted)
        window._popovers.set_start_like_this(manager.stored.start_like_this)
        window.start_like_this_wanted.connect(
            lambda on: self.start_like_this(window, on)
        )
        window.set_asks_set_up(manager.offer_set_up and not manager.stored.set_up)
        window.ask_set_up_wanted.connect(self.set_asks_set_up)
        window.set_up_done.connect(
            lambda as_default: self.set_up_done(window, as_default)
        )
        if self.asks_set_up() and source != SAMPLE:  # the sample is a trial
            window.ask_set_up()
        manager._hints.reset_mark(key)
        if manager.hidden:  # opened hidden: its timer starts now
            manager.sights.hide(key, manager.clock())
            manager._state.hidden_tick.start()
        window.changed.connect(lambda: self.changed(window))
        window.language_changed.connect(manager._hints.spoken_fallbacks)
        window.language_changed.connect(manager.languages_changed)
        window.language_size_wanted.connect(
            lambda language, size: self.set_language_size(window, language, size)
        )
        window.size_languages_changed.connect(
            lambda: self.size_languages_changed(window)
        )
        window.set_language_sizes(choices.language_sizes)  # type: ignore[attr-defined]
        window.second_wanted.connect(manager.second_language_wanted)
        window.mic_changed.connect(manager._hints.mic_changed)
        window.lock_wanted.connect(manager.lock_wanted)
        window.unlock_wanted.connect(manager.unlock_wanted)
        window.hide_wanted.connect(manager.hide_wanted)
        window.all_settings_wanted.connect(manager.all_settings_wanted)
        window.saved_sentences_wanted.connect(manager.saved_sentences_wanted)
        window.saved_sentence_wanted.connect(manager.saved_sentence_wanted)
        window.line_saved.connect(manager._hints.saved_line)
        window.panel_wanted.connect(manager.panel_wanted)
        window.opacity_wanted.connect(lambda opacity: self.set_opacity(window, opacity))
        window.on_top_wanted.connect(manager.on_top_wanted)
        window.links_wanted.connect(manager.links_wanted)
        window.set_line_choices(manager.line_choices)
        window.long_lines_wanted.connect(manager.long_lines_wanted)
        window.upgrade_wanted.connect(manager.upgrade_wanted)
        window.app_choices = lambda: manager.app_choices(key)
        window.recent_spoken = manager.recent_spoken
        window.app_wanted.connect(lambda name: manager.app_wanted.emit(key, name))
        window.stop_wanted.connect(lambda: manager.stop_wanted.emit(window.key))
        window.report_wanted.connect(manager.report_wanted)
        window.set_reporting(manager._reporting)
        window.set_usage(manager._usage)

    def _wire_window_history(self, window: CaptionWindow) -> None:
        manager = self._manager
        window.transcript_wanted.connect(
            lambda: manager.transcript_toggle_wanted.emit(window.key)
        )
        window.transcript_line_wanted.connect(
            lambda line: manager.transcript_line_wanted.emit(window.key, line)
        )
        window.edit_line_wanted.connect(
            lambda line: manager.edit_line_wanted.emit(window.key, line)
        )
        # History is wired after the interface is built. Resolve through the
        # manager so a window made during that build sees the later wiring.
        window.line_for = lambda caption_id: manager.line_for(caption_id)
        window.archive_row_for = lambda ref: manager.archive_row_for(ref)
        window.sentence_vocabulary = lambda language, save: manager.sentence_vocabulary(
            language, save
        )
        window.line_speaker = manager.line_speaker
        window.join_wanted.connect(lambda: self.join(window.key))
        window.installEventFilter(manager)  # a dialog blocking it

    def close_window(self, key: str, window: CaptionWindow) -> None:
        manager = self._manager
        if (card := self.end_cards.pop(key, None)) is not None and self._is_valid(card):
            was_kept = (
                key in self.end_kept_keys and card.isVisible() and not card._discard
            )
            self.end_kept_keys.discard(key)
            card.finish()
            if not self.end_cards and (notify := self.end_closed_notify) is not None:
                self.end_closed_notify = None
                if was_kept:
                    notify()
        manager.window_closed.emit(window)
        log.info("caption window %d closed: its app no longer captioned", window.index)
        manager._hints.clear_mark(key)
        manager.sights.forget(key)
        if not manager.sights.any_hidden:
            manager._state.hidden_tick.stop()
        if manager.joined_window is not None:
            manager.joined_window.remove(window)
        window.removeEventFilter(manager)
        window.close()
        window.deleteLater()

    def close_joined(self) -> None:
        manager = self._manager
        if manager.joined_window is not None:
            joined, manager.joined_window = manager.joined_window, None
            self._discard_host(joined)
        if self.spare_joined is not None:
            spare, self.spare_joined = self.spare_joined, None
            self._discard_host(spare)

    def join(self, key: str | None = None) -> None:
        """Join every window into one column host at `key`'s place and height."""
        manager = self._manager
        ordered = self.ordered()
        if manager.joined_window is not None or len(ordered) < 2:
            return
        with spans.span("caption_windows.join"):
            commanding = manager.windows[key] if key in manager.windows else ordered[0]
            manager.stored.joined = JoinedChoices(
                True,
                commanding.choices.preset,
                self.joined_place(commanding, ordered),
                manager.stored.joined.shares,
                chosen=True,
            )
            self.arrange()
        manager._save.start()

    def separate(self) -> None:
        """Restore each window to its own place until joined again."""
        manager = self._manager
        if not manager.stored.joined.on:
            return
        with spans.span("caption_windows.separate"):
            manager.stored.joined = replace(
                manager.stored.joined, on=False, chosen=True
            )
            self.arrange()
        manager._save.start()

    def joined_place(
        self, commanding: CaptionWindow, ordered: list[CaptionWindow]
    ) -> Rect:
        """Screen rect for a joined host derived from `commanding` (or its host)."""
        host = commanding.host
        if host is not None:
            return host._place()
        start = commanding._place()
        areas = self._manager._areas()
        area = placement.area_for(start, areas) or (areas[0] if areas else start)
        width = sum(window._place().width for window in ordered)
        return placement.joined(start, commanding.choices.preset, width, area)

    def arrange(self) -> None:
        """Arrange windows into the joined host or standalone windows."""
        manager = self._manager
        ordered = self.ordered()
        was_joined = manager.joined_window is not None
        if manager.stored.joined.on and len(ordered) >= 2:
            for window in ordered:
                if window.in_study:
                    window.leave_study()
            joined = manager.joined_window
            if joined is None:
                joined = manager.joined_window = self.make_joined(ordered)
            joined.set_columns(ordered)
            joined.setVisible(not manager.out_of_sight)
            if (
                not manager.look.on_top
                and manager.on_top is not None
                and joined.isVisible()
            ):
                manager.on_top.set_normal_level([int(joined.winId())])
            log.info(
                "caption windows joined, %d columns: %s",
                len(ordered),
                "hidden" if manager.out_of_sight else "shown",
            )
        else:
            if manager.joined_window is not None:
                joined, manager.joined_window = manager.joined_window, None
                joined.set_columns([])
                joined.hide()
                if self.spare_joined is not None and self.spare_joined is not joined:
                    self.spare_joined.close()
                    self.spare_joined.deleteLater()
                self.spare_joined = joined
            for window in ordered:
                window.setVisible(not manager.out_of_sight)
            if not manager.look.on_top and manager.on_top is not None:
                shown = [
                    int(w.winId()) for w in ordered if w.isWindow() and w.isVisible()
                ]
                if shown:
                    manager.on_top.set_normal_level(shown)
            log.info(
                "caption windows on their own, %d: %s",
                len(ordered),
                "hidden" if manager.out_of_sight else "shown",
            )
        manager._state.card_on_top()
        if was_joined != (manager.joined_window is not None):
            manager.joined_changed.emit(not was_joined)

    def make_joined(self, ordered: list[CaptionWindow]) -> JoinedWindow:
        manager = self._manager
        choices = manager.stored.joined
        if self.spare_joined is not None:
            joined, self.spare_joined = self.spare_joined, None
            joined.choices = choices
            joined.set_locked(manager.locked)
            joined.set_unlock_keys(manager.unlock_keys)
            joined.place_at(choices.geometry or self.joined_place(ordered[0], ordered))
            return joined
        from polyglotic_desktop.ui_next.joined_window import JoinedWindow

        joined = JoinedWindow(choices, manager._areas, manager.keys)
        self._attach_resize_hint(joined)
        joined.set_locked(manager.locked)
        joined.set_unlock_keys(manager.unlock_keys)
        joined.place_at(choices.geometry or self.joined_place(ordered[0], ordered))
        joined.changed.connect(lambda: self.joined_moved(joined))
        joined.separate_wanted.connect(self.separate)
        joined.lock_wanted.connect(manager.lock_wanted)
        joined.all_settings_wanted.connect(manager.all_settings_wanted)
        joined.panel_wanted.connect(manager.panel_wanted)
        joined.opacity_wanted.connect(self.set_joined_opacity)
        joined.on_top_wanted.connect(manager.on_top_wanted)
        if not manager.look.on_top:
            joined.set_always_on_top(False)
        joined.installEventFilter(manager)  # a dialog blocking it
        return joined

    def joined_moved(self, joined: JoinedWindow) -> None:
        self._manager.stored.joined = joined.choices
        self._manager._save.start()

    def changed(self, window: CaptionWindow) -> None:
        manager = self._manager
        if self.applying_preset_languages:
            return
        before = manager.stored.by_key.get(window.key)
        spoken = window.choices.spoken_language
        if before is None or before.spoken_language != spoken:
            manager.stored.spoken_named(spoken)  # first in the lists
        if manager.original_only and window.choices.translate_into != ORIGINAL_ONLY:
            manager.translations_wanted.emit()  # a language picked: shown again
        choices = window.choices
        if before is not None:
            overridden = self.preset_languages.get(window.key, {})
            choices = replace(
                choices,
                **{field: getattr(before, field) for field in overridden},
            )
        manager.stored.by_key[window.key] = choices
        last = choices
        if manager.music_player(window.key):
            last = replace(last, spoken_language=manager.stored.last.spoken_language)
        manager.stored.last = last
        manager._save.start()

    def set_opacity(self, window: CaptionWindow, opacity: float) -> None:
        """Change and save only this caption column's panel opacity."""
        manager = self._manager
        chosen = round(min(1.0, max(0.0, opacity)), 2)
        if chosen == window.choices.opacity:
            return
        window.choices = replace(window.choices, opacity=chosen)
        window.set_look(replace(manager.look, opacity=chosen))
        self.changed(window)
        manager.look_changed.emit()

    def set_joined_opacity(self, opacity: float) -> None:
        for window in self._manager.windows.values():
            self.set_opacity(window, opacity)

    def set_original_only(self, on: bool) -> None:
        """Show original only in every window while preserving translation choices."""
        manager = self._manager
        if on == manager.original_only:
            return
        manager.original_only = on
        for window in manager.windows.values():
            self.apply_original(window)
        manager._save.start()

    def set_preset_languages(self, languages: Mapping[str, Mapping[str, str]]) -> None:
        """Apply the preset's language choices over each window's saved choices."""
        previous = self.preset_languages
        if languages == previous:
            return
        self.preset_languages = languages
        for key in previous.keys() | languages.keys():
            window = self._manager.windows.get(key)
            if window is not None and previous.get(key) != languages.get(key):
                self.apply_preset_languages(window)

    def apply_preset_languages(self, window: CaptionWindow) -> None:
        manager = self._manager
        key = window.key
        base = manager.stored.by_key[key]
        choices = self.preset_languages.get(key, {})
        spoken = choices.get("spoken_language", base.spoken_language)
        target = choices.get(
            "translate_into",
            manager.stored.kept_languages.get(key, base.translate_into),
        )
        spoken = spoken or None
        if spoken != window.choices.spoken_language:
            manager.stored.spoken_named(spoken)
            manager._save.start()
        self.applying_preset_languages = True
        try:
            window.set_spoken_language(spoken)
            window.set_language(ORIGINAL_ONLY if manager.original_only else target)
        finally:
            self.applying_preset_languages = False

    def apply_original(self, window: CaptionWindow) -> None:
        manager = self._manager
        if window.key in self.preset_languages:
            self.apply_preset_languages(window)
            return
        kept = manager.stored.kept_languages
        language = window.choices.translate_into
        if manager.original_only and language != ORIGINAL_ONLY:
            kept[window.key] = language
            window.set_language(ORIGINAL_ONLY)
        elif not manager.original_only and language == ORIGINAL_ONLY:
            back = kept.pop(window.key, None)
            if back is not None:
                window.set_language(back)
        elif not manager.original_only:
            kept.pop(window.key, None)

    def size_languages_changed(self, window: CaptionWindow) -> None:
        manager = self._manager
        pending = manager.stored.pending_spoken_sizes.get(window.key)
        if pending is not None:
            spoken = window.choices.spoken or window.heard_language()
            if spoken is not None and spoken != window.choices.target:
                del manager.stored.pending_spoken_sizes[window.key]
                if spoken not in window.choices.language_sizes:
                    self.set_language_size(window, str(spoken), pending)
                manager._save.start()

    def set_language_size(
        self, window: CaptionWindow, language: str, size: float
    ) -> None:
        code = Language(language)
        low, high = CAPTION_TEXT_SIZES
        chosen = round(min(high, max(low, size)), 2)
        sizes = dict(window.choices.language_sizes)
        if code in sizes and chosen == sizes[code]:
            return
        sizes.pop(code, None)
        sizes[code] = chosen
        window.choices = replace(window.choices, language_sizes=sizes)
        window.set_language_sizes(sizes)
        self.changed(window)
        self._manager._save.start()

    def asks_set_up(self) -> bool:
        """Offer language setup in at most one window at a time."""
        manager = self._manager
        return (
            manager.offer_set_up
            and not manager.stored.set_up
            and not any(w.set_up is not None for w in manager.windows.values())
        )

    def set_up_done(self, window: CaptionWindow, as_default: bool) -> None:
        """Using these choices as defaults also disables future setup prompts."""
        manager = self._manager
        if as_default:
            manager.stored.last = window.choices
            self.start_like_this(window, True)
            self.set_asks_set_up(False)
        manager.set_up_done.emit()

    def set_asks_set_up(self, on: bool) -> None:
        """Set whether newly opened windows ask their languages."""
        manager = self._manager
        manager.stored.set_up = not on
        for each in manager.windows.values():
            each.set_asks_set_up(manager.offer_set_up and on)
        manager._save.start()

    def start_like_this(self, window: CaptionWindow, on: bool) -> None:
        """Start new windows with `window`'s choices when `on` is True."""
        manager = self._manager
        manager.stored.start_like_this = on
        if on:
            manager.stored.last = window.choices
        for each in manager.windows.values():
            each._popovers.set_start_like_this(on)
        manager._save.start()

    def set_line_choices(self, choices: LineChoices) -> None:
        self._manager.line_choices = choices
        for window in self._manager.windows.values():
            window.set_line_choices(choices)
