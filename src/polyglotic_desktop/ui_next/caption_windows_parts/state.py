"""State-owning controller for visibility, look broadcasting, keep-on-top, modal dodging, and teardown."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.views.caption_window import (
    CaptionLook,
    Notice,
    slowed_now,
    stepped,
)
from polyglotic_desktop.ui_next.views.captions import CAPTION_TEXT_SIZES

if TYPE_CHECKING:
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QWidget

    from polyglotic_desktop.core.listening.hidden import Sight
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow

log = logging.getLogger("polyglotic_desktop.ui_next.caption_windows")


class CaptionState:
    """Owns sight/paused broadcast diffs and the sign-out, modal-dodge, and hidden-tick timers."""

    def __init__(
        self,
        manager: CaptionWindows,
        *,
        going: QTimer,
        dialog_open: QTimer,
        hidden_tick: QTimer,
        modal_open: Callable[[], bool],
    ) -> None:
        self._manager = manager
        self._modal_open = modal_open
        self.going = going
        self.going.timeout.connect(self.gone)
        self.dialog_open = dialog_open
        self.dialog_open.timeout.connect(self.step_aside)
        self.hidden_tick = hidden_tick
        self.hidden_tick.timeout.connect(self.tick)
        self.sights_said: dict[str, Sight] = {}
        self.paused_said: frozenset[SourceId] = frozenset()

    def open_bar_controls(self) -> None:
        """Open an unlocked window's controls, cycling windows on repeat."""
        windows = [
            w for w in self._manager._layout.ordered() if w.isVisible() and not w.locked
        ]
        if not windows:
            return
        for index, window in enumerate(windows):
            if window.keyboard_bar_open:
                window.close_settings()
                windows[(index + 1) % len(windows)].open_bar_controls()
                return
        next((w for w in windows if w.hovered), windows[0]).open_bar_controls()

    def under_the_mouse(self) -> list[QWidget]:
        """Top-most first widgets tracked by pointer_watch."""
        manager = self._manager
        found: list[QWidget] = []
        for window in manager.windows.values():
            found += [p for p in (window.popover, window.languages) if p is not None]
        joined = manager.joined_window
        if joined is not None and joined.popover is not None:
            found.append(joined.popover)
        if manager.card is not None:
            found.append(manager.card)
        if joined is not None:
            found.append(joined)
        found += [w for w in reversed(manager.windows.values()) if w.isWindow()]
        return found

    def keep_on_top(self) -> None:
        """Lift shown windows and lookup card above an always-on-top game without activation."""
        manager = self._manager
        if (
            not manager.look.on_top
            or manager.on_top is None
            or not manager.on_top.game_in_front()
        ):
            return
        with spans.span("caption_windows.keep_on_top"):
            shown: list[QWidget] = [
                window
                for window in (manager.joined_window, *manager.windows.values())
                if window is not None and window.isWindow() and window.isVisible()
            ]
            card = manager.card
            lifted = (
                [int(card.winId())] if card is not None and card.isVisible() else []
            )
            if shown or lifted:
                manager.on_top.put_on_top(
                    [int(window.winId()) for window in shown], lifted
                )

    def card_on_top(self) -> None:
        """Re-lift an open lookup card above caption windows without activating it."""
        manager = self._manager
        if not manager.look.on_top:
            return
        card = manager.card
        if manager.on_top is not None and card is not None and card.isVisible():
            manager.on_top.put_on_top([], [int(card.winId())])

    def apply_on_top(self, on_top: bool) -> None:
        """Apply always-on-top vs regular-window mode to every caption surface."""
        manager = self._manager
        open_popovers: list[QWidget] = []
        for window in manager.windows.values():
            open_popovers.extend(
                p
                for p in (window.popover, window.languages)
                if p is not None and p.isVisible()
            )
            window.set_always_on_top(on_top)
        if manager.joined_window is not None:
            if (
                manager.joined_window.popover is not None
                and manager.joined_window.popover.isVisible()
            ):
                open_popovers.append(manager.joined_window.popover)
            manager.joined_window.set_always_on_top(on_top)
        for window in manager.windows.values():
            for popover in (window.popover, window.languages):
                if popover is not None:
                    popover.set_always_on_top(on_top)
        if (
            manager.joined_window is not None
            and manager.joined_window.popover is not None
        ):
            manager.joined_window.popover.set_always_on_top(on_top)
        if manager.card is not None:
            manager.card.set_always_on_top(on_top)
        for open_popover in open_popovers:
            if not open_popover.isVisible():
                open_popover.show()
            if getattr(open_popover, "takes_the_keyboard", False):
                open_popover.raise_()
                open_popover.activateWindow()
        if not on_top:
            if manager.on_top is not None:
                surfaces: list[QWidget] = [
                    w
                    for w in (manager.joined_window, *manager.windows.values())
                    if w is not None and w.isWindow() and w.isVisible()
                ]
                if manager.card is not None and manager.card.isVisible():
                    surfaces.append(manager.card)
                surfaces.extend(p for p in open_popovers if p.isVisible())
                if surfaces:
                    manager.on_top.set_normal_level([int(w.winId()) for w in surfaces])
        else:
            self.keep_on_top()
            self.card_on_top()

    def set_look(self, look: CaptionLook) -> None:
        manager = self._manager
        if (
            look == manager.look
            and manager.show_on_speech == look.show_on_speech
            and manager.sights.limit == look.pause_hidden_after
            and (
                manager.card is None
                or manager.card.model.japanese_reading == look.japanese_reading
            )
            and all(
                window.look == replace(look, opacity=window.choices.opacity)
                for window in manager.windows.values()
            )
        ):
            return
        recolour = look.background != manager.look.background or any(
            window.look.background != look.background
            for window in manager.windows.values()
        )
        apply_opacity = look.opacity != manager.look.opacity or (
            look.panel == manager.look.panel == "dark"
            and (
                recolour
                or look.original != manager.look.original
                or look.translation != manager.look.translation
            )
        )
        on_top_changed = look.on_top != manager.look.on_top
        manager.look = look
        if manager.card is not None:
            manager.card.model.japanese_reading = look.japanese_reading
        manager.show_on_speech = look.show_on_speech
        if look.pause_hidden_after != manager.sights.limit:
            manager.sights.limit = look.pause_hidden_after
            self.tick()
        for window in manager.windows.values():
            if apply_opacity and window.choices.opacity != look.opacity:
                window.choices = replace(window.choices, opacity=look.opacity)
                window.set_look(look)
                manager._layout.changed(window)
            else:
                window.set_look(replace(look, opacity=window.choices.opacity))
        if on_top_changed:
            self.apply_on_top(look.on_top)
        manager.look_changed.emit()
        if manager.joined_window is not None:
            manager.joined_window.refresh_settings()
            if recolour:
                manager.joined_window.restyle()

    def set_connection(self, notice: Notice | None, retry_in: float | None) -> None:
        manager = self._manager
        manager.connection = (notice, retry_in)
        for window in manager.windows.values():
            window.set_connection(notice, retry_in)
        if notice is Notice.NOT_SIGNED_IN:
            if not (manager.signed_out or self.going.isActive()):
                self.going.start()
            return
        self.going.stop()
        if manager.signed_out:
            manager.signed_out = False
            self.show_or_hide()
            for window in manager.windows.values():
                window.introduce()

    def gone(self) -> None:
        self._manager.signed_out = True
        self.show_or_hide()

    def set_busy(self, busy: bool) -> None:
        """Show the brief busy notice when live updates begin slowing."""
        manager = self._manager
        if slowed_now(manager.busy, busy):
            from polyglotic_desktop.ui_next.caption_window import notice_text

            manager.show_notice(notice_text(Notice.BUSY, None))
        manager.busy = busy

    def show_kept_notice(self, open_settings: Callable[[], None]) -> bool:
        """Show the notice once per top-level caption window and accept one answer."""
        manager = self._manager
        targets: list[CaptionWindow | JoinedWindow] = []
        if manager.joined_window is not None and manager.joined_window.isVisible():
            targets.append(manager.joined_window)
        targets.extend(
            window
            for window in manager.windows.values()
            if window.host is None and window.isVisible()
        )

        def choose(change: bool) -> None:
            for target in targets:
                target.dismiss_kept_notice()
            if change:
                open_settings()

        for target in targets:
            target.show_kept_notice(choose)
        return bool(targets)

    def step_text(self, steps: int) -> None:
        """Scale every window's active language text by `steps`."""
        manager = self._manager
        for window in manager.windows.values():
            codes = window.size_languages()
            if codes:
                code = codes[0]
                size = window.choices.language_sizes.get(code, 1.0)
                manager._layout.set_language_size(
                    window, str(code), stepped(size, steps, CAPTION_TEXT_SIZES)
                )

    def set_locked(self, locked: bool) -> None:
        manager = self._manager
        at_length = locked and not manager.locked and manager.tell_how_to_unlock
        manager.locked = locked
        if locked and manager.card is not None:
            manager.card.close_card()
        for window in manager.windows.values():
            window.set_locked(locked, at_length)
        if at_length:
            manager.tell_how_to_unlock = False
            manager.unlock_told.emit()
        if manager.joined_window is not None:
            manager.joined_window.set_locked(locked)

    def set_hidden(self, hidden: bool) -> None:
        """Toggle hidden state (Ctrl+Alt+H) and update per-window pause timers."""
        manager = self._manager
        manager.hidden = hidden
        now = manager.clock()
        for key, window in manager.windows.items():
            if hidden:
                manager.sights.hide(key, now)
            elif manager.sights.show(key):
                log.info("caption window %d shown: listening again", window.index)
        if hidden and manager.windows:
            self.hidden_tick.start()
        self.show_or_hide()
        self.say_sights()

    def tick(self) -> None:
        """Pause windows hidden past the limit and stop ticking once none are hidden."""
        manager = self._manager
        now = manager.clock()
        for key, read in manager.windows.items():
            if manager.reading(key) and manager.sights.read(key, now):
                log.info(
                    "caption window %d listening again: its transcript is open",
                    read.index,
                )
        for key in manager.sights.tick(now):
            window = manager.windows.get(key)
            index = window.index if window is not None else -1
            log.info(
                "caption window %d paused: hidden %s min", index, manager.sights.limit
            )
        if not manager.sights.any_hidden:
            self.hidden_tick.stop()
        self.say_sights()

    def say_sights(self) -> None:
        """Emit `paused_changed` and `sight_changed` only when either changed."""
        manager = self._manager
        paused = self.paused_sources()
        if paused != self.paused_said:
            self.paused_said = paused
            manager.paused_changed.emit()
        now = manager.clock()
        sights = {key: manager.sights.sight(key, now) for key in manager.windows}
        if sights != self.sights_said:
            self.sights_said = sights
            manager.sight_changed.emit()

    def paused_sources(self) -> frozenset[SourceId]:
        """Sources paused due to hidden windows (mic once all mic windows pause)."""
        manager = self._manager
        paused = manager.sights.paused()
        found = {w.source for key, w in manager.windows.items() if key in paused}
        showing = [key for key, w in manager.windows.items() if w.choices.show_mic]
        if manager.mic is not None and showing and all(k in paused for k in showing):
            found.add(manager.mic)
        return frozenset(found)

    def sight(self, key: str) -> tuple[Sight, int | None]:
        """Return `key`'s sight state and minutes hidden if paused."""
        manager = self._manager
        return (
            manager.sights.sight(key, manager.clock()),
            manager.sights.paused().get(key),
        )

    def step_aside(self) -> None:
        """Temporarily hide caption windows while an app modal dialog is open."""
        manager = self._manager
        aside = self._modal_open()
        if aside:
            self.dialog_open.start()
        else:
            self.dialog_open.stop()
        if aside == manager.aside:
            return
        before = manager.out_of_sight
        manager.aside = aside
        if manager.out_of_sight != before:
            self.show_or_hide()

    def show_or_hide(self) -> None:
        manager = self._manager
        gone = manager.out_of_sight
        why = (
            "hidden (Ctrl+Alt+H)"
            if manager.hidden
            else "signed out"
            if manager.signed_out
            else "out of the way of a dialog"
        )
        log.info("caption windows %s", why if gone else "shown again")
        if gone and manager.card is not None:
            manager.card.close_card()
        for window in manager.windows.values():
            if window.host is None:
                window.setVisible(not gone)
        if manager.joined_window is not None:
            manager.joined_window.setVisible(not gone)
        manager._hints.sync_mic_levels()
        self.card_on_top()

    def close_all(self) -> None:
        manager = self._manager
        manager._layout.finish_session_end()
        for timer in (self.going, self.dialog_open, self.hidden_tick):
            timer.stop()
        manager._hints.mic_levels.stop()
        if manager.pointer_watch is not None:
            manager.pointer_watch.stop()
        if manager.card is not None:
            manager.card.close_card()
        if manager._save.isActive():
            manager.save_now()
        manager._layout.order.clear()
        closing = list(manager.windows.items())
        manager.windows.clear()
        for key, window in closing:
            manager._layout.close_window(key, window)
        manager._layout.close_joined()
        manager._save.stop()
