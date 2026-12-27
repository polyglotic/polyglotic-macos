"""Settings and local caption key bindings for the main window."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.ui import interface_language
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import language_choices_changes
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.main_window import MainWindow as NextMainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage


class SettingsController:
    """Wire the Settings page and keep its controls in sync with the desktop."""

    def __init__(
        self,
        desktop: DesktopApp,
        windows: CaptionWindows,
        window: NextMainWindow,
        settings: SettingsPage,
    ) -> None:
        self.desktop, self.windows = desktop, windows
        self.window, self.settings = window, settings
        self._wire_local_keys()
        app = QApplication.instance()
        running = interface_language.in_use(app) if app else interface_language.ENGLISH
        system_language = interface_language.pick(
            None, interface_language.windows_languages()
        )
        self.settings.show_running_language(running, system_language)
        self.settings.show_draft(interface_language.is_draft(running))
        self.settings.translation_feedback_wanted.connect(
            lambda: desktop.feedback_wanted.emit("suggestion")
        )

    def follow(self, start_at_sign_in: Callable[[bool], None]) -> None:
        desktop = self.desktop
        self.settings.interface_language_chosen.connect(
            lambda code: desktop.settings.update(interface_language=code or None)
        )
        self.settings.window_theme_chosen.connect(
            lambda mode: desktop.settings.update(window_theme=mode)
        )
        self.settings.caption_on_top_chosen.connect(
            lambda on: desktop.settings.update(caption_on_top=bool(on))
        )
        self.settings.text_size_chosen.connect(
            lambda size: desktop.settings.update(interface_text_size=size)
        )
        self.settings.side_panel_tab_chosen.connect(
            lambda tab: desktop.settings.update(side_panel_tab=tab)
        )
        self.settings.caption_timestamp_mode_chosen.connect(
            lambda mode: desktop.settings.update(caption_timestamp_mode=mode)
        )
        self.settings.open_transcript_on_close_chosen.connect(
            lambda on: desktop.settings.update(open_transcript_on_close=on)
        )
        self.settings.language_link_limit_chosen.connect(self._set_language_link_limit)
        self.settings.start_at_sign_in_chosen.connect(start_at_sign_in)
        self.desktop.start_at_sign_in_chosen.connect(start_at_sign_in)
        self._link_limits_shown: tuple[tuple[str, int | None], ...] | None = None
        self._show_theme()
        desktop.settings.changed.connect(self._show_theme)
        # the app's text size: `main` applied it at start; a change, at once
        self._text_size = desktop.settings.value.interface_text_size
        desktop.settings.changed.connect(self._follow_text_size)

    def _wire_local_keys(self) -> None:
        settings = self.desktop.settings
        card = self.settings.hotkeys_card
        shown: tuple[dict[str, str], dict[str, str], bool] | None = None

        def follow() -> None:
            nonlocal shown
            value = settings.value
            current = value.window_keys, value.line_keys, value.line_keys_on
            if current != shown:
                shown = current
                self.windows.local_keys.follow(*current)
                for window in self.windows.windows.values():
                    window.sync_line_shortcuts()
                card.show_local_keys(*current)

        card.window_key_wanted.connect(
            lambda name, key: settings.update(
                window_keys={**settings.value.window_keys, name: key}
            )
        )
        card.line_key_wanted.connect(
            lambda name, key: settings.update(
                line_keys={**settings.value.line_keys, name: key}
            )
        )
        card.line_keys_on_wanted.connect(lambda on: settings.update(line_keys_on=on))
        card.reset_wanted.connect(
            lambda: settings.update(
                hotkeys={},
                hotkey_scopes={},
                window_keys={},
                line_keys={},
                line_keys_on=True,
            )
        )
        connection = settings.changed.connect(follow)
        card.destroyed.connect(lambda: QObject.disconnect(connection))
        follow()

    def _follow_text_size(self) -> None:
        """The app's text size changed (Settings > App): every window at it
        now - the main window restyles and says so (`text_size_changed`:
        `interface` restyles the others). Only a change: what the settings
        had at start, `main` applied before the first window."""
        size = self.desktop.settings.value.interface_text_size
        if size != self._text_size:
            self._text_size = size
            self.window.set_app_text_size(size)

    def _show_theme(self) -> None:
        value = self.desktop.settings.value
        self.settings.show_window_theme(value.window_theme)
        self.settings.show_text_size(value.interface_text_size)
        self.settings.show_interface_language(value.interface_language or "")
        self.settings.show_keep_for(value.history_keep_for)
        self.settings.show_side_panel_tab(value.side_panel_tab)
        self.settings.show_caption_timestamp_mode(value.caption_timestamp_mode)
        self.settings.show_open_transcript_on_close(value.open_transcript_on_close)
        self._show_link_limits()

    def _show_link_limits(self) -> None:
        value = self.desktop.settings.value
        limits = tuple(
            (code, value.choices_for(code).links_from)
            for code in value.learning_languages.all
        )
        if limits != self._link_limits_shown:
            self._link_limits_shown = limits
            self.settings.show_language_link_limits(limits)

    def _set_language_link_limit(self, code: str, limit: object) -> None:
        links_from = (
            limit
            if isinstance(limit, int) and not isinstance(limit, bool) and limit >= 0
            else None
        )
        value = self.desktop.settings.value
        choices = replace(value.choices_for(code), links_from=links_from)
        self.desktop.settings.update(**language_choices_changes(value, code, choices))
