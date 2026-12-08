"""Settings, in the new main window, at the sidebar's foot with Help.

**Seven rows** (DECISIONS #301, the founder, 2026-12-03: "the settings can
be just about completely flattened"; desktop decision 0306): one column,
in `ROW_ORDER`, each with a collapsible heading - App language (with Start at sign-in, the third-party
notices and the About card's two lines), Light or dark, App text size, Caption contrast,
Keyboard shortcuts, Keep sessions and Recording mode. No search field, no
preset band, no tabs, no More list.

Every other choice the page once held is either fixed at today's default
(the caption window reads the frozen value) or lives where the learner
uses it: a caption window's chip, cog and bar (its languages, readings,
links, sizes and timing), Home (sources, devices, the sample) and Help
(the release notes). Every settings field stays on disk (decision 0306):
the page writes only its own rows' keys.

**Readings and links** - which scripts get a reading line, Pinyin or
Zhuyin, Japanese readings and its dictionary, the word links' style - have
no row: a caption window's "All caption settings…" opens them here, under
the rows' title, with Back to Settings (`show_section`). They are the
window's choices, reached from the window (REMOVALS.md, "The window keeps
... readings, links").

**Recording mode** is available with an open History archive. Existing
saved audio can be managed while the recording controls are hidden.

The page only shows: `main` hands over the caption look's view and the
hotkeys' commands, and connects what the page asks for.
"""

from collections.abc import Callable, Collection, Mapping, Sequence

from PySide6.QtCore import QLocale, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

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
from polyglotic_desktop.ui_next.audio_clips import ClipSettings
from polyglotic_desktop.ui_next.controls import (
    Card,
    Combo,
    Flow,
    Row,
    Segmented,
    SwitchRow,
    label,
    right_row,
)
from polyglotic_desktop.ui_next.dictation_key import KeyBox, key_words, refusal_words
from polyglotic_desktop.ui_next.home import Page
from polyglotic_desktop.ui_next.hotkeys_card import (
    HoldKeysCard,
    HotkeysCard,
    WindowKeysCard,
)
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel, WordLinksPanel
from polyglotic_desktop.ui_next.views.panels import JapaneseReadingsView, LookView
from polyglotic_desktop.ui_next.views.tone import CONTRAST_RANGE

ROW_ORDER = (
    "app_language",
    "light_dark",
    "text_size",
    "caption_contrast",
    "word_links",
    "keyboard_shortcuts",
    "keep_sessions",
    "recording_mode",
)
"""The page: one column of rows, in this order (REMOVALS.md, "Settings
after flattening"; decision 0306)."""
IN_ROWS = {
    "hotkeys": "keyboard_shortcuts",
    "dictation": "keyboard_shortcuts",
    "app": "app_language",
    "links": "word_links",
    "captions": "word_links",
    "learning": "word_links",
}
"""Ways in written for the old sections that a row now holds: `show_section`
lands on that row (the tray's hotkey conflict, dictation's "More
languages…")."""
DETAILS = frozenset({"look", "readings"})
KEEP_FOR = (KeepFor.FOREVER, KeepFor.ASK, KeepFor.NEVER)
"""Keep sessions' choices, in History's order."""
CONTRAST_PAGE_STEP = 10
"""Caption contrast's page step: a tenth of each side of `CONTRAST_RANGE`."""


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


class NoticesDialog(QDialog):
    """The third-party notices, read-only (today's dialog)."""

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


