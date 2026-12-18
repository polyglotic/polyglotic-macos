"""Settings groups, their search, and the caption window's ways into them."""

from collections.abc import Callable, Collection, Mapping, Sequence
from functools import partial

import shiboken6
from PySide6.QtCore import QLocale, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.dictation_keys import (
    DEFAULT_KEY,
    DictationKey,
    refusal,
)
from polyglotic_desktop.core.listening.display import JapaneseReading, WordLinks
from polyglotic_desktop.core.listening.hotkeys import (
    DICTATE,
    HotkeyScope,
    default_scope,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.ui_next.audio_clips import ClipSettings
from polyglotic_desktop.ui_next.controls import (
    INSET,
    Card,
    Flow,
    Row,
    Segmented,
    SwitchRow,
    label,
)
from polyglotic_desktop.ui_next.dictation_key import KeyBox, key_words, refusal_words
from polyglotic_desktop.ui_next.explain import (
    DescribedCombo,
    InfoButton,
)
from polyglotic_desktop.ui_next.explain import (
    tip_control as _tip_control,
)
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.hotkeys_card import (
    HoldKeysCard,
    HotkeysCard,
)
from polyglotic_desktop.ui_next.line_actions import LocalKeys, bind_window_keys
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel, WordLinksPanel
from polyglotic_desktop.ui_next.settings_accordion import (
    AccordionSection,
    NestedCollapsible,
)
from polyglotic_desktop.ui_next.settings_finder import (
    SettingsFinder as _SettingsFinder,
)
from polyglotic_desktop.ui_next.settings_finder import (
    index_elsewhere,
    index_hotkeys,
    search_words,
)
from polyglotic_desktop.ui_next.settings_groups import (
    LanguageLabelCard,
    MandarinScriptCard,
    SessionsExtras,
    SoundLinkCard,
    focus_home_control,
    interface_language_note,
    language_label_summary,
)
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadingsView,
    LanguagesView,
    LookView,
)
from polyglotic_desktop.ui_next.views.tone import CONTRAST_RANGE

ROW_ORDER = (
    "app_language",
    "light_dark",
    "text_size",
    "caption_contrast",
    "language_label",
    "word_links",
    "keep_sessions",
    "recording_mode",
    "keyboard_shortcuts",
)
"""Stable row names used by settings links and capture tools."""
_GROUP_ROWS = {
    "languages": ("app_language",),
    "look": ("light_dark", "text_size", "caption_contrast", "language_label"),
    "words": ("word_links",),
    "sessions": ("keep_sessions", "recording_mode"),
    "keys": ("keyboard_shortcuts",),
}
IN_ROWS = {
    "app": "look",
    "appearance": "look",
    "hotkeys": "keyboard_shortcuts",
    "dictation": "keyboard_shortcuts",
    "shortcuts": "keyboard_shortcuts",
    "links": "word_links",
    "captions": "word_links",
    "learning": "word_links",
    "speech": "listening",
}
"""Ways in written for the old sections that a row now holds: `show_section`
lands on that row (the tray's hotkey conflict, dictation's "More
languages…")."""
DETAILS = frozenset({"readings"})
KEEP_FOR = (KeepFor.FOREVER, KeepFor.ASK, KeepFor.NEVER)
"""Keep sessions' choices, in History's order."""
CONTRAST_PAGE_STEP = tunable(
    "settings.contrast_page_step",
    10,
    "units",
    (1, 50),
    source="Caption contrast's page step: a tenth of each side of CONTRAST_RANGE",
)
SETTINGS_GROUP_GAP = tunable(
    "settings.group_gap_px",
    8,
    "px",
    (4, 40),
    source="Vertical spacing between top-level accordion sections in Settings",
)
_GROUP_ICONS = {
    "languages": Glyph.LANGUAGES,
    "look": Glyph.LOOK,
    "words": Glyph.WORDS,
    "sessions": Glyph.HISTORY,
    "keys": Glyph.KEYS,
}
GROUPS = tuple(_GROUP_ICONS)


def _tr(text: str) -> str:
    return QApplication.translate("Settings", text)


