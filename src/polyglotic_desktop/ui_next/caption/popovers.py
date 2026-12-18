"""Lazy caption settings, language choices and first-window setup."""

from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import SignalInstance
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.shared.open_beta import UsageMeter
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.caption.widgets import _CaptionAction
from polyglotic_desktop.ui_next.caption_set_up import CaptionSetUp
from polyglotic_desktop.ui_next.settings_popover import (
    COLUMN_ROWS,
    KEYBOARD_BAR_ROWS,
    LANGUAGE_ROWS,
    ROWS,
    SettingsPopover,
)
from polyglotic_desktop.ui_next.views.app_choices import AppChoice
from polyglotic_desktop.ui_next.views.caption_window import (
    CaptionLook,
    LineChoices,
    WindowChoices,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption.band import Band
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


class _Window(Protocol):
    controls: dict[str, _CaptionAction]
    choices: WindowChoices
    look: CaptionLook
    line_choices: LineChoices
    host: "JoinedWindow | None"
    music_player: bool
    reporting: bool
    hovered: bool
    locked: bool
    app_choices: Callable[[], list[AppChoice]]
    _band: "Band"

    @property
    def set_up_done(self) -> SignalInstance: ...
    def isVisible(self) -> bool: ...
    def _wake(self) -> None: ...
    def finish_set_up(self) -> None: ...
    def _refresh_line_layout(self) -> None: ...


class Popovers:
    def __init__(
        self,
        window: _Window,
        make_popover: Callable[[tuple[str, ...]], SettingsPopover],
        make_setup: Callable[[], CaptionSetUp],
    ) -> None:
        self.window = window
        self._make_popover = make_popover
        self._make_setup = make_setup
        self.popover: SettingsPopover | None = None
        self.languages: SettingsPopover | None = None
        self.bar_controls: SettingsPopover | None = None
        self.set_up: CaptionSetUp | None = None

    def changing_host(self) -> None:
        self.reset_popover()  # Joined columns have different rows.
        if self.set_up is not None:
            self.set_up.hide()

    def refresh(self) -> None:
        """Refresh each open popover with the current choices."""
        for each in (*self._strip_popovers(), self.set_up):
            if each is not None and each.isVisible():
                each.refresh()

    def show_links(self) -> None:
        """Disable links when the original text is hidden."""
        links = self.window.controls["links"]
        links.setChecked(self.window.look.word_links is not WordLinks.OFF)
        links.setEnabled(self.window.look.show_original)
        links.setToolTip(
            _tr("Word links")
            if self.window.look.show_original
            else _tr(
                "Word links need what was said: turn on “Show the original above "
                "the translation” in Settings"
            )
        )

    def set_reporting(self, on: bool) -> None:
        """Show the report action when available."""
        if on != self.window.reporting:
            self.window.reporting = on
            self.window._band.fit()
            if self.window.host is not None:
                self.window.host.strips_changed()

    @property
    def settings_open(self) -> bool:
        """Its settings popover or its languages' is open."""
        return any(
            each is not None and each.isVisible() for each in self._strip_popovers()
        )

    def _strip_popovers(self) -> tuple[SettingsPopover | None, ...]:
        return (self.popover, self.bar_controls, self.languages)

    @property
    def keyboard_bar_open(self) -> bool:
        return any(
            each is not None and each.keyboard and each.isVisible()
            for each in self._strip_popovers()
        )

    def toggle_settings(self, *, keyboard: bool = False) -> None:
        """The settings popover, beside the settings button - or closed."""
        if self.popover is not None and self.popover.isVisible():
            self.close_settings()
            return
        self.close_settings()
        if self.window.locked or not self.window.isVisible():
            return
        with spans.span("caption_window.settings"):
            if self.popover is None:
                rows = COLUMN_ROWS if self.window.host is not None else ROWS
                self.popover = self._make_popover(rows)
            self.popover.open_beside(
                self.window._band.settings_anchor(), keyboard=keyboard
            )

    def open_bar_controls(self) -> None:
        """Open the bar controls popover from the explicit keyboard shortcut."""
        if self.window.locked or not self.window.isVisible():
            return
        self.close_settings()
        self.window._band.show(True)
        if self.bar_controls is None:
            self.bar_controls = self._make_popover(KEYBOARD_BAR_ROWS)
        self.bar_controls.open_beside(
            self.window._band.settings_anchor(), keyboard=True
        )
        if not self.window.hovered:
            self.window._band._band_out.start()

    def pick_app(self) -> None:
        """Open the app choices from the source label."""
        if not self.window.app_choices():
            return
        if not self.settings_open:
            self.toggle_settings()
        popover = self.popover
        if popover is not None and popover.isVisible() and popover.apps.isHidden():
            popover._toggle_apps()

    def close_settings(self) -> None:
        for each in self._strip_popovers():
            if each is not None:
                each.close()

    def reset_popover(self) -> None:
        """Close and drop the cached settings popover so it rebuilds on next open."""
        self.close_settings()
        if self.popover is not None:
            self.popover.deleteLater()
            self.popover = None

    def toggle_languages(self, *, keyboard: bool = False) -> None:
        """Open or close the language choices beside the chip."""
        if self.languages is not None and self.languages.isVisible():
            self.close_settings()
            self.window._band.fit()
            return
        self.close_settings()
        if self.window.locked or not self.window.isVisible():
            return
        if self.languages is None:
            self.languages = self._make_popover(LANGUAGE_ROWS)
            self.languages.setObjectName("caption_window.languages")
        self.languages.open_beside(
            self.window._band.chip_anchor(self.window._band.chip), keyboard=keyboard
        )
        self.window._band.fit()  # its arrow turned up

    def set_usage(self, meter: UsageMeter | None) -> None:
        """Only a capped plan needs space for the usage ring."""
        shown = not self.window._band.usage_ring.isHidden()
        self.window._band.usage_ring.show_meter(meter)
        if shown != (meter is not None):
            self.window._band.fit()  # the ring takes room the labels had, or gives it back

    def set_mic_level(self, level: float | None) -> None:
        """Live mic meter on the bar's own-speech switch while it is on."""
        self.window._band.mic_button.show_level(
            level if self.window.choices.show_mic else None
        )

    def set_line_choices(self, choices: LineChoices) -> None:
        """Its long lines and Video's lines shown, as chosen (`main`'s, by
        way of `CaptionWindows`)."""
        if choices == self.window.line_choices:
            return
        overflow_changed = choices.long_lines is not self.window.line_choices.long_lines
        self.window.line_choices = choices
        if overflow_changed:  # laid out again
            self.window._refresh_line_layout()
        self.refresh()

    def ask_set_up(self) -> None:
        """Its three language choices asked in it (`caption_set_up`):
        shown now if it is, else when it shows."""
        if self.set_up is None:
            self.set_up = self._make_setup()
            self.set_up.done.connect(self.window.finish_set_up)
        self.show_set_up()

    def show_set_up(self) -> None:
        """Keep asking over the visible, unlocked window even when it joins a host."""
        if self.set_up is None:
            return
        if self.window.isVisible() and not self.window.locked:
            self.set_up.open_over()
        else:
            self.set_up.hide()

    def set_up_heard(self) -> None:
        """A caption came: captions start, the set-up goes - unless the
        learner is at it (the next caption after, then)."""
        if self.set_up is not None and not self.set_up.busy():
            self.finish_set_up()

    def finish_set_up(self) -> None:
        """Publish whether to use these choices for new windows."""
        set_up, self.set_up = self.set_up, None
        if set_up is None:
            return
        as_default = set_up.as_default.isChecked()
        set_up.close()
        set_up.deleteLater()
        self.window.set_up_done.emit(as_default)
        self.window._wake()

    def set_start_like_this(self, on: bool) -> None:
        """Whether new windows start like the last one, the spoken language
        too (the session's: `CaptionWindows`)."""
        self.window.controls["start_like_this"].setChecked(on)

    def set_lyrics(self, on: bool) -> None:
        """Whether music players are heard in songs mode (the learner's
        Lyrics setting, from `CaptionWindows`; decision 0287)."""
        self.window.controls["lyrics"].setChecked(on)

    @property
    def offers_lyrics(self) -> bool:
        """Offer lyrics for music players using automatic language detection."""
        return self.window.music_player and self.window.choices.spoken is None

    def set_asks_set_up(self, on: bool) -> None:
        """Whether to ask for languages when a window opens."""
        self.window.controls["ask_set_up"].setChecked(on)
