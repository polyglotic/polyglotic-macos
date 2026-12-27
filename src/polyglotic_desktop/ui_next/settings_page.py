"""Settings groups, their search, and the caption window's ways into them."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, Qt, QTimer, Signal
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QWidget

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.listening.dictation_keys import (
    DEFAULT_KEY,
    DictationKey,
    refusal,
)
from polyglotic_desktop.core.listening.hotkeys import (
    DICTATE,
    HotkeyScope,
    default_scope,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.kit.controls import Card, Segmented
from polyglotic_desktop.ui_next.kit.dictation_key import key_words, refusal_words
from polyglotic_desktop.ui_next.kit.form import (
    Lazy,
    SheetParts,
    choose_data,
    column,
    follow,
    named,
    say,
)
from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys, bind_window_keys
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel, WordLinksPanel
from polyglotic_desktop.ui_next.settings_accordion import (
    AccordionSection,
    NestedCollapsible,
)
from polyglotic_desktop.ui_next.settings_finder import SettingsFinder, search_words
from polyglotic_desktop.ui_next.settings_groups import (
    MandarinScriptCard,
    SessionsExtras,
    SoundLinkCard,
)
from polyglotic_desktop.ui_next.settings_parts import page_nav, page_rows
from polyglotic_desktop.ui_next.settings_parts.page_nav import (
    _GROUP_ICONS,
    _GROUP_ROWS,
    ARRIVED_LIT_SEC,
    DETAILS,
    GROUPS,
    IN_ROWS,
    ROW_ORDER,
    SETTINGS_GROUP_GAP,
)
from polyglotic_desktop.ui_next.settings_parts.page_rows import (
    CONTRAST_PAGE_STEP,
    KEEP_FOR,
    NoticesDialog,
    keep_for_note,
    keep_for_words,
)
from polyglotic_desktop.ui_next.sound_card import SoundCard
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadingsView,
    LanguagesView,
    LookView,
)
from polyglotic_desktop.ui_next.views.sound import SoundView

if TYPE_CHECKING:
    from PySide6.QtCore import QChildEvent
    from PySide6.QtGui import QAction, QShowEvent
    from PySide6.QtWidgets import QPushButton, QSlider, QToolButton

    from polyglotic_desktop.ui_next.audio_clips import ClipSettings
    from polyglotic_desktop.ui_next.explain import DescribedCombo, InfoButton
    from polyglotic_desktop.ui_next.hotkeys_card import HoldKeysCard, HotkeysCard
    from polyglotic_desktop.ui_next.kit.controls import SwitchRow
    from polyglotic_desktop.ui_next.kit.dictation_key import KeyBox

__all__ = [
    "ARRIVED_LIT_SEC",
    "CONTRAST_PAGE_STEP",
    "DETAILS",
    "GROUPS",
    "IN_ROWS",
    "KEEP_FOR",
    "ROW_ORDER",
    "SETTINGS_GROUP_GAP",
    "NoticesDialog",
    "SettingsPage",
    "keep_for_note",
    "keep_for_words",
    "search_words",
]


def _tr(text: str) -> str:
    return QApplication.translate("Settings", text)


class SettingsPage(Page):
    """Single-page accordion Settings with search."""

    if TYPE_CHECKING:
        start_at_sign_in: SwitchRow
        notices: QPushButton
        version: QLabel
        window_theme: Segmented
        caption_panel: Segmented
        caption_on_top: SwitchRow
        text_size: Segmented
        open_caption_settings: QPushButton
        caption_contrast: QSlider
        contrast_info: InfoButton
        language_label: DescribedCombo
        dictation_card: Card
        hotkeys_card: HotkeysCard
        hold_keys: HoldKeysCard
        dictation_on: SwitchRow
        dictation_key: KeyBox
        dictation_key_reset: QPushButton
        dictation_key_note: QLabel
        typing_not_allowed: QWidget
        typing_settings: QPushButton
        keep_for: DescribedCombo
        keep_info: InfoButton
        history_restart_note: QLabel
        history_storage: QWidget
        history_usage: QLabel
        delete_history: QPushButton
        history_delete_question: QWidget
        history_delete_text: QLabel
        history_delete_cancel: QPushButton
        history_delete_accept: QPushButton
        audio_clips: ClipSettings
        language_picker: DescribedCombo
        language_info: InfoButton
        language_later: QLabel
        language_restart: QPushButton
        language_defer: QPushButton
        language_draft: QLabel
        language_draft_info: InfoButton
        language_wrong: QToolButton
        _landing: QWidget | None
        _lit: QWidget | None
        _key_taken_shown: bool
        _history_usage: Callable[[], tuple[int, int, bool]] | None
        _history_deleting: bool

    window_theme_chosen = Signal(str)
    caption_on_top_chosen = Signal(bool)
    text_size_chosen = Signal(str)
    open_caption_settings_wanted = Signal()
    start_at_sign_in_chosen = Signal(bool)
    interface_language_chosen = Signal(str)
    language_restart_wanted = Signal()
    translation_feedback_wanted = Signal()
    keep_for_chosen = Signal(object)
    side_panel_tab_chosen = Signal(str)
    caption_timestamp_mode_chosen = Signal(str)
    open_transcript_on_close_chosen = Signal(bool)
    language_link_limit_chosen = Signal(str, object)
    delete_history_confirmed = Signal()
    history_delete_finished = Signal(bool)
    dictation_changes = Signal(dict)
    dictation_key_wanted = Signal(str)
    dictation_key_listening = Signal(bool)
    hotkey_wanted = Signal(str, str)
    hotkey_scope_wanted = Signal(str, str)
    hotkeys_reset = Signal()
    hotkey_listening = Signal(bool)
    typing_settings_wanted = Signal()

    def __init__(
        self,
        languages: Sequence[tuple[str, str]] = (),
        *,
        look: LookView,
        japanese_readings: JapaneseReadingsView | None = None,
        session_languages: LanguagesView | None = None,
        work_with_us: QAction | None = None,
        local_keys: LocalKeys | None = None,
        sound: SoundView | None = None,
    ) -> None:
        super().__init__("")
        self._look, self._work_with_us = look, work_with_us
        self._japanese_readings = japanese_readings
        self._sound_view = sound
        self.typing_allowed: Callable[[], bool] | None = None
        self._notices: str | None = None
        self._running_language = self._system_language = self._current = ""
        self._landing = self._lit = None
        self._unlight = QTimer(self)
        self._unlight.setSingleShot(True)
        self._unlight.timeout.connect(lambda: page_nav.light(self, None))
        self._group_names = {
            "languages": _tr("Languages"),
            "look": _tr("Appearance"),
            "words": _tr("Words in captions"),
            "sessions": _tr("Sessions & Recording"),
            "keys": _tr("Shortcuts & Dictation"),
        }
        self._local_keys = local_keys or LocalKeys()
        self._finder = SettingsFinder(
            self, partial(page_nav.index_settings, self), local_keys=self._local_keys
        )
        self._finder.searching.connect(self._on_searching)
        self._finder.focus_wanted.connect(partial(page_nav.focus_search, self))
        self._finder.browse_more.connect(self.show_rows)
        bind_window_keys(self, self._local_keys, {WindowAction.BACK: self._go_back})
        self._make_heading()
        self.rows_box = named(QWidget(), "settings.rows")
        self._sections: dict[str, AccordionSection] = {}
        self.rows: dict[str, Card] = {}
        self.word_links = WordLinksPanel(look, notes=True, collapsible=True)
        self.word_links.readings_wanted.connect(partial(self.show_section, "readings"))
        self.word_links.language_link_limit_chosen.connect(
            self.language_link_limit_chosen
        )
        self.reading: ReadingLinesPanel | None = None
        self._dictation_offered = True
        self._make_never_keep: Callable[[], QWidget] | None = None
        for w in (self.rows_box, self._finder):
            self.content.addWidget(w)
        self.content.addStretch(1)
        self._build_sections(languages, session_languages)
        self._parts = SheetParts(
            self,
            lambda: (
                self._heading,
                self._finder.search_box,
                *(s.header for s in self._sections.values()),
            ),
            [
                *(Lazy(s.body, s.is_expanded) for s in self._sections.values()),
                Lazy(self._finder, lambda: not self._finder.isHidden()),
            ],
        )
        for s in self._sections.values():
            s._on_expand = partial(self._parts.reveal, s.body)
        if session_languages is not None:
            follow(self, session_languages.subscribe, self._refresh_group_summaries)
        for sig in (
            self.window_theme.changed,
            self.text_size.changed,
            self.language_picker.currentTextChanged,
            self.keep_for.currentTextChanged,
            self.audio_clips.clipping_chosen,
            self.dictation_on.switch.toggled,
        ):
            sig.connect(self._refresh_group_summaries)
        follow(self, self._look.subscribe, self._refresh_group_summaries)
        page_nav.show_content(self)

    def _build_sections(
        self,
        languages: Sequence[tuple[str, str]],
        session_languages: LanguagesView | None,
    ) -> None:
        makers: dict[str, Callable[[], Card]] = {
            "app_language": partial(page_rows.app_language_row, self, languages),
            "light_dark": partial(page_rows.light_dark_row, self),
            "text_size": partial(page_rows.text_size_row, self),
            "caption_contrast": partial(page_rows.contrast_row, self),
            "language_label": partial(page_rows.language_label_row, self),
            "word_links": lambda: self.word_links,
            "keep_sessions": partial(page_rows.keep_sessions_row, self),
            "recording_mode": partial(page_rows.recording_row, self),
            "keyboard_shortcuts": partial(page_rows.keys_row, self),
        }
        self.mandarin_card = (
            MandarinScriptCard(session_languages) if session_languages else None
        )
        self.readings_sub = NestedCollapsible(
            "readings",
            _tr("Readings"),
            on_expand=partial(page_nav.ensure_reading, self),
        )
        self.sound_card = (
            SoundCard(self._sound_view) if self._sound_view is not None else None
        )
        self.listening_card = (
            self.sound_card
            if self.sound_card is not None
            else SoundLinkCard(
                partial(page_nav.go_elsewhere, self, "home", "speakers"),
                self.mandarin_card,
            )
        )
        layout = column(self.rows_box, spacing=SETTINGS_GROUP_GAP.value)
        for group in GROUPS:
            section = self._sections[group] = AccordionSection(
                group, self._group_names[group], _GROUP_ICONS[group]
            )
            section.header.clicked.connect(partial(page_nav.toggle_group, self, group))
            layout.addWidget(section)
            for key in _GROUP_ROWS[group]:
                card = self.rows[key] = makers[key]()
                assert card.title is not None
                named(card, f"settings.row.{key}", card.title.text(), settingsRow=True)
                card.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
                section.add_widget(card)
            if group == "languages":
                if self.mandarin_card is not None:
                    section.add_widget(self.mandarin_card)
                section.add_widget(self.readings_sub)
            elif group == "look":
                section.add_widget(page_rows.build_app_details(self))
            elif group == "sessions":
                extras = self.sessions_extras = SessionsExtras()
                extras.side_panel_tab_chosen.connect(self.side_panel_tab_chosen)
                extras.caption_timestamp_mode_chosen.connect(
                    self.caption_timestamp_mode_chosen
                )
                extras.open_transcript_on_close_chosen.connect(
                    self.open_transcript_on_close_chosen
                )
                extras.side_panel_tab.currentTextChanged.connect(
                    self._refresh_group_summaries
                )
                section.add_widget(extras)
                section.add_widget(self.listening_card)

    def use_sheet(self, sheet: str) -> None:
        self._parts.use(sheet)

    def childEvent(self, event: QChildEvent) -> None:
        super().childEvent(event)
        if (parts := getattr(self, "_parts", None)) is not None:
            parts.adopt(event)

    def _on_searching(self, searching: bool) -> None:
        if searching:
            self._parts.reveal(self._finder)
        page_nav.show_content(self, searching)

    @property
    def mandarin_script(self) -> Segmented | None:
        return self.mandarin_card.mandarin_script if self.mandarin_card else None

    def is_section_expanded(self, group: str) -> bool:
        section = self._sections.get(group)
        return section.is_expanded() if section is not None else False

    def expanded_section(self) -> str:
        return self._current

    def _refresh_group_summaries(self) -> None:
        page_nav.refresh_group_summaries(self)

    def _go_back(self) -> bool:
        if not self._current:
            return False
        self.show_rows()
        return True

    def show_rows(self) -> None:
        """Collapse all sections and return to the accordion overview."""
        page_nav.light(self, None)
        page_nav.open_group(self, "")

    def show_section(self, key: str) -> None:
        """Follow a search result or an existing way into Settings."""
        page_nav.show_section(self, key)

    def focus_reading(self, language: str) -> None:
        c = self.reading.control_for(language) if self.reading else None
        if c is not None:
            page_nav.land(self, c.parentWidget() or c)
            c.setFocus(Qt.FocusReason.OtherFocusReason)

    def _land_pending(self) -> None:
        if (row := self._landing) is not None:
            page_nav.land(self, row)

    def _make_heading(self) -> None:
        item = self.content.takeAt(0)
        assert item is not None
        title = item.widget()
        assert isinstance(title, QLabel)
        self._heading = title
        title.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        heading = QHBoxLayout()
        heading.addWidget(title, 1)
        heading.addWidget(self._finder.search_box, 1)
        self.content.addLayout(heading)

    def set_version(self, version: str, channel: str, store: bool = False) -> None:
        text = (
            _tr(
                "Version {version}, from the Microsoft Store, which keeps it up to "
                "date."
            )
            if store
            else _tr("Version {version} ({channel}).")
        )
        self.version.setText(text.format(version=version, channel=channel))
        self.version.show()

    def use_history_storage(self, usage: Callable[[], tuple[int, int, bool]]) -> None:
        self._history_usage = usage
        self.history_storage.show()
        self._refresh_history_storage()

    @staticmethod
    def _history_count(count: int) -> str:
        return QApplication.translate("Settings", "%n kept session(s)", None, count)

    def _refresh_history_storage(self) -> None:
        if self._history_usage is None or self._history_deleting:
            return
        count, size, pending = self._history_usage()
        self.history_usage.setText(
            _tr("{sessions} · {size} in the transcript database").format(
                sessions=self._history_count(count),
                size=QLocale().formattedDataSize(size),
            )
            if count
            else _tr("Nothing kept")
        )
        self.delete_history.setEnabled(count > 0 or pending)

    def _ask_delete_history(self) -> None:
        if self._history_usage is None:
            return
        self._refresh_history_storage()
        count = self._history_usage()[0]
        text = _tr(
            "Delete all History transcripts and their recordings? {sessions}. Saved words, sentences and their audio stay."
        ).format(sessions=self._history_count(count))
        self.history_delete_text.setText(text)
        self.history_delete_question.show()
        self.history_delete_cancel.setFocus()
        page_nav.land(self, self.history_delete_question)

    def _cancel_delete_history(self) -> None:
        self.history_delete_question.hide()
        self.delete_history.setFocus()

    def _confirm_delete_history(self) -> None:
        self.history_delete_question.hide()
        self._history_deleting = True
        self.delete_history.setEnabled(False)
        self.history_usage.setText(_tr("Deleting History…"))
        self.delete_history_confirmed.emit()

    def _finish_delete_history(self, success: bool) -> None:
        self._history_deleting = False
        self._refresh_history_storage()
        if not success:
            self.history_usage.setText(
                _tr("Could not finish deleting History. Try again.")
            )
            self.delete_history.setEnabled(True)

    def show_draft(self, draft: bool) -> None:
        for w in (self.language_draft, self.language_draft_info, self.language_wrong):
            w.setHidden(not draft)

    def show_running_language(self, running: str, system_language: str) -> None:
        self._running_language, self._system_language = running, system_language

    def _language_picked(self, index: int) -> None:
        code = str(self.language_picker.itemData(index) or "")
        effective = code or self._system_language
        changed = not self._running_language or effective != self._running_language
        for w in (self.language_later, self.language_restart, self.language_defer):
            w.setHidden(not changed)
        self.interface_language_chosen.emit(code)

    def _defer_language_restart(self) -> None:
        self.language_restart.hide()
        self.language_defer.hide()
        self.language_later.show()

    def show_interface_language(self, code: str) -> None:
        choose_data(self.language_picker, code)
        self._refresh_group_summaries()

    def show_window_theme(self, window_theme: str) -> None:
        self.window_theme.set_value(window_theme)
        self._refresh_group_summaries()

    def show_text_size(self, size: str) -> None:
        self.text_size.set_value(size)
        self._refresh_group_summaries()

    def show_keep_for(self, days: int) -> None:
        choice = next((c for c in KEEP_FOR if c.value == days), KeepFor.FOREVER)
        choose_data(self.keep_for, choice)
        self._refresh_group_summaries()

    def show_side_panel_tab(self, tab: str) -> None:
        self.sessions_extras.show_side_panel_tab(tab)

    def show_caption_timestamp_mode(self, mode: str) -> None:
        self.sessions_extras.show_caption_timestamp_mode(mode)

    def show_open_transcript_on_close(self, on: bool) -> None:
        self.sessions_extras.show_open_transcript_on_close(on)
        self._refresh_group_summaries()

    def show_language_link_limits(
        self, limits: Sequence[tuple[str, int | None]]
    ) -> None:
        self.word_links.show_language_limits(limits)

    def offer_start_at_sign_in(self, on: bool) -> None:
        self.start_at_sign_in.setHidden(False)
        self.start_at_sign_in.switch.set_quietly(on)

    def set_notices(self, text: str | None) -> None:
        self._notices = text
        self.notices.setHidden(not text)

    def _show_notices(self) -> None:
        if self._notices:
            NoticesDialog(self._notices, self).exec()

    def use_never_keep_editor(self, create: Callable[[], QWidget]) -> None:
        self._make_never_keep = create

    def showEvent(self, event: QShowEvent) -> None:
        self._refresh_history_storage()
        self.show_typing_permission()
        self._refresh_group_summaries()
        super().showEvent(event)
        if self._landing is not None:
            QTimer.singleShot(0, self, self._land_pending)

    def show_typing_permission(self) -> None:
        allowed = self.typing_allowed() if self.typing_allowed is not None else True
        self.typing_not_allowed.setHidden(allowed)

    def show_dictation(self, on: bool, key: str, taken: bool = False) -> None:
        self.dictation_on.switch.set_quietly(on)
        self._refresh_group_summaries()
        self.dictation_key.show_key(key)
        self.dictation_on.detail.setText(self._hold_words(key))
        self.dictation_key_reset.setEnabled(key != str(DEFAULT_KEY))
        if on and taken:
            self._dictation_note(
                _tr("Another program has {key}: choose another.").format(
                    key=key_words(key)
                )
            )
        elif self._key_taken_shown:
            self._dictation_note("")
        self._key_taken_shown = on and taken
        self.hold_keys.show_dictation(on, key)
        self.hotkeys_card.show_dictation(self._dictation_conflict_key())

    def dictation_key_not_taken(self, wanted: str) -> None:
        self._dictation_note(
            _tr("Another program has {key}: kept {kept}.").format(
                key=key_words(wanted), kept=key_words(self.dictation_key.key)
            )
        )

    def _dictation_key_pressed(self, pressed: str) -> None:
        key = DictationKey.parse(pressed) if pressed else None
        own = [k for n, k in self.hotkeys_card.keys.items() if k and n != DICTATE]
        refused = refusal(key, own, typing_in_app=True) if key else None
        if key is None or refused is not None:
            return self._dictation_note(refusal_words(refused))
        self._dictation_note("")
        if pressed != self.dictation_key.key:
            self.dictation_key_wanted.emit(pressed)

    def _dictation_note(self, text: str) -> None:
        say(self.dictation_key_note, text)

    @staticmethod
    def _hold_words(key: str) -> str:
        parsed = DictationKey.parse(key)
        if parsed is not None and default_scope(parsed) is HotkeyScope.APP:
            return _tr(
                "Hold {key} and speak in Polyglotic's windows. Let go to type."
            ).format(key=key_words(parsed))
        return _tr("Hold {key} and speak; let go, and it's typed.").format(
            key=key_words(key)
        )

    def offer_dictation(self, offered: bool) -> None:
        self._dictation_offered = offered
        self.dictation_card.setVisible(offered)
        self.hold_keys.setVisible(offered)
        self.hotkeys_card.show_dictation(self._dictation_conflict_key())

    def show_command(self, command: str) -> None:
        self.hotkeys_card.set_command(command)

    def show_hotkeys(
        self,
        keys: Mapping[str, str],
        taken: Collection[str],
        *,
        scopes: Mapping[str, str] | None = None,
        shared: Collection[str] = (),
        alternatives: Mapping[str, Sequence[str]] | None = None,
        unavailable: bool = False,
    ) -> None:
        self.hotkeys_card.show_keys(
            keys,
            taken,
            self._dictation_conflict_key(),
            scopes=scopes,
            shared=shared,
            alternatives=alternatives,
            unavailable=unavailable,
        )

    def _dictation_conflict_key(self) -> str | None:
        on = self._dictation_offered and self.dictation_on.switch.isChecked()
        return self.dictation_key.key if on else None
