"""The overview's compact links to Settings groups and section helper cards."""

from collections.abc import Callable, Sequence

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.levels import LINKS_FROM
from polyglotic_desktop.core.listening.display import JapaneseReading, LanguageLabel
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.explain import DescribedCombo, InfoButton
from polyglotic_desktop.ui_next.kit import controls
from polyglotic_desktop.ui_next.kit.controls import (
    INSET,
    Card,
    Flow,
    Segmented,
    SwitchRow,
    label,
)
from polyglotic_desktop.ui_next.kit.form import (
    choose_data,
    column,
    fill,
    follow,
    line,
    named,
    note,
    title_line,
)
from polyglotic_desktop.ui_next.kit.languages import in_sentence, language_name
from polyglotic_desktop.ui_next.kit.list_chrome import action_button, clear_layout
from polyglotic_desktop.ui_next.settings_accordion import (  # noqa: F401 - re-exported for callers
    GROUP_ICON_SIZE,
    GROUP_NAME_WIDTH,
    GROUP_ROW_GAP,
    GROUP_ROW_INSET,
    AccordionSection,
    NestedCollapsible,
    SettingsGroupButton,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LanguagesView, LookView


def _tr(text: str) -> str:
    return QApplication.translate("Settings", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Settings", text, None, n)


def _mark_row(widget: QWidget, name: str, title: str) -> None:
    named(widget, name, title, settingsRow=True)
    widget.setFocusPolicy(Qt.FocusPolicy.ClickFocus)


def _subrow(
    name: str, title: str, info_text: str, info_name: str
) -> tuple[QFrame, QVBoxLayout, InfoButton]:
    frame = QFrame()
    _mark_row(frame, name, title)
    col = column(frame, margins=(INSET, 8, INSET, 8), spacing=6)
    info = InfoButton(info_text, info_name)
    col.addLayout(line(label(title, "RowTitle", wrap=True), info, inset=False))
    return frame, col, info


SIDE_PANEL_TABS = ("saved", "words", "transcript")
"""Which tab the caption side panel opens on (default: "saved"; 3 tabs)."""
CAPTION_TIMESTAMP_MODES = ("local", "elapsed", "both")
"""Caption and transcript timestamp display modes."""


def caption_timestamp_mode_words(mode: str) -> str:
    return {
        "local": _tr("Local time"),
        "elapsed": _tr("Elapsed timer"),
        "both": _tr("Both"),
    }.get(mode, _tr("Local time"))


def caption_timestamp_mode_note(mode: str) -> str:
    return {
        "local": _tr("Shows clock time on caption and transcript lines."),
        "elapsed": _tr("Shows time since the session started (MM:SS)."),
        "both": _tr("Shows both local time and elapsed session time."),
    }.get(mode, "")


def interface_language_note(code: str) -> str:
    """Beside-list explanation for Everyday's App language menu."""
    if not code:
        return pc_or_mac(
            _tr(
                "Follows this PC's language for menus, buttons and help. "
                "Changes at the next start."
            ),
            _tr(
                "Follows this Mac's language for menus, buttons and help. "
                "Changes at the next start."
            ),
        )
    if code == "en":
        return _tr(
            "Shows menus, buttons and help in English from the next start. "
            "Captions keep their own."
        )
    return _tr(
        "Shows menus, buttons and help in this language from the next start. "
        "Captions keep their own."
    )


def side_panel_tab_words(tab: str) -> str:
    """Short choice name for Sessions' Side panel tab menu."""
    return {
        "saved": _tr("Saved"),
        "words": _tr("Words"),
        "transcript": _tr("Transcript"),
    }.get(tab, _tr("Saved"))


def side_panel_tab_note(tab: str) -> str:
    """Beside-list explanation for Sessions' Side panel tab menu."""
    return {
        "saved": _tr("Opens on the lines you saved in this session (default)."),
        "words": _tr("Opens on the unfamiliar words heard in this session."),
        "transcript": _tr("Opens on the live transcript of this session."),
    }.get(tab, "")


LANGUAGE_LABELS = (
    LanguageLabel.ON_CHANGE,
    LanguageLabel.ALWAYS,
    LanguageLabel.NEVER,
)
"""Its language choices."""


def language_label_words(choice: LanguageLabel) -> str:
    """Short choice name for Look's Its language menu."""
    return {
        LanguageLabel.ON_CHANGE: _tr("On a change"),
        LanguageLabel.ALWAYS: _tr("Always"),
        LanguageLabel.NEVER: _tr("Never"),
    }[choice]


def language_label_note(choice: LanguageLabel) -> str:
    """Beside-list description for Look's Its language menu."""
    return {
        LanguageLabel.ON_CHANGE: _tr(
            "A label on the first caption and whenever the language changes."
        ),
        LanguageLabel.ALWAYS: _tr("A label on every caption."),
        LanguageLabel.NEVER: _tr("No language label."),
    }[choice]


def language_label_summary(choice: LanguageLabel) -> str:
    """How Look's group summary names the language label choice."""
    return {
        LanguageLabel.ON_CHANGE: _tr("Language label on a change"),
        LanguageLabel.ALWAYS: _tr("Language label always"),
        LanguageLabel.NEVER: _tr("Language label never"),
    }[choice]


class LanguageLabelCard(Card):
    """Look's three-way caption language label row."""

    def __init__(self, look: LookView, parent: QWidget | None = None) -> None:
        super().__init__(_tr("Its language"), parent=parent)
        self._look = look
        self.combo = named(
            DescribedCombo(), "settings.language_label", _tr("Its language")
        )
        for choice in LANGUAGE_LABELS:
            self.combo.add_choice(
                language_label_words(choice), choice, language_label_note(choice)
            )
        self._sync()
        self.combo.activated.connect(
            lambda _i: look.set_language_label(
                LanguageLabel(self.combo.currentData() or LanguageLabel.ON_CHANGE)
            )
        )
        self.language_label_info = InfoButton(
            _tr(
                "Default: On a change (choices: On a change, Always, Never). "
                "Controls when each caption shows its spoken language tag."
            ),
            "settings.language_label_info",
        )
        title_line(self, self.combo, expand=True, info=self.language_label_info)
        follow(self, look.subscribe, self._sync)

    def _sync(self) -> None:
        choose_data(self.combo, self._look.value.language_label)


def focus_home_control(home_page: QWidget, key: str) -> None:
    """Reach a visible Home control even after a hidden page has reflowed."""
    scroll = getattr(home_page, "page", home_page)
    names = {
        "pace": ("home.just_ended.review", "home.last_session.open", "picker.start"),
        "microphone": ("sound.mics", "sound.speakers"),
        "own_speech": ("sound.my_speech", "sound.speakers"),
    }.get(key, ("sound.speakers",))
    target = next(
        (w for n in names if (w := scroll.findChild(QWidget, n)) and w.isVisible()),
        None,
    )
    if target is None:
        return

    def land() -> None:
        if isinstance(scroll, QScrollArea):
            if (inner := scroll.widget()) and (layout := inner.layout()):
                layout.activate()
            scroll.ensureWidgetVisible(target)
        if target.focusPolicy() != Qt.FocusPolicy.NoFocus:
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    land()
    QTimer.singleShot(0, target, land)


class MandarinScriptCard(Card):
    """Mandarin Simplified/Traditional script choice inside Settings › Languages."""

    def __init__(self, session_languages: LanguagesView) -> None:
        title = _tr("Show Mandarin in")
        super().__init__(
            title,
            _tr("The characters Mandarin captions are written in, with Detect too."),
        )
        _mark_row(self, "settings.mandarin_card", title)
        self._languages = session_languages
        choices = [
            (False, _tr("Simplified ({sample})").format(sample="汉字")),
            (True, _tr("Traditional ({sample})").format(sample="漢字")),
        ]
        self.mandarin_script = named(
            Segmented(choices, session_languages.value.traditional),
            "settings.languages.mandarin_script",
            title,
        )
        self.mandarin_script.changed.connect(
            lambda on: session_languages.set_traditional(bool(on))
        )
        title_line(self, self.mandarin_script)
        follow(self, session_languages.subscribe, self.refresh)

    def refresh(self) -> None:
        self.mandarin_script.set_value(self._languages.value.traditional)

    def mandarin_words(self) -> str:
        return (
            _tr("Traditional")
            if self._languages.value.traditional
            else _tr("Simplified")
        )


class SoundLinkCard(Card):
    """Quick route to Home's Sound card inside Settings › Sessions & Recording."""

    def __init__(
        self,
        open_sound: Callable[[], None],
        mandarin_card: MandarinScriptCard | None = None,
    ) -> None:
        title = _tr("Sound and speech")
        super().__init__(title)
        _mark_row(self, "settings.listening_card", title)
        self._mandarin = mandarin_card
        self.open_sound = action_button(
            _tr("Open Sound on Home"),
            "settings.listening.open_sound",
            clicked=open_sound,
        )
        msg = _tr(
            "Speakers, microphone and your own speech live on Home, in its Sound card."
        )
        row = line(note(msg, "settings.listening.sound_note", "Dim"))
        row.add_stretch()
        row.addWidget(self.open_sound)
        self.add(row)

    @property
    def mandarin_script(self) -> Segmented | None:
        return self._mandarin.mandarin_script if self._mandarin is not None else None

    def summary(self) -> str:
        sound = _tr("Sound on Home")
        script = self._mandarin.mandarin_words() if self._mandarin else ""
        return f"{sound} · {script}" if script else sound


class SessionsExtras(QWidget):
    """Side panel default tab and truthful own-speech explanation inside
    Settings › Sessions."""

    side_panel_tab_chosen = Signal(str)
    caption_timestamp_mode_chosen = Signal(str)
    open_transcript_on_close_chosen = Signal(bool)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settings.sessions_extras")
        col = column(self, spacing=12)
        self.side_panel_row = QFrame()
        _mark_row(
            self.side_panel_row, "settings.sessions.side_panel", _tr("Side panel")
        )
        panel_col = column(self.side_panel_row, margins=(INSET, 8, INSET, 8), spacing=6)
        self.side_panel_tab = named(
            DescribedCombo(), "settings.side_panel_tab", _tr("Side panel tab")
        )
        for tab in SIDE_PANEL_TABS:
            self.side_panel_tab.add_choice(
                side_panel_tab_words(tab), tab, side_panel_tab_note(tab)
            )
        self.side_panel_tab.activated.connect(
            lambda _i: self.side_panel_tab_chosen.emit(
                str(self.side_panel_tab.currentData() or SIDE_PANEL_TABS[0])
            )
        )
        self.side_panel_info = InfoButton(
            _tr(
                "Opens beside a caption window (default tab: Saved; choices: "
                "Saved, Words, Transcript). Drag its edge to resize; each "
                "caption window keeps its own side and width."
            ),
            "settings.sessions.side_panel_info",
        )
        panel_line = line(
            label(_tr("Side panel"), "RowTitle", wrap=True),
            self.side_panel_info,
            inset=False,
        )
        panel_line.add_widget(self.side_panel_tab, stretch=1)
        side_note = _tr(
            "Drag a caption window's side panel edge to set its side and "
            "width; each window remembers its own."
        )
        fill(
            panel_col,
            panel_line,
            note(side_note, "settings.sessions.side_panel_note", "Dim"),
        )
        self.open_on_close_row = QFrame()
        open_on_close_label = _tr("Open the transcript when a caption window closes")
        _mark_row(
            self.open_on_close_row,
            "settings.sessions.open_on_close",
            open_on_close_label,
        )
        close_note = _tr(
            "Shows the session's transcript and review when you close a caption "
            "window that had lines."
        )
        self.open_transcript_on_close = SwitchRow(
            open_on_close_label, close_note, "settings.open_transcript_on_close"
        )
        self.open_transcript_on_close.switch.setChecked(True)
        self.open_transcript_on_close.switch.toggled.connect(
            self.open_transcript_on_close_chosen
        )
        fill(
            column(self.open_on_close_row, margins=(0, 4, 0, 4)),
            self.open_transcript_on_close,
        )
        self.own_speech_row, own_col, self.own_speech_info = _subrow(
            "settings.sessions.own_speech",
            _tr("Your own speech"),
            pc_or_mac(
                _tr(
                    "When you caption your own speech, those lines are labelled "
                    "You and follow Keep sessions on this PC only. Turning it "
                    "off stops sending your microphone."
                ),
                _tr(
                    "When you caption your own speech, those lines are labelled "
                    "You and follow Keep sessions on this Mac only. Turning it "
                    "off stops sending your microphone."
                ),
            ),
            "settings.sessions.own_speech_info",
        )
        own_col.addWidget(
            note(
                _tr(
                    "Lines you speak are kept in History only while Show my speech "
                    "is on, under the same Keep sessions choice."
                ),
                "settings.sessions.own_speech_note",
                "Dim",
            )
        )
        self.timestamp_mode_row = QFrame()
        _mark_row(
            self.timestamp_mode_row,
            "settings.sessions.timestamp_mode",
            _tr("Caption timestamps"),
        )
        ts_col = column(
            self.timestamp_mode_row, margins=(INSET, 8, INSET, 8), spacing=6
        )
        self.caption_timestamp_mode = named(
            DescribedCombo(),
            "settings.caption_timestamp_mode",
            _tr("Caption timestamps"),
        )
        for mode in CAPTION_TIMESTAMP_MODES:
            self.caption_timestamp_mode.add_choice(
                caption_timestamp_mode_words(mode),
                mode,
                caption_timestamp_mode_note(mode),
            )
        self.caption_timestamp_mode.activated.connect(
            lambda _i: self.caption_timestamp_mode_chosen.emit(
                str(
                    self.caption_timestamp_mode.currentData()
                    or CAPTION_TIMESTAMP_MODES[0]
                )
            )
        )
        ts_line = line(
            label(_tr("Caption timestamps"), "RowTitle", wrap=True),
            inset=False,
        )
        ts_line.add_widget(self.caption_timestamp_mode, stretch=1)
        fill(
            ts_col,
            ts_line,
            note(
                _tr("Choose local clock time, an elapsed session timer, or both."),
                "settings.sessions.timestamp_mode_note",
                "Dim",
            ),
        )
        fill(
            col,
            self.side_panel_row,
            self.timestamp_mode_row,
            self.open_on_close_row,
            self.own_speech_row,
        )

    def show_side_panel_tab(self, tab: str) -> None:
        choose_data(self.side_panel_tab, tab)

    def show_caption_timestamp_mode(self, mode: str) -> None:
        choose_data(self.caption_timestamp_mode, mode)

    def show_open_transcript_on_close(self, on: bool) -> None:
        self.open_transcript_on_close.switch.set_quietly(on)


class WordsExtras(QWidget):
    """Per-language link limits and the Readings route inside
    Settings › Words in captions."""

    readings_wanted = Signal()
    language_link_limit_chosen = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        col = column(self, spacing=10)
        self.link_limits_row, limits_col, self.link_limits_info = _subrow(
            "look.link_limits",
            _tr("Per-language link limits"),
            _tr(
                "When linking words beyond your level, set where links start per "
                "language: your level (default) or {low} to {high} commonest words."
            ).format(low=f"{min(LINKS_FROM):,}", high=f"{max(LINKS_FROM):,}"),
            "look.link_limits_info",
        )
        self._link_limits_box = column(spacing=6)
        limits_col.addLayout(self._link_limits_box)
        self.link_limit_combos: dict[str, DescribedCombo] = {}
        self.show_language_limits(())
        self.readings_row, readings_col, self.readings_info = _subrow(
            "look.words_readings",
            _tr("Readings"),
            _tr(
                "Reading lines above captions (default on for learned scripts). "
                "Each language's quick Readings switch also lives on Languages."
            ),
            "look.words_readings_info",
        )
        self.readings_summary = note("", "look.words_readings_summary", "Dim")
        self.open_readings = action_button(
            _tr("Reading options…"),
            "look.open_readings",
            clicked=self.readings_wanted.emit,
        )
        readings_line = line(self.readings_summary, inset=False)
        readings_line.add_stretch()
        readings_line.addWidget(self.open_readings)
        readings_col.addLayout(readings_line)
        fill(col, self.link_limits_row, self.readings_row)

    def event(self, event: QEvent) -> bool:
        """QLabel wraps between words. Break a longer run at grapheme boundaries."""
        handled = super().event(event)
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            note = self.findChild(QLabel, "look.link_limits_empty")
            if note is None or not note.width():
                return handled
            text = note.text().replace("\n", "")
            if text != note.text() or note.minimumSizeHint().width() > note.width():
                font, width = note.font(), note.width()
                lines = " ".join(
                    controls.wrapped(word, font, width) for word in text.split(" ")
                )
                if lines != note.text():
                    note.setAccessibleName(text)
                    note.setText(lines)
        return handled

    def show_language_limits(self, limits: Sequence[tuple[str, int | None]]) -> None:
        codes = [code for code, _ in limits]
        if codes and codes == list(self.link_limit_combos):
            for code, limit in limits:
                choose_data(self.link_limit_combos[code], limit)
            return
        clear_layout(self._link_limits_box)
        self.link_limit_combos = {}
        if not limits:
            empty = _tr(
                "Each language you add on Languages uses its own level until "
                "you pick a word limit here."
            )
            self._link_limits_box.addWidget(
                note(empty, "look.link_limits_empty", "Dim")
            )
            return
        for code, limit in limits:
            name = language_name(code)
            spoken = in_sentence(_tr("Link limit for {language}"), language=name)
            combo = named(DescribedCombo(), f"look.link_limit.{code}", spoken)
            combo.add_choice(
                _tr("Your level"),
                None,
                _tr("Starts linking past the level set on Languages (default)."),
            )
            for count in LINKS_FROM:
                combo.add_choice(
                    _trn("Past %Ln word(s)", count),
                    count,
                    _trn(
                        "Skips the %Ln commonest word(s) and links rarer words.", count
                    ),
                )
            choose_data(combo, limit)
            combo.activated.connect(
                lambda _i, c=code, b=combo: self.language_link_limit_chosen.emit(
                    c, b.currentData()
                )
            )
            row_box = QWidget()
            row = Flow(row_box)
            row.addWidget(label(name, "Dim", wrap=True))
            row.add_widget(combo, stretch=1)
            self._link_limits_box.addWidget(row_box)
            self.link_limit_combos[code] = combo

    def refresh_readings(self, look: CaptionLook) -> None:
        active = list(look.reading_lines)
        if look.japanese_reading is not JapaneseReading.OFF and "ja" not in active:
            active.append("ja")
        self.readings_summary.setText(
            _trn("%n reading script(s) on", len(active))
            if active
            else _tr("All readings off")
        )