class SettingsPage(Page):
    """Ordinary settings and a separate Readings view."""

    window_theme_chosen = Signal(str)
    """"system", "light" or "dark"."""
    text_size_chosen = Signal(str)
    """The app's own text size: a `style.APP_TEXT_SIZES` key ("larger")."""
    start_at_sign_in_chosen = Signal(bool)
    """Start at sign-in turned on or off (polyglotic-hq 571): `main` writes
    it where the OS keeps it."""
    interface_language_chosen = Signal(str)
    """An interface language's code ("zh_CN"), or "": like Windows."""
    language_restart_wanted = Signal()
    """App language's Restart now: `main` quits and relaunches into the
    chosen interface language (polyglotic-hq 658)."""
    translation_feedback_wanted = Signal()
    """"Tell us what reads wrong", beside a machine draft's language
    (decision 0087): `main` opens the feedback form."""
    keep_for_chosen = Signal(object)
    """Keep sessions' choice (a `KeepFor`): `main` takes it as History's
    own choice does, its question before Don't keep included."""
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
    none): one nothing refuses (`HotkeysCard`, polyglotic-hq 567)."""
    hotkey_scope_wanted = Signal(str, str)
    """A hotkey's name and its chosen scope ("app" or "everywhere"; 966)."""
    hotkeys_reset = Signal()
    """Reset all: every hotkey's key its default."""
    hotkey_listening = Signal(bool)
    """A hotkey's key box listens: the app's hotkeys and dictation's key
    must let keys through meanwhile."""
    typing_settings_wanted = Signal()
    """"Open System Settings" beside "isn't allowed to type": `main` opens
    the OS's settings where the learner gives it (a Mac's Accessibility,
    polyglotic-hq 438)."""

    def __init__(
        self,
        languages: Sequence[tuple[str, str]] = (),
        *,
        look: LookView,
        japanese_readings: JapaneseReadingsView | None = None,
        work_with_us: QAction | None = None,
    ) -> None:
        """`languages`: each interface language's code and its own name
        ("简体中文"); `look`: the caption windows' look (`main`'s `Panels`),
        whose contrast, own-speech appearance, readings and links the page
        changes; `work_with_us`: "Help build Polyglotic", the invitation
        under App language."""
        super().__init__(_tr("Settings"))
        self.setProperty("flatSettings", True)
        self._look = look
        self._work_with_us = work_with_us
        self._japanese_readings = japanese_readings
        self.typing_allowed: Callable[[], bool] | None = None
        """Whether the OS lets the app type, where it asks (a Mac's
        Accessibility: `main` sets it, polyglotic-hq 438); None: it asks
        nothing, as Windows."""
        self._notices: str | None = None
        self._running_language = ""
        self._system_language = ""
        self._landing: QWidget | None = None
        """The row a way in lands on once the page shows (`_land`)."""
        self._current = ""
        """"details" while a caption window's readings and links show; ""
        for the rows."""
        self.rows_box = QWidget()
        self.rows_box.setObjectName("settings.rows")
        self._rows = QVBoxLayout(self.rows_box)
        self._rows.setContentsMargins(0, 0, 0, 0)
        self._rows.setSpacing(16)
        self._section_headers: dict[str, QToolButton] = {}
        self.rows: dict[str, Card] = {}
        """Each row, by its `ROW_ORDER` key (`settings.row.<key>`)."""
        self.content.addWidget(self.rows_box)
        self.details = QWidget()
        self.details.setObjectName("settings.details")
        self._details = QVBoxLayout(self.details)
        self._details.setContentsMargins(0, 0, 0, 0)
        self._details.setSpacing(16)
        self.back_to_rows = _ghost(_tr("Back to Settings"), "settings.back_to_rows")
        self.back_to_rows.clicked.connect(self.show_rows)
        self._details.addWidget(self.back_to_rows, 0, Qt.AlignmentFlag.AlignLeft)
        self.details.setHidden(True)
        self.content.addWidget(self.details)
        self.word_links = WordLinksPanel(look, notes=True)
        self.reading: ReadingLinesPanel | None = None
        self._dictation_offered = True
        self.content.addStretch(1)
        makers: dict[str, Callable[[], Card]] = {
            "app_language": lambda: self._app_language_row(languages),
            "light_dark": self._light_dark_row,
            "text_size": self._text_size_row,
            "caption_contrast": self._contrast_row,
            "word_links": lambda: self.word_links,
            "keyboard_shortcuts": self._keys_row,
            "keep_sessions": self._keep_sessions_row,
            "recording_mode": self._recording_row,
        }
        for key in ROW_ORDER:
            self._add_section(key, makers[key]())

    def _add_section(self, key: str, card: Card) -> None:
        """Add a titled card with an independent, initially open disclosure."""
        assert card.title is not None
        tab_order: list[QWidget] = []
        control = card.nextInFocusChain()
        while control is not None and control is not card:
            if card.isAncestorOf(control) and control.focusPolicy() in (
                Qt.FocusPolicy.TabFocus,
                Qt.FocusPolicy.StrongFocus,
                Qt.FocusPolicy.WheelFocus,
            ):
                tab_order.append(control)
            control = control.nextInFocusChain()
        title = card.title.text()
        card.title.hide()
        card.setObjectName(f"settings.row.{key}")
        header = _ghost(title, f"settings.section_toggle.{key}")
        header.setProperty("settingsSection", True)
        header.setAccessibleName(title)
        header.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        header.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        header.setCheckable(True)

        body = QWidget(card)
        body.setObjectName(f"settings.section_body.{key}")
        # Qt moves the card's existing layout and controls to the body. The
        # card itself still owns its visibility, including Recording mode.
        margins = card.column.contentsMargins()
        body.setLayout(card.column)
        card.column.setContentsMargins(0, 0, 0, margins.bottom())
        section = QVBoxLayout(card)
        section.setContentsMargins(margins.left(), 0, margins.right(), 0)
        section.setSpacing(card.column.spacing())
        section.addWidget(header, 0, Qt.AlignmentFlag.AlignLeft)
        section.addWidget(body)

        def expand(opened: bool) -> None:
            body.setVisible(opened)
            if key == "keep_sessions" and opened:
                self._refresh_history_storage()
            header.setArrowType(
                Qt.ArrowType.DownArrow if opened else Qt.ArrowType.RightArrow
            )

        header.toggled.connect(expand)
        header.setChecked(True)
        self._section_headers[key] = header
        self.rows[key] = card
        self._rows.addWidget(card)
        # The card's existing controls keep their order, after its new heading.
        previous: QWidget = header
        for control in tab_order:
            QWidget.setTabOrder(previous, control)
            previous = control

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
        """The app's language, then a line each for Start at sign-in and the
        third-party notices (1680's sign-off), this copy's version (the
        Updates card's line, for a report or a question), and the About
        card's two lines: captions are machine-made, and an invitation to
        help build the app."""
        card = Card(_tr("App language"))
        self._language_line(card.column, languages)
        # starting at sign-in, where the OS can (`offer_start_at_sign_in`):
        # off by default, the installed app only (polyglotic-hq 571)
        self.start_at_sign_in = SwitchRow(
            _tr("Start Polyglotic when you sign in to your computer"),
            "",
            "settings.start_at_sign_in",
        )
        self.start_at_sign_in.switch.toggled.connect(self.start_at_sign_in_chosen)
        self.start_at_sign_in.setHidden(True)
        card.add(self.start_at_sign_in)
        self.notices = _button(_tr("Third-party notices"), "settings.notices")
        self.notices.setHidden(True)
        self.notices.clicked.connect(self._show_notices)
        card.add(right_row(self.notices))
        self.version = label("", "Dim", wrap=True)
        self.version.setObjectName("settings.version")
        self.version.setHidden(True)  # until `set_version`
        card.add(self.version)
        card.add(
            label(
                _tr("Captions and translations are made by machine and can be wrong."),
                "Dim",
                wrap=True,
            )
        )
        if self._work_with_us is not None:
            row = Flow(spacing=4)
            row.addWidget(label(_tr("Want to help build Polyglotic?"), "Faint"))
            tell_us = QToolButton()
            tell_us.setDefaultAction(self._work_with_us)
            tell_us.setObjectName("settings.tell_us")
            tell_us.setProperty("kind", "ghost")
            tell_us.setCursor(Qt.CursorShape.PointingHandCursor)
            row.addWidget(tell_us)
            card.add(row)
        return card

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
        card.add(self.window_theme)
        return card

    def _text_size_row(self) -> Card:
        """The app's own text size: four steps, applied at once (292)."""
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
        card.add(self.text_size)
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
        self.caption_contrast.setPageStep(CONTRAST_PAGE_STEP)
        self.caption_contrast.setValue(look.value.contrast)
        self.caption_contrast.valueChanged.connect(look.set_contrast)
        card.add(self.caption_contrast)

        def follow() -> None:
            blocked = self.caption_contrast.blockSignals(True)
            self.caption_contrast.setValue(look.value.contrast)
            self.caption_contrast.blockSignals(blocked)

        stop = look.subscribe(follow)
        self.destroyed.connect(lambda *_: stop())
        return card

    def _keys_row(self) -> Card:
        """Every key in one place (polyglotic-hq 567, decision 0273): dictation
        on or off, its key and the OS's permission to type (1680's
        sign-off), the hotkeys, the held dictation key and the window keys."""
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
        card.add(WindowKeysCard())
        return card

    def _dictation(self) -> Card:
        """Dictation: on or off and its key, pressed in a box that listens
        for it (polyglotic-hq 283, 289; decision 0081). A change goes out as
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
        self.dictation_key_reset.setToolTip(
            _tr("Back to {key}").format(key=key_words(DEFAULT_KEY))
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
                    # example is one macOS leaves free (451)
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
        """Where the OS hasn't let the app type (a Mac without the
        Accessibility permission, polyglotic-hq 438): why nothing is typed,
        and the way to System Settings. Hidden until then."""
        self.typing_not_allowed = QWidget()
        self.typing_not_allowed.setObjectName("settings.typing_not_allowed")
        rows = QVBoxLayout(self.typing_not_allowed)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(8)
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
        words; `main` takes a choice as History's own (DECISIONS #283)."""
        card = Card(_tr("Keep sessions"))
        self.keep_for = Combo()
        self.keep_for.setObjectName("settings.keep_for")
        self.keep_for.setAccessibleName(_tr("Keep sessions"))
        for choice in KEEP_FOR:
            self.keep_for.addItem(keep_for_words(choice), choice)
        self.keep_for.activated.connect(
            lambda _i: self.keep_for_chosen.emit(self.keep_for.currentData())
        )
        card.add(self.keep_for)
        self._history_usage: Callable[[], tuple[int, int, bool]] | None = None
        self._history_deleting = False
        self.history_storage = QWidget()
        storage = QVBoxLayout(self.history_storage)
        storage.setContentsMargins(0, 0, 0, 0)
        self.history_usage = label("", "Faint", wrap=True)
        self.history_usage.setObjectName("settings.history_usage")
        storage.addWidget(self.history_usage)
        self.delete_history = _button(
            _tr("Delete all history…"), "settings.delete_history"
        )
        self.delete_history.clicked.connect(self._ask_delete_history)
        storage.addWidget(self.delete_history, 0, Qt.AlignmentFlag.AlignLeft)

        self.history_delete_question = QWidget()
        question = QVBoxLayout(self.history_delete_question)
        question.setContentsMargins(0, 0, 0, 0)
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
        """What a recording keeps (`audio_clip_mode`) and the saved audio:
        the recording controls' own card under the row's name. It hides
        itself when neither recording nor previous audio is available."""
        self.audio_clips = ClipSettings()
        if self.audio_clips.title is not None:
            self.audio_clips.title.setText(_tr("Recording mode"))
        return self.audio_clips

    def _language_line(
        self, rows: QVBoxLayout, languages: Sequence[tuple[str, str]]
    ) -> None:
        """The app's language (polyglotic-hq 270, 284, 470), each language
        by its own name, so it's found whatever language the app is in now."""
        line = Flow()
        self.language_picker = Combo()
        self.language_picker.setObjectName("settings.language_picker")
        self.language_picker.setAccessibleName(_tr("The app's language"))
        self.language_picker.setToolTip(
            _tr(
                "Menus, buttons and help - not your captions. It changes the "
                "next time Polyglotic starts."
            )
        )
        for code, name in [
            ("", pc_or_mac(_tr("Like this PC"), _tr("Like this Mac"))),
            *languages,
        ]:
            self.language_picker.addItem(name, code)
        # connected once filled: adding the first item would pick it
        self.language_picker.currentIndexChanged.connect(self._language_picked)
        line.addWidget(self.language_picker)
        self.language_later = label(_tr("From the next start"), "Faint")
        self.language_later.setObjectName("settings.language_later")
        self.language_later.setHidden(True)
        line.addWidget(self.language_later)
        self.language_restart = _button(_tr("Restart now"), "settings.language_restart")
        self.language_restart.setProperty("kind", "primary")
        self.language_restart.clicked.connect(self.language_restart_wanted)
        self.language_restart.setHidden(True)
        line.addWidget(self.language_restart)
        self.language_defer = _button(_tr("Later"), "settings.language_defer")
        self.language_defer.setProperty("kind", "ghost")
        self.language_defer.clicked.connect(self._defer_language_restart)
        self.language_defer.setHidden(True)
        line.addWidget(self.language_defer)
        rows.addLayout(line)
        # a machine draft says so, and asks (decision 0087; `show_draft`)
        draft = Flow()
        self.language_draft = label(_tr("Machine draft"), "Faint")
        self.language_draft.setObjectName("settings.language_draft")
        self.language_draft.setToolTip(
            _tr("No native speaker has checked the app's text in this language yet.")
        )
        draft.addWidget(self.language_draft)
        self.language_wrong = _ghost(
            _tr("Tell us what reads wrong"), "settings.language_wrong"
        )
        self.language_wrong.clicked.connect(self.translation_feedback_wanted)
        draft.addWidget(self.language_wrong)
        self.show_draft(False)
        rows.addLayout(draft)

    # -- what `main` shows ----------------------------------------------------------

    def show_draft(self, draft: bool) -> None:
        """Whether the app's text is a machine draft in the language it's
        in now (`ui.interface_language.DRAFTS`)."""
        self.language_draft.setHidden(not draft)
        self.language_wrong.setHidden(not draft)

    def show_running_language(self, running: str, system_language: str) -> None:
        """The interface language this copy started in, and the one "Like this
        PC" resolves to (polyglotic-hq 658): picking the same effective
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

    def show_window_theme(self, window_theme: str) -> None:
        """Light or dark as the settings have it now."""
        self.window_theme.set_value(window_theme)

    def show_text_size(self, size: str) -> None:
        """The app's text size as the settings have it ("normal")."""
        self.text_size.set_value(size)

    def show_keep_for(self, days: int) -> None:
        """Keep sessions as the settings have it (`history_keep_for`)."""
        choice = next((c for c in KEEP_FOR if c.value == days), KeepFor.FOREVER)
        self._show_chosen(self.keep_for, choice)

    def offer_start_at_sign_in(self, on: bool) -> None:
        """Start at sign-in offered - the OS can, for this copy - as it is
        now (`on`), without saying it was chosen (polyglotic-hq 571)."""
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

    def show_rows(self) -> None:
        """The rows, from the top, retaining their expansion state."""
        self._landing = None
        self._current = ""
        self.details.setHidden(True)
        self.rows_box.setHidden(False)
        self.verticalScrollBar().setValue(0)

    def show_section(self, key: str) -> None:
        """A row by its key (`ROW_ORDER`), or a way in written for the old
        sections: the separate Readings view (`DETAILS`), the row
        that holds the section now (`IN_ROWS`), else the rows."""
        if key in DETAILS:
            self._landing = None
            self._show_details()
            return
        self.show_rows()
        key = IN_ROWS.get(key, key)
        row = self.rows.get(key)
        if row is not None:
            self._section_headers[key].setChecked(True)
            self._land(row)

    def _land(self, row: QWidget) -> None:
        """`row` at the view's top, once laid out: when the page shows, if
        it's hidden now (a way in from the tray, 966)."""
        if not self.isVisible():
            self._landing = row
            return
        self._landing = None
        inner = self.widget()
        if inner is None:
            return
        if (layout := inner.layout()) is not None:
            layout.activate()
        self.verticalScrollBar().setValue(row.mapTo(inner, QPoint(0, 0)).y())

    def _show_details(self) -> None:
        """Open the separate Readings controls, building them on first use."""
        if self.reading is None:
            self.reading = ReadingLinesPanel(
                self._look, notes=True, japanese_readings=self._japanese_readings
            )
            self._details.addWidget(self.reading)
        self._current = "details"
        self.rows_box.setHidden(True)
        self.details.setHidden(False)
        self.verticalScrollBar().setValue(0)

    def focus_reading(self, language: str) -> None:
        if (
            self.reading is not None
            and (control := self.reading.control_for(language)) is not None
        ):
            self._land(control.parentWidget() or control)
            control.setFocus(Qt.FocusReason.OtherFocusReason)

    def showEvent(self, event: QShowEvent) -> None:
        self._refresh_history_storage()
        self.show_typing_permission()  # given in System Settings meanwhile (438)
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

    def show_dictation(
        self,
        on: bool,
        key: str,
        taken: bool = False,
    ) -> None:
        """Dictation's settings as they are now (changed here or in the
        tray); `taken`: another program has the key."""
        self.dictation_on.switch.set_quietly(on)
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
        path), shown when global hotkeys aren't available (647)."""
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