def _button(text: str, name: str) -> QPushButton:
    button = QPushButton(text)
    button.setObjectName(name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def _ghost(text: str, name: str) -> QToolButton:
    button = QToolButton()
    button.setObjectName(name)
    button.setText(text)
    button.setProperty("kind", "ghost")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    return button


def keep_for_words(choice: KeepFor) -> str:
    """Keep sessions' choice in History's own words (one wording, two places)."""
    words = {
        KeepFor.FOREVER: QApplication.translate("HistoryPage", "Until you delete them"),
        KeepFor.ASK: QApplication.translate("HistoryPage", "Ask before quitting"),
        KeepFor.DAYS_30: QApplication.translate("HistoryPage", "Change"),
        KeepFor.DAYS_7: QApplication.translate("HistoryPage", "Change"),
        KeepFor.NEVER: QApplication.translate("HistoryPage", "Don't keep"),
    }
    return words[choice]


def keep_for_note(choice: KeepFor) -> str:
    """Describe the selected retention period beside the open list."""
    notes = {
        KeepFor.FOREVER: _tr(
            "Nothing expires: every session, with its audio, stays in History "
            "until you delete it. This row shows the space they use."
        ),
        KeepFor.ASK: _tr(
            "Sessions and their audio are kept while Polyglotic runs. When you "
            "quit, you choose whether History keeps them."
        ),
        KeepFor.NEVER: _tr(
            "New sessions and their audio aren't kept unless you press Keep on "
            "one. You're asked about the ones already kept."
        ),
    }
    return notes.get(choice, "")


ARRIVED_LIT_SEC = tunable(
    "settings.arrived_row_lit",
    1.8,
    "seconds",
    (0.5, 10.0),
    source=(
        "2890 (PARITY row 64): the row a search result or a Change lands on "
        "is lit this long, as the mock's settingsView flash (1.8 s)"
    ),
)


class NoticesDialog(QDialog):
    """The third-party notices, read-only."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("NoticesDialog")
        self.setWindowTitle(_tr("Third-party notices"))
        self.resize(640, 520)
        column = QVBoxLayout(self)
        view = QPlainTextEdit(text)
        view.setObjectName("notices.text")
        view.setAccessibleName(_tr("Third-party notices"))
        view.setReadOnly(True)
        column.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        column.addWidget(buttons)


def _vbox(
    parent: QWidget | None = None,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int | None = None,
) -> QVBoxLayout:
    layout = QVBoxLayout(parent) if parent is not None else QVBoxLayout()
    layout.setContentsMargins(*margins)
    if spacing is not None:
        layout.setSpacing(spacing)
    return layout


def _combo_items(combo: QComboBox) -> str:
    return " ".join(combo.itemText(i) for i in range(combo.count()))


def _set_shown(widget: QWidget, visible: bool) -> None:
    """Change explicit visibility only when needed, avoiding eager layout polish."""
    if widget.isHidden() == visible:
        widget.setVisible(visible)


class SettingsPage(Page):
    """Single-page accordion Settings with search."""

    window_theme_chosen = Signal(str)
    """"system", "light" or "dark"."""
    text_size_chosen = Signal(str)
    """The app's own text size: a `style.APP_TEXT_SIZES` key ("larger")."""
    start_at_sign_in_chosen = Signal(bool)
    """Start at sign-in turned on or off: `main` writes
    it where the OS keeps it."""
    interface_language_chosen = Signal(str)
    """An interface language's code ("zh_CN"), or "": like Windows."""
    language_restart_wanted = Signal()
    """App language's Restart now: `main` quits and relaunches into the
    chosen interface language."""
    translation_feedback_wanted = Signal()
    """"Tell us what reads wrong", beside a machine draft's language
    (decision 0087): `main` opens the feedback form."""
    keep_for_chosen = Signal(object)
    """Keep sessions' choice (a `KeepFor`): `main` takes it as History's
    own choice does, its question before Don't keep included."""
    side_panel_tab_chosen = Signal(str)
    """Default tab when opening the caption side panel ("saved", "words", "transcript")."""
    open_transcript_on_close_chosen = Signal(bool)
    """Whether closing a caption window opens its session transcript."""
    language_link_limit_chosen = Signal(str, object)
    """Per-language word-link limit: `(language_code, int | None)`."""
    delete_history_confirmed = Signal()
    history_delete_finished = Signal(bool)
    dictation_changes = Signal(dict)
    """Dictation's settings the learner changed ({"dictation": True})."""
    dictation_key_wanted = Signal(str)
    """A key the learner pressed for dictation and nothing refuses, as
    `DictationKey` keeps it ("ctrl+alt+d"): `main` tries to take it, and
    keeps the one before if another program has it
    (`dictation_key_not_taken`)."""
    dictation_key_listening = Signal(bool)
    """The key box listens for a key: dictation's own key must let keys
    through meanwhile."""
    hotkey_wanted = Signal(str, str)
    """A hotkey's name and the key the learner gave it, as kept ("" for
    none): one nothing refuses (`HotkeysCard`)."""
    hotkey_scope_wanted = Signal(str, str)
    """A hotkey's name and its chosen scope ("app" or "everywhere")."""
    hotkeys_reset = Signal()
    """Reset all: every hotkey's key its default."""
    hotkey_listening = Signal(bool)
    """A hotkey's key box listens: the app's hotkeys and dictation's key
    must let keys through meanwhile."""
    typing_settings_wanted = Signal()
    """"Open System Settings" beside "isn't allowed to type": `main` opens
    the OS's settings where the learner gives it (a Mac's Accessibility)."""

    def __init__(
        self,
        languages: Sequence[tuple[str, str]] = (),
        *,
        look: LookView,
        japanese_readings: JapaneseReadingsView | None = None,
        session_languages: LanguagesView | None = None,
        work_with_us: QAction | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        """`languages`: each interface language's code and its own name
        ("简体中文"); `look`: the caption windows' look (`main`'s `Panels`),
        whose contrast, own-speech appearance, readings and links the page
        changes; `work_with_us`: "Help build Polyglotic", the invitation
        under Appearance."""
        # _show_content sets the title after _make_heading sets its focus policy.
        # Qt then initializes the same text layout before the title ever takes focus.
        super().__init__("")
        self._look = look
        self._work_with_us = work_with_us
        self._japanese_readings = japanese_readings
        self.typing_allowed: Callable[[], bool] | None = None
        """Whether the OS lets the app type, where it asks (a Mac's Accessibility:
        `main` sets it); None: it asks nothing, as Windows."""
        self._notices: str | None = None
        self._running_language = ""
        self._system_language = ""
        self._landing: QWidget | None = None
        """The row a way in lands on once the page shows (`_land`)."""
        self._lit: QWidget | None = None
        self._unlight = QTimer(self)
        self._unlight.setSingleShot(True)
        self._unlight.timeout.connect(lambda: self._light(None))
        self._current = ""
        self._group_names = {
            "languages": _tr("Languages"),
            "look": _tr("Appearance"),
            "words": _tr("Words in captions"),
            "sessions": _tr("Sessions & Recording"),
            "keys": _tr("Shortcuts & Dictation"),
        }
        self._local_keys = local_keys or LocalKeys()
        self._finder = _SettingsFinder(
            self, self._index_settings, local_keys=self._local_keys
        )
        self._finder.searching.connect(self._show_content)
        self._finder.focus_wanted.connect(self._focus_search)
        self._finder.browse_more.connect(self.show_rows)
        bind_window_keys(self, self._local_keys, {WindowAction.BACK: self._go_back})
        self._make_heading()
        self.rows_box = QWidget()
        self.rows_box.setObjectName("settings.rows")
        rows = _vbox(self.rows_box, spacing=SETTINGS_GROUP_GAP.value)
        self._sections: dict[str, AccordionSection] = {}
        self.rows: dict[str, Card] = {}
        """Each row, by its `ROW_ORDER` key (`settings.row.<key>`)."""
        self.content.addWidget(self.rows_box)
        self.content.addWidget(self._finder)
        self.word_links = WordLinksPanel(look, notes=True, collapsible=True)
        self.word_links.readings_wanted.connect(partial(self.show_section, "readings"))
        self.word_links.language_link_limit_chosen.connect(
            self.language_link_limit_chosen
        )
        self.reading: ReadingLinesPanel | None = None
        self._dictation_offered = True
        self._make_never_keep: Callable[[], QWidget] | None = None
        self.content.addStretch(1)
        makers: dict[str, Callable[[], Card]] = {
            "app_language": lambda: self._app_language_row(languages),
            "light_dark": self._light_dark_row,
            "text_size": self._text_size_row,
            "caption_contrast": self._contrast_row,
            "language_label": self._language_label_row,
            "word_links": lambda: self.word_links,
            "keep_sessions": self._keep_sessions_row,
            "recording_mode": self._recording_row,
            "keyboard_shortcuts": self._keys_row,
        }
        self._app_details = self._build_app_details()
        self.mandarin_card: MandarinScriptCard | None = (
            MandarinScriptCard(session_languages)
            if session_languages is not None
            else None
        )
        self.readings_sub = NestedCollapsible(
            "readings", _tr("Readings"), on_expand=self._ensure_reading
        )
        self.listening_card = SoundLinkCard(
            partial(self._go_elsewhere, "home", "speakers"), self.mandarin_card
        )
        for group in GROUPS:
            section = AccordionSection(
                group, self._group_names[group], _GROUP_ICONS[group]
            )
            section.header.clicked.connect(partial(self._toggle_group, group))
            self._sections[group] = section
            rows.addWidget(section)
            for key in _GROUP_ROWS[group]:
                card = makers[key]()
                card.setObjectName(f"settings.row.{key}")
                card.setProperty("settingsRow", True)
                card.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
                assert card.title is not None
                card.setAccessibleName(card.title.text())
                section.add_widget(card)
                self.rows[key] = card
            if group == "languages":
                if self.mandarin_card is not None:
                    section.add_widget(self.mandarin_card)
                section.add_widget(self.readings_sub)
            elif group == "look":
                section.add_widget(self._app_details)
            elif group == "sessions":
                self.sessions_extras = SessionsExtras()
                self.sessions_extras.side_panel_tab_chosen.connect(
                    self.side_panel_tab_chosen
                )
                self.sessions_extras.open_transcript_on_close_chosen.connect(
                    self.open_transcript_on_close_chosen
                )
                self.sessions_extras.side_panel_tab.currentTextChanged.connect(
                    self._refresh_group_summaries
                )
                section.add_widget(self.sessions_extras)
                section.add_widget(self.listening_card)
        if session_languages is not None:
            stop_lang = session_languages.subscribe(self._refresh_group_summaries)
            self.destroyed.connect(lambda *_: stop_lang())
        for sig in (
            self.window_theme.changed,
            self.text_size.changed,
            self.language_picker.currentTextChanged,
            self.keep_for.currentTextChanged,
            self.audio_clips.clipping_chosen,
            self.dictation_on.switch.toggled,
        ):
            sig.connect(self._refresh_group_summaries)
        stop = self._look.subscribe(self._refresh_group_summaries)
        self.destroyed.connect(lambda *_: stop())
        self._show_content()

    @property
    def mandarin_script(self) -> Segmented | None:
        return self.mandarin_card.mandarin_script if self.mandarin_card else None

    def is_section_expanded(self, group: str) -> bool:
        section = self._sections.get(group)
        return section.is_expanded() if section is not None else False

    def expanded_section(self) -> str:
        return self._current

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

    @staticmethod
    def _selected(control: Segmented) -> str:
        button = control.button_for(control.value())
        return button.text() if button is not None else ""

    def _contrast_words(self) -> str:
        """Caption contrast as a learner says it: the slider runs
        soft to crisp (`CONTRAST_RANGE`) round 0, the original look - so its
        middle is "Standard", never a bare "0"."""
        value = self.caption_contrast.value()
        if value < 0:
            return _tr("Softer contrast")
        if value > 0:
            return _tr("Crisper contrast")
        return _tr("Standard contrast")

    def _languages_summary(self) -> str:
        """App language, Chinese script and Readings state for the Languages header."""
        if self.language_picker.currentData():
            language = self.language_picker.currentText()  # its own name
        else:
            language = pc_or_mac(
                _tr("Language like this PC"), _tr("Language like this Mac")
            )
        parts = [language]
        if self.mandarin_card is not None:
            parts.append(
                _tr("Chinese: {script}").format(
                    script=self.mandarin_card.mandarin_words()
                )
            )
        parts.append(
            _tr("Readings on") if self._readings_active() else _tr("Readings off")
        )
        return " · ".join(parts)

    def _look_summary(self) -> str:
        """Theme, text size, contrast and language label, each named."""
        if self.window_theme.value() == "system":
            theme = pc_or_mac(_tr("Theme like this PC"), _tr("Theme like this Mac"))
        else:
            theme = self._selected(self.window_theme)  # "Light", "Dark"
        size = {
            "smaller": _tr("Smaller text"),
            "normal": _tr("Normal text"),
            "larger": _tr("Larger text"),
            "largest": _tr("Largest text"),
        }.get(str(self.text_size.value()), self._selected(self.text_size))
        return " · ".join(
            part
            for part in (
                theme,
                size,
                self._contrast_words(),
                language_label_summary(self._look.value.language_label),
            )
            if part
        )

    def _words_summary(self) -> str:
        look = self._look.value
        if (
            look.word_links is WordLinks.OFF
            or look.word_link_coverage is LinkChoice.OFF
        ):
            return _tr("Word links · Off")
        style_words = self._selected(self.word_links.word_links)
        if look.word_link_coverage is LinkChoice.PAST_KNOWN:
            return _tr("Word links · {value} · Beyond your level").format(
                value=style_words
            )
        return _tr("Word links · {value}").format(value=style_words)

    def _readings_active(self) -> bool:
        look = self._look.value
        return bool(look.reading_lines) or (
            look.japanese_reading is not JapaneseReading.OFF
        )

    def _refresh_group_summaries(self) -> None:
        if self._finder.field.text().strip():
            return
        values = {
            "languages": self._languages_summary(),
            "look": self._look_summary(),
            "words": self._words_summary(),
            "sessions": self.keep_for.currentText(),
            "keys": _tr("Dictation on")
            if self.dictation_on.switch.isChecked()
            else _tr("Dictation off"),
        }
        if self.audio_clips.recording_available:
            clipping = (
                _tr("Clipping on")
                if self.audio_clips.clipping.switch.isChecked()
                else _tr("Clipping off")
            )
            values["sessions"] += f" · {clipping}"
        for group, text in values.items():
            self._sections[group].set_summary(text)
        self.readings_sub.set_summary(
            _tr("Readings on") if self._readings_active() else _tr("Readings off")
        )

    def _index_settings(self) -> None:
        values: dict[str, Callable[[], str]] = {
            "app_language": self.language_picker.currentText,
            "light_dark": partial(self._selected, self.window_theme),
            "text_size": partial(self._selected, self.text_size),
            "caption_contrast": self._contrast_words,
            "language_label": self.language_label.currentText,
            "word_links": partial(self._selected, self.word_links.word_links),
            "keep_sessions": self.keep_for.currentText,
        }
        aliases = search_words()
        terms = {
            "app_language": _combo_items(self.language_picker),
            "language_label": _combo_items(self.language_label),
            "keep_sessions": _combo_items(self.keep_for),
            "recording_mode": self.audio_clips.manage.text(),
        }
        for key, words in aliases.items():
            terms[key] = f"{terms.get(key, '')} {words}".strip()
        terms["word_links"] += f" {_tr('New words')} {aliases['new_words']}"
        if self.audio_clips.recording_available:
            terms["recording_mode"] += f" {self.audio_clips.clipping.switch.text()}"
        add = self._finder.add
        for group, keys in _GROUP_ROWS.items():
            for key in keys:
                card = self.rows[key]
                add(
                    key,
                    card.accessibleName(),
                    self._group_names[group],
                    self.show_section,
                    available=card,
                    value=values.get(key),
                    terms=terms.get(key, ""),
                )
        add(
            "readings",
            _tr("Readings"),
            self._group_names["languages"],
            self.show_section,
            terms=terms["readings"],
        )
        # Return on "pace" must reach Home before matching "space" in Delete history or a shortcut.
        index_elsewhere(self._finder, aliases, self._go_elsewhere)
        for key, text, group, control in (
            (
                "start_at_sign_in",
                self.start_at_sign_in.switch.text(),
                "look",
                self.start_at_sign_in,
            ),
            ("notices", self.notices.text(), "look", self.notices),
            (
                "delete_history",
                self.delete_history.text(),
                "sessions",
                self.history_storage,
            ),
        ):
            add(
                key,
                text,
                self._group_names[group],
                self.show_section,
                available=control,
                terms=terms[key],
            )
        if self.mandarin_card is not None:
            add(
                "mandarin_script",
                _tr("Show Mandarin in"),
                self._group_names["languages"],
                self.show_section,
                available=self.mandarin_card.mandarin_script,
                value=self.mandarin_card.mandarin_words,
                terms=terms["mandarin_script"],
            )
        for key, title, group, value_fn in (
            ("link_limits", _tr("Per-language link limits"), "words", None),
            (
                "side_panel_tab",
                _tr("Side panel"),
                "sessions",
                self.sessions_extras.side_panel_tab.currentText,
            ),
            (
                "open_transcript_on_close",
                _tr("Open the transcript when a caption window closes"),
                "sessions",
                None,
            ),
            ("sessions_own_speech", _tr("Your own speech"), "sessions", None),
        ):
            add(
                key,
                title,
                self._group_names[group],
                self.show_section,
                value=value_fn,
                terms=terms[key],
            )
        index_hotkeys(
            self._finder,
            self._group_names["keys"],
            self.hotkeys_card,
            lambda: (
                self.dictation_key.text()
                if self.dictation_on.switch.isChecked()
                else _tr("Dictation off")
            ),
            self.show_section,
            aliases["keyboard_shortcuts"],
        )

    def _go_elsewhere(self, destination: str, key: str) -> None:
        window = self.window()
        if isinstance(window, MainWindow):
            self._finder.field.clear()
            window.go_to(destination)
            if destination == "home" and (home := window.pages.get("home")) is not None:
                focus_home_control(home, key)

    def _focus_search(self) -> None:
        self.verticalScrollBar().setValue(0)
        self._finder.field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self._finder.field.selectAll()

    def set_version(self, version: str, channel: str, store: bool = False) -> None:
        """This copy's version and update channel - or, for the Microsoft
        Store's copy, that the Store keeps it up to date (decision 0056)."""
        text = (
            _tr(
                "Version {version}, from the Microsoft Store, which keeps it up to "
                "date."
            )
            if store
            else _tr("Version {version} ({channel}).")
        )
        self.version.setText(text.format(version=version, channel=channel))
        self.version.setHidden(False)

    # -- the rows ------------------------------------------------------------------

    def _app_language_row(self, languages: Sequence[tuple[str, str]]) -> Card:
        card = Card(_tr("App language"))
        self._language_line(card, languages)
        return card

    def _build_app_details(self) -> Card:
        card = Card()
        card.setObjectName("settings.app_details")
        card.setProperty("settingsRow", True)
        details = card.column
        self.start_at_sign_in = SwitchRow(
            _tr("Start Polyglotic when you sign in to your computer"),
            "",
            "settings.start_at_sign_in",
        )
        self.start_at_sign_in.switch.toggled.connect(self.start_at_sign_in_chosen)
        self.start_at_sign_in.setHidden(True)
        details.addWidget(self.start_at_sign_in)
        self.notices = _button(_tr("Third-party notices"), "settings.notices")
        self.notices.setHidden(True)
        self.notices.clicked.connect(self._show_notices)
        about = QWidget()
        about.setObjectName("settings.about")
        about_line = Flow()
        about_line.setContentsMargins(INSET, 0, INSET, 0)
        about.setLayout(about_line)
        words = QWidget()
        copy = _vbox(words)
        copy.addWidget(label(_tr("About"), "Faint"))
        self.version = label("", "Dim", wrap=True)
        self.version.setObjectName("settings.version")
        self.version.setHidden(True)  # until `set_version`
        copy.addWidget(self.version)
        # with the version, not under the sign-in switch
        note = label(
            _tr("Captions and translations are made by machine and can be wrong."),
            "Dim",
            wrap=True,
        )
        note.setObjectName("settings.machine_note")
        copy.addWidget(note)
        about_line.addWidget(words)
        about_line.add_stretch()
        about_line.addWidget(self.notices)
        if self._work_with_us is not None:
            row = Flow(spacing=4)
            row.setContentsMargins(INSET, 0, INSET, 0)
            row.addWidget(label(_tr("Want to help build Polyglotic?"), "Faint"))
            tell_us = _ghost("", "settings.tell_us")
            tell_us.setDefaultAction(self._work_with_us)
            row.addWidget(tell_us)
            details.addLayout(row)
        details.addWidget(about)
        return card

    @staticmethod
    def _control_line(
        card: Card,
        control: QWidget,
        *,
        expand: bool = False,
        info: InfoButton | None = None,
    ) -> None:
        """Put a control beside its label, with wrapping at narrow widths,
        and `info`'s ⓘ just after the label."""
        assert card.title is not None
        card.column.removeWidget(card.title)
        line = Flow()
        line.setContentsMargins(INSET, 0, INSET, 0)
        line.addWidget(card.title)
        if info is not None:
            line.addWidget(info)
        if not expand:
            line.add_stretch()
        line.add_widget(control, stretch=int(expand))
        card.column.insertLayout(0, line)
        if card.subtitle is not None:
            card.subtitle.setContentsMargins(INSET, 0, INSET, 0)

    def _light_dark_row(self) -> Card:
        card = Card(_tr("Light or dark"), _tr("A few parts change at the next start."))
        self.window_theme = Segmented(
            [
                ("system", pc_or_mac(_tr("Like this PC"), _tr("Like this Mac"))),
                ("light", _tr("Light")),
                ("dark", _tr("Dark")),
            ]
        )
        self.window_theme.setObjectName("settings.window_theme")
        self.window_theme.setAccessibleName(_tr("Light or dark"))
        self.window_theme.changed.connect(
            lambda v: self.window_theme_chosen.emit(str(v))
        )
        self._control_line(card, self.window_theme)
        look = self._look
        self.caption_panel = Segmented(
            [
                ("dark", _tr("Dark")),
                ("light", _tr("Light")),
                ("app", _tr("Match the app")),
            ],
            look.value.panel,
        )
        self.caption_panel.setObjectName("settings.caption_panel")
        self.caption_panel.setAccessibleName(_tr("Caption windows"))
        self.caption_panel.changed.connect(lambda value: look.set_panel(str(value)))
        stop = look.subscribe(lambda: self.caption_panel.set_value(look.value.panel))
        self.destroyed.connect(lambda *_: stop())
        line = Flow()
        line.setContentsMargins(INSET, 0, INSET, 0)
        line.addWidget(label(_tr("Caption windows"), "CardTitle"))
        line.add_stretch()
        line.add_widget(self.caption_panel)
        card.add(line)
        hint = label(
            _tr("Every caption window's panel. Also in each window's settings."),
            "Dim",
            wrap=True,
        )
        hint.setContentsMargins(INSET, 0, INSET, 0)
        card.add(hint)
        return card

    def _text_size_row(self) -> Card:
        """The app's own text size: four steps, applied at once."""
        card = Card(
            _tr("App text size"),
            _tr(
                "Menus, buttons, this window and word cards. Captions keep "
                "their own size: A- and A+ on each caption window and "
                "transcript."
            ),
        )
        self.text_size = Segmented(
            [
                ("smaller", _tr("Smaller")),
                ("normal", _tr("Normal")),
                ("larger", _tr("Larger")),
                ("largest", _tr("Largest")),
            ],
            "normal",
        )
        self.text_size.setObjectName("settings.text_size")
        self.text_size.setAccessibleName(_tr("Text size"))
        self.text_size.changed.connect(lambda v: self.text_size_chosen.emit(str(v)))
        self._control_line(card, self.text_size)
        return card

    def _contrast_row(self) -> Card:
        """One slider, soft to crisp, on every caption window's look
        (`LookView.set_contrast`)."""
        card = Card(_tr("Caption contrast"))
        look = self._look
        self.caption_contrast = QSlider(Qt.Orientation.Horizontal)
        self.caption_contrast.setObjectName("settings.caption_contrast")
        self.caption_contrast.setAccessibleName(_tr("Caption contrast"))
        self.caption_contrast.setRange(*CONTRAST_RANGE)
        self.caption_contrast.setPageStep(CONTRAST_PAGE_STEP.value)
        self.caption_contrast.setValue(look.value.contrast)
        self.caption_contrast.valueChanged.connect(look.set_contrast)
        self.contrast_info = InfoButton(
            _tr(
                "Adjusts how strongly captions stand out, from {low} (softer) to "
                "{high} (crisper). Default: Standard ({default})."
            ).format(
                low=CONTRAST_RANGE[0],
                high=CONTRAST_RANGE[1],
                default=sum(CONTRAST_RANGE) // 2,
            ),
            "settings.contrast_info",
        )
        self._control_line(
            card, self.caption_contrast, expand=True, info=self.contrast_info
        )

        def follow() -> None:
            blocked = self.caption_contrast.blockSignals(True)
            self.caption_contrast.setValue(look.value.contrast)
            self.caption_contrast.blockSignals(blocked)

        stop = look.subscribe(follow)
        self.destroyed.connect(lambda *_: stop())
        return card

    def _language_label_row(self) -> Card:
        card = LanguageLabelCard(self._look)
        self.language_label = card.combo
        return card

    def _keys_row(self) -> Card:
        """Every key in one place (decision 0273): dictation
        on or off, its key and the OS's permission to type, the hotkeys, the held
        dictation key and the window keys."""
        card = Card(_tr("Keyboard shortcuts"))
        self.dictation_card = self._dictation()
        card.add(self.dictation_card)
        self.hotkeys_card = HotkeysCard()
        self.hotkeys_card.hotkey_wanted.connect(self.hotkey_wanted)
        self.hotkeys_card.hotkey_scope_wanted.connect(self.hotkey_scope_wanted)
        self.hotkeys_card.reset_wanted.connect(self.hotkeys_reset)
        self.hotkeys_card.listening.connect(self.hotkey_listening)
        card.add(self.hotkeys_card)
        self.hold_keys = HoldKeysCard()
        self.hold_keys.dictation_wanted.connect(
            lambda: self.ensureWidgetVisible(self.dictation_card)
        )
        card.add(self.hold_keys)
        return card

    def _dictation(self) -> Card:
        """Dictation: on or off and its key, pressed in a box that listens
        for it (decision 0081). A change goes out as
        `dictation_changes`; a key pressed, as `dictation_key_wanted`."""
        self._key_taken_shown = False
        card = Card(
            _tr("Dictation (preview)"),
            _tr(
                "Hold a key and speak; let go, and it's typed where your cursor "
                "is. While your own speech is captioned, dictation shows in that "
                "caption window too and uses its spoken language. Otherwise it "
                "listens only while you hold the key."
            ),
        )
        self.dictation_on = SwitchRow(
            _tr("Dictation"), self._hold_words(str(DEFAULT_KEY)), "settings.dictation"
        )
        self.dictation_on.switch.toggled.connect(
            lambda on: self.dictation_changes.emit({"dictation": on})
        )
        card.add(self.dictation_on)
        self.dictation_key = KeyBox(str(DEFAULT_KEY), "settings.dictation_key")
        self.dictation_key.pressed_key.connect(self._dictation_key_pressed)
        self.dictation_key.listening_changed.connect(self.dictation_key_listening)
        self.dictation_key_reset = _button(_tr("Reset"), "settings.dictation_key_reset")
        _tip_control(
            self.dictation_key_reset,
            _tr("Back to {key}").format(key=key_words(DEFAULT_KEY)),
        )
        self.dictation_key_reset.clicked.connect(
            lambda: self._dictation_key_pressed(str(DEFAULT_KEY))
        )
        key_row = QHBoxLayout()
        key_row.setContentsMargins(0, 0, 0, 0)
        key_row.setSpacing(8)
        key_row.addWidget(self.dictation_key, 1)
        key_row.addWidget(self.dictation_key_reset)
        key_box = QWidget()
        key_box.setLayout(key_row)
        card.add(
            Row(
                _tr("Key"),
                pc_or_mac(
                    _tr(
                        "Click, then press the key or combination you want to "
                        "hold: Right Ctrl, F9, Ctrl + Alt + D… While dictation is "
                        "on, the key you choose is Polyglotic's, alone or with "
                        "Ctrl, Alt or Win; Right Ctrl alone still works in other "
                        "programs."
                    ),
                    # a Mac's keys as its menus write them (key_words); the
                    # example is one macOS leaves free
                    _tr(
                        "Click, then press the key or combination you want to "
                        "hold: Right ⌘, F9, ⌃⌘E… While dictation is on, the key "
                        "you choose is Polyglotic's, alone or with ⌃, ⌥ or ⌘; "
                        "Right ⌘ alone still works in other apps."
                    ),
                ),
                key_box,
            )
        )
        self.dictation_key_note = label("", "Faint", wrap=True)
        self.dictation_key_note.setObjectName("settings.dictation_key_note")
        card.add(self.dictation_key_note)
        self.dictation_key_note.hide()  # after its parent: never a window of its own
        card.add(self._typing_permission())
        return card

    def _typing_permission(self) -> QWidget:
        """Explain missing typing permission and link to System Settings."""
        self.typing_not_allowed = QWidget()
        self.typing_not_allowed.setObjectName("settings.typing_not_allowed")
        rows = _vbox(self.typing_not_allowed, spacing=8)
        why = label(
            #: macOS System Settings' own names: keep them as the Mac shows them
            _tr(
                "Polyglotic isn't allowed to type into other apps, so nothing"
                " you say is typed. In System Settings, open Privacy & Security,"
                " then Accessibility, and turn on Polyglotic."
            ),
            "Faint",
            wrap=True,
        )
        rows.addWidget(why)
        self.typing_settings = _button(
            _tr("Open System Settings"), "settings.typing_settings"
        )
        self.typing_settings.clicked.connect(self.typing_settings_wanted)
        rows.addWidget(self.typing_settings, 0, Qt.AlignmentFlag.AlignLeft)
        self.typing_not_allowed.hide()
        return self.typing_not_allowed

    def _keep_sessions_row(self) -> Card:
        """How long kept sessions stay (`history_keep_for`), in History's
        words; `main` takes a choice as History's own."""
        card = Card(_tr("Keep sessions"))
        self.keep_for = DescribedCombo()
        self.keep_for.setObjectName("settings.keep_for")
        self.keep_for.setAccessibleName(_tr("Keep sessions"))
        for choice in KEEP_FOR:
            self.keep_for.add_choice(
                keep_for_words(choice), choice, keep_for_note(choice)
            )
        self.keep_for.activated.connect(
            lambda _i: self.keep_for_chosen.emit(self.keep_for.currentData())
        )
        self.keep_info = InfoButton(
            pc_or_mac(
                _tr(
                    "Kept sessions and their audio stay on this PC only. Nothing in History is sent to us or anyone else."
                ),
                _tr(
                    "Kept sessions and their audio stay on this Mac only. Nothing in History is sent to us or anyone else."
                ),
            ),
            "settings.keep_info",
        )
        self._control_line(card, self.keep_for, expand=True, info=self.keep_info)
        self.history_restart_note = label(_tr("From the next start"), "Faint")
        self.history_restart_note.hide()
        card.add(self.history_restart_note)
        self._history_usage: Callable[[], tuple[int, int, bool]] | None = None
        self._history_deleting = False
        self.history_storage = QWidget()
        storage = _vbox(self.history_storage)
        self.history_usage = label("", "Faint", wrap=True)
        self.history_usage.setObjectName("settings.history_usage")
        storage.addWidget(self.history_usage)
        self.delete_history = _button(
            _tr("Delete all history…"), "settings.delete_history"
        )
        self.delete_history.clicked.connect(self._ask_delete_history)
        storage.addWidget(self.delete_history, 0, Qt.AlignmentFlag.AlignLeft)

        self.history_delete_question = QWidget()
        question = _vbox(self.history_delete_question)
        self.history_delete_text = label("", "Faint", wrap=True)
        question.addWidget(self.history_delete_text)
        actions = Flow()
        self.history_delete_cancel = _button(
            _tr("Cancel"), "settings.delete_history.cancel"
        )
        self.history_delete_cancel.clicked.connect(self._cancel_delete_history)
        actions.addWidget(self.history_delete_cancel)
        self.history_delete_accept = _button(
            _tr("Delete all"), "settings.delete_history.confirm"
        )
        self.history_delete_accept.setProperty("kind", "danger")
        self.history_delete_accept.clicked.connect(self._confirm_delete_history)
        actions.addWidget(self.history_delete_accept)
        actions.add_stretch()
        question.addLayout(actions)
        storage.addWidget(self.history_delete_question)
        self.history_delete_question.hide()
        self.history_storage.hide()
        self.history_delete_finished.connect(self._finish_delete_history)
        card.add(self.history_storage)
        return card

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
        count, _size, _pending = self._history_usage()
        self.history_delete_text.setText(
            _tr(
                "Delete all History transcripts and their recordings? {sessions}. Saved words, sentences and their audio stay."
            ).format(sessions=self._history_count(count))
        )
        self.history_delete_question.show()
        self.history_delete_cancel.setFocus()
        self._land(self.history_delete_question)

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

    def _recording_row(self) -> Card:
        """Clipping (`audio_clipping`) and the saved clips: their own card.
        It hides itself when neither clipping nor previous audio is
        available. Record's session audio is History's."""
        self.audio_clips = ClipSettings()
        return self.audio_clips

    def _language_line(self, card: Card, languages: Sequence[tuple[str, str]]) -> None:
        """The app's language, each language
        by its own name, so it's found whatever language the app is in now."""
        self.language_picker = DescribedCombo()
        self.language_picker.setObjectName("settings.language_picker")
        self.language_picker.setAccessibleName(_tr("The app's language"))
        self.language_picker.view().setAccessibleName(_tr("The app's language"))
        self.language_picker.view().window().setMinimumSize(1, 1)
        self.language_info = InfoButton(
            _tr(
                "Menus, buttons and help - not your captions. It changes the "
                "next time Polyglotic starts."
            ),
            "settings.language_info",
        )
        for code, name in [
            ("", pc_or_mac(_tr("Like this PC"), _tr("Like this Mac"))),
            *languages,
        ]:
            self.language_picker.add_choice(name, code, interface_language_note(code))
        # connected once filled: adding the first item would pick it
        self.language_picker.currentIndexChanged.connect(self._language_picked)
        self._control_line(
            card, self.language_picker, expand=True, info=self.language_info
        )
        line = Flow()
        self.language_later = label(_tr("From the next start"), "Faint")
        self.language_later.setObjectName("settings.language_later")
        self.language_restart = _button(_tr("Restart now"), "settings.language_restart")
        self.language_restart.setProperty("kind", "primary")
        self.language_restart.clicked.connect(self.language_restart_wanted)
        self.language_defer = _button(_tr("Later"), "settings.language_defer")
        self.language_defer.setProperty("kind", "quiet")
        self.language_defer.clicked.connect(self._defer_language_restart)
        for part in (self.language_later, self.language_restart, self.language_defer):
            part.setHidden(True)
            line.addWidget(part)
        card.add(line)
        # a machine draft says so, and asks (decision 0087; `show_draft`)
        draft = Flow()
        self.language_draft = label(_tr("Machine draft"), "Faint")
        self.language_draft.setObjectName("settings.language_draft")
        self.language_draft_info = InfoButton(
            _tr("No native speaker has checked the app's text in this language yet."),
            "settings.language_draft_info",
        )
        self.language_wrong = _ghost(
            _tr("Tell us what reads wrong"), "settings.language_wrong"
        )
        self.language_wrong.clicked.connect(self.translation_feedback_wanted)
        for draft_part in (
            self.language_draft,
            self.language_draft_info,
            self.language_wrong,
        ):
            draft.addWidget(draft_part)
        self.show_draft(False)
        card.add(draft)

    # -- what `main` shows ----------------------------------------------------------

    def show_draft(self, draft: bool) -> None:
        """Whether the app's text is a machine draft in the language it's
        in now (`ui.interface_language.DRAFTS`)."""
        self.language_draft.setHidden(not draft)
        self.language_draft_info.setHidden(not draft)
        self.language_wrong.setHidden(not draft)

    def show_running_language(self, running: str, system_language: str) -> None:
        """The interface language this copy started in, and the one "Like this
        PC" resolves to: picking the same effective
        language needs no restart."""
        self._running_language = running
        self._system_language = system_language

    def _language_picked(self, index: int) -> None:
        code = str(self.language_picker.itemData(index) or "")
        effective = code or self._system_language
        needs_restart = (
            not self._running_language or effective != self._running_language
        )
        self.language_later.setHidden(not needs_restart)
        self.language_restart.setHidden(not needs_restart)
        self.language_defer.setHidden(not needs_restart)
        self.interface_language_chosen.emit(code)

    def _defer_language_restart(self) -> None:
        """Later: keep the chosen language for the next start and hide the
        restart buttons."""
        self.language_restart.setHidden(True)
        self.language_defer.setHidden(True)
        self.language_later.setHidden(False)

    @staticmethod
    def _show_chosen(picker: QComboBox, data: object) -> None:
        index = max(0, picker.findData(data))
        blocked = picker.blockSignals(True)
        picker.setCurrentIndex(index)
        picker.blockSignals(blocked)

    def show_interface_language(self, code: str) -> None:
        """The interface language as the settings have it ("": like Windows)."""
        self._show_chosen(self.language_picker, code)
        self._refresh_group_summaries()

    def show_window_theme(self, window_theme: str) -> None:
        """Light or dark as the settings have it now."""
        self.window_theme.set_value(window_theme)
        self._refresh_group_summaries()

    def show_text_size(self, size: str) -> None:
        """The app's text size as the settings have it ("normal")."""
        self.text_size.set_value(size)
        self._refresh_group_summaries()

    def show_keep_for(self, days: int) -> None:
        """Keep sessions as the settings have it (`history_keep_for`)."""
        choice = next((c for c in KEEP_FOR if c.value == days), KeepFor.FOREVER)
        self._show_chosen(self.keep_for, choice)
        self._refresh_group_summaries()

    def show_side_panel_tab(self, tab: str) -> None:
        """Side panel default tab as the settings have it (`side_panel_tab`)."""
        self.sessions_extras.show_side_panel_tab(tab)

    def show_open_transcript_on_close(self, on: bool) -> None:
        """Whether closing a caption window opens its session transcript."""
        self.sessions_extras.show_open_transcript_on_close(on)
        self._refresh_group_summaries()

    def show_language_link_limits(
        self, limits: Sequence[tuple[str, int | None]]
    ) -> None:
        """Per-language word-link limits as the settings have them."""
        self.word_links.show_language_limits(limits)

    def offer_start_at_sign_in(self, on: bool) -> None:
        """Start at sign-in offered - the OS can, for this copy - as it is
        now (`on`), without saying it was chosen."""
        self.start_at_sign_in.setHidden(False)
        self.start_at_sign_in.switch.set_quietly(on)

    def set_notices(self, text: str | None) -> None:
        """The third-party notices' text, or None if this copy has none."""
        self._notices = text
        self.notices.setHidden(not text)

    def _show_notices(self) -> None:
        if self._notices:
            NoticesDialog(self._notices, self).exec()

    # -- where a way in lands -------------------------------------------------------

    def _stop_key_listening(self) -> None:
        self.dictation_key.stop()
        for entry in (
            *self.hotkeys_card.lines.values(),
            *self.hotkeys_card.local.values(),
        ):
            entry.box.stop()

    def _ensure_reading(self) -> None:
        if self.reading is None:
            self.reading = ReadingLinesPanel(
                self._look, notes=True, japanese_readings=self._japanese_readings
            )
            if self.reading.title is not None:
                self.reading.title.hide()
            self.readings_sub.add_widget(self.reading)

    def _ensure_header_visible(self, header: QWidget) -> None:
        """Activate layouts after collapse/expand so `header` scrolls into view accurately."""
        for section in self._sections.values():
            if (sec_layout := section.layout()) is not None:
                sec_layout.activate()
        if (rows_layout := self.rows_box.layout()) is not None:
            rows_layout.activate()
        if (inner := self.widget()) is not None:
            if (layout := inner.layout()) is not None:
                layout.activate()
            inner.adjustSize()
        self.ensureWidgetVisible(header)

    def _toggle_group(self, group: str) -> None:
        if self._current == group:
            self._open_group("", reset_scroll=False)
            self._light(None)
            return
        self._open_group(group, reset_scroll=False)
        if self.isVisible() and group in self._sections:
            self._ensure_header_visible(self._sections[group].header)

    def _go_back(self) -> bool:
        if not self._current:
            return False
        self.show_rows()
        return True

    def show_rows(self) -> None:
        """Collapse all sections and return to the accordion overview."""
        self._light(None)
        self._open_group("")

    def show_section(self, key: str) -> None:
        """Follow a search result or an existing way into Settings."""
        if key in DETAILS:
            self._open_group("languages", reset_scroll=False)
            self.readings_sub.set_expanded(True)
            if self.reading is not None:
                self._land(self.reading)
            return
        key = IN_ROWS.get(key, key)
        for group, keys in _GROUP_ROWS.items():
            if key in keys:
                self._open_group(group, reset_scroll=False)
                if group == "words":
                    self.word_links.expand_sub("word_links_style")
                self._land(self.rows[key])
                return
        direct: dict[str, tuple[str, QWidget | None]] = {
            "start_at_sign_in": ("look", self.start_at_sign_in.switch),
            "notices": ("look", self.notices),
            "delete_history": ("sessions", self.delete_history),
            "mandarin_script": ("languages", self.mandarin_card),
            "listening": ("sessions", self.listening_card),
            "link_limits": ("words", self.word_links.link_limits_row),
            "side_panel_tab": ("sessions", self.sessions_extras.side_panel_row),
            "open_transcript_on_close": (
                "sessions",
                self.sessions_extras.open_on_close_row,
            ),
            "sessions_own_speech": ("sessions", self.sessions_extras.own_speech_row),
        }
        if key.startswith("hotkey."):
            target = self._hotkey_target(key.removeprefix("hotkey."))
            self._open_group("keys", reset_scroll=False)
            self._land(target)
            return
        if key in direct:
            group, maybe_target = direct[key]
            self._open_group(group, reset_scroll=False)
            if key == "link_limits":
                self.word_links.expand_sub("link_limits")
            if maybe_target is not None:
                self._land(maybe_target)
            return
        if key in self._sections:
            self._open_group(key, reset_scroll=False)
            if key == "words" and not self.word_links.expanded_sub():
                self.word_links.expand_sub("word_links_style")
            if self.isVisible():
                self._ensure_header_visible(self._sections[key].header)
            return
        self._open_group("")

    def _hotkey_target(self, name: str) -> QWidget:
        if name in self.hotkeys_card.lines:
            return self.hotkeys_card.lines[name].box
        if name in self.hotkeys_card.local:
            return self.hotkeys_card.local[name].box
        if name == "line_keys":
            return self.hotkeys_card.line_switch.switch
        if name == DICTATE:
            return self.dictation_key
        if name.startswith("fixed."):
            return self.hotkeys_card.fixed_shortcuts
        return self.hotkeys_card

    def _open_group(self, group: str, *, reset_scroll: bool = True) -> None:
        self._landing = None
        if self._current == "keys" and group != "keys":
            self._stop_key_listening()
        self._current = group
        if group == "sessions":
            if self._make_never_keep is not None:
                column = self.rows["keep_sessions"].column
                column.insertWidget(
                    column.indexOf(self.history_storage), self._make_never_keep()
                )
                self._make_never_keep = None
            self._refresh_history_storage()
        self._finder.field.clear()
        self._show_content()
        if reset_scroll:
            self.verticalScrollBar().setValue(0)
            self._heading.setFocus(Qt.FocusReason.OtherFocusReason)

    def use_never_keep_editor(self, create: Callable[[], QWidget]) -> None:
        """Build the exclusion controls only when Sessions opens."""
        self._make_never_keep = create

    def _show_content(self, searching: bool = False) -> None:
        group = self._current
        self._heading.setText(_tr("Settings"))
        for key, section in self._sections.items():
            section.set_expanded(key == group)
        _set_shown(self.rows_box, not searching)
        if not searching:
            self._refresh_group_summaries()

    def _land(self, row: QWidget) -> None:
        """Scroll to a laid-out row, deferring when the page is hidden."""
        if not self.isVisible():
            self._landing = row
            return
        self._landing = None
        if (inner := self.widget()) is None:
            return
        for sub in (self.word_links.style_sub, self.word_links.limits_sub):
            if sub is not None and sub.is_expanded():
                sub.body_layout.activate()
                if (sub_layout := sub.layout()) is not None:
                    sub_layout.activate()
        widget: QWidget | None = row
        while widget is not None and widget is not inner:
            if (wlayout := widget.layout()) is not None:
                wlayout.activate()
            widget = widget.parentWidget()
        if (layout := inner.layout()) is not None:
            layout.activate()
        if row.focusPolicy() != Qt.FocusPolicy.NoFocus:
            row.setFocus(Qt.FocusReason.OtherFocusReason)
        y = row.mapTo(self.viewport(), QPoint(0, 0)).y()
        if not 0 <= y < self.viewport().height():
            self.verticalScrollBar().setValue(row.mapTo(inner, QPoint(0, 0)).y())
        self._light(self._row_of(row))
        self._unlight.start(round(ARRIVED_LIT_SEC.value * 1000))

    def _row_of(self, target: QWidget) -> QWidget | None:
        """The Settings row `target` is in (or is)."""
        found: QWidget | None = target
        while found is not None and found is not self:
            if found.property("settingsRow"):
                return found
            found = found.parentWidget()
        return None

    def _light(self, row: QWidget | None) -> None:
        """Highlight the search or Change destination and clear the previous one."""
        for each, on in ((self._lit, False), (row, True)):
            if each is not None and shiboken6.isValid(each):
                each.setProperty("lit", on)
                each.style().unpolish(each)
                each.style().polish(each)
                each.update()
        self._lit = row

    def focus_reading(self, language: str) -> None:
        if (
            self.reading is not None
            and (control := self.reading.control_for(language)) is not None
        ):
            self._land(control.parentWidget() or control)
            control.setFocus(Qt.FocusReason.OtherFocusReason)

    def showEvent(self, event: QShowEvent) -> None:
        self._refresh_history_storage()
        self.show_typing_permission()  # given in System Settings meanwhile
        self._refresh_group_summaries()
        super().showEvent(event)
        if self._landing is not None:
            QTimer.singleShot(0, self, self._land_pending)

    def _land_pending(self) -> None:
        if (row := self._landing) is not None:
            self._land(row)

    # -- keys and dictation ---------------------------------------------------------

    def show_typing_permission(self) -> None:
        """Asks the OS again whether the app may type, and shows why not
        and the way to its settings if it may not."""
        allowed = self.typing_allowed() if self.typing_allowed is not None else True
        self.typing_not_allowed.setHidden(allowed)

    def show_dictation(self, on: bool, key: str, taken: bool = False) -> None:
        """Dictation's settings as they are now (changed here or in the
        tray); `taken`: another program has the key."""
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
        """Another program has the key the learner pressed: the one before
        is kept."""
        self._dictation_note(
            _tr("Another program has {key}: kept {kept}.").format(
                key=key_words(wanted), kept=key_words(self.dictation_key.key)
            )
        )

    def _dictation_key_pressed(self, pressed: str) -> None:
        """A key pressed in the box (or Reset): refused with why, or asked
        for (`dictation_key_wanted`) - unless it's the key already."""
        key = DictationKey.parse(pressed) if pressed else None
        own = [k for n, k in self.hotkeys_card.keys.items() if k and n != DICTATE]
        refused = refusal(key, own, typing_in_app=True) if key else None
        if key is None or refused is not None:
            self._dictation_note(refusal_words(refused))
            return
        self._dictation_note("")
        if pressed != self.dictation_key.key:
            self.dictation_key_wanted.emit(pressed)

    def _dictation_note(self, text: str) -> None:
        self.dictation_key_note.setText(text)
        self.dictation_key_note.setHidden(not text)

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
        """Show ordinary dictation where the platform supports it."""
        self._dictation_offered = offered
        self.dictation_card.setVisible(offered)
        self.hold_keys.setVisible(offered)
        self.hotkeys_card.show_dictation(self._dictation_conflict_key())

    def show_command(self, command: str) -> None:
        """How a desktop shortcut starts this app (`polyglotic` or the AppImage
        path), shown when global hotkeys aren't available."""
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
        """Each hotkey's key now, by its name, as kept ("" none); `taken`:
        those another program has (not working); `shared`: those shared via
        fallback hook; `alternatives`: tested free keys per conflicting hotkey;
        `scopes`: each hotkey's scope ("app" or "everywhere"); `unavailable`:
        this desktop doesn't allow global hotkeys (GNOME Wayland, `NoHotkeys`)."""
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
        if self._dictation_offered and self.dictation_on.switch.isChecked():
            return self.dictation_key.key
        return None
