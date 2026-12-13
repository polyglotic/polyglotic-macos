"""The overview's compact links to Settings groups."""

from collections.abc import Callable, Sequence

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QResizeEvent, QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.levels import LINKS_FROM
from polyglotic_desktop.core.listening.display import JapaneseReading, LanguageLabel
from polyglotic_desktop.ui_next import controls, glyphs, style
from polyglotic_desktop.ui_next.controls import INSET, Card, Flow, Row, Segmented, label
from polyglotic_desktop.ui_next.explain import DescribedCombo, InfoButton
from polyglotic_desktop.ui_next.languages import in_sentence, language_name
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LanguagesView, LookView

GROUP_ICON_SIZE = 18
"""Logical pixels (16–20), keeping the icons smaller than the labels."""
GROUP_NAME_WIDTH = 168
"""Logical pixels at base text size (150–220), leaving space for summaries."""
GROUP_ROW_GAP = 12
"""Logical pixels (8–16), matching the mock's four-column spacing."""
GROUP_ROW_INSET = 8
"""Logical pixels (6–10), an inset within the hover area."""


class _Summary(QLabel):
    """A group's summary on one line, cut with "…" where it's too long; the
    whole of it goes to `cut` then, for the button's tooltip - and "" when
    it all shows, as no tooltip repeats what's shown (1013)."""

    def __init__(self, cut: Callable[[str], None]) -> None:
        super().__init__()
        self.setObjectName("settings.group.summary")
        self.setProperty("role", "Faint")
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.full = ""
        self._cut = cut

    def refresh(self) -> None:
        shown = self.fontMetrics().elidedText(
            self.full, Qt.TextElideMode.ElideRight, self.width()
        )
        self.setText(shown)
        self._cut(self.full if shown != self.full else "")

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.refresh()


class SettingsGroupButton(QPushButton):
    """A single mouse and keyboard target with a shared four-column layout."""

    def __init__(self, key: str, title: str, glyph: glyphs.Glyph) -> None:
        super().__init__()
        self.setObjectName(f"settings.group.{key}")
        self.setAccessibleName(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("kind", "ghost")
        self.setProperty("settingsGroup", True)
        self._glyph = glyph
        self._icon = QLabel()
        self._name = label(title, "RowTitle", wrap=True, copyable=False)
        self._name.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        self._summary = _Summary(self.setToolTip)
        self._chevron = QLabel()
        row = QHBoxLayout(self)
        row.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        row.setContentsMargins(
            GROUP_ROW_INSET, GROUP_ROW_INSET, GROUP_ROW_INSET, GROUP_ROW_INSET
        )
        row.setSpacing(GROUP_ROW_GAP)
        for part in (self._icon, self._name, self._summary, self._chevron):
            part.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(part)
        row.setStretch(2, 1)
        self._styled = False
        self._name.setFixedWidth(style.px(GROUP_NAME_WIDTH))

    def set_summary(self, text: str) -> None:
        if self.accessibleDescription() == text:
            return
        self.setAccessibleDescription(text)
        self._summary.full = text
        self._summary.refresh()

    def _apply_style(self) -> None:
        self._styled = True
        self._name.setFixedWidth(style.px(GROUP_NAME_WIDTH))
        ink = style.current()["TEXT_DIM"]
        for view, glyph in (
            (self._icon, self._glyph),
            (self._chevron, glyphs.Glyph.CHEVRON_RIGHT),
        ):
            view.setPixmap(
                glyphs.icon(glyph, ink, GROUP_ICON_SIZE).pixmap(GROUP_ICON_SIZE)
            )
        self._summary.refresh()

    def showEvent(self, event: QShowEvent) -> None:
        if not self._styled:
            self._apply_style()
        super().showEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self._apply_style()


def _tr(text: str) -> str:
    return QApplication.translate("Settings", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Settings", text, None, n)


def _subrow(
    name: str, title: str, info_text: str, info_name: str
) -> tuple[QFrame, QVBoxLayout, InfoButton]:
    frame = QFrame()
    frame.setObjectName(name)
    frame.setProperty("settingsRow", True)
    frame.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    frame.setAccessibleName(title)
    col = QVBoxLayout(frame)
    col.setContentsMargins(INSET, 8, INSET, 8)
    col.setSpacing(6)
    head = Flow()
    head.addWidget(label(title, "RowTitle", wrap=True))
    info = InfoButton(info_text, info_name)
    head.addWidget(info)
    col.addLayout(head)
    return frame, col, info


SIDE_PANEL_TABS = ("saved", "words", "transcript")
"""Which tab the caption side panel opens on (default: "saved"; 3 tabs)."""


def interface_language_note(code: str) -> str:
    """Beside-list explanation for Everyday's App language menu (PARITY row 44)."""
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
    """Short choice name for Sessions' Side panel tab menu (PARITY row 47)."""
    return {
        "saved": _tr("Saved"),
        "words": _tr("Words"),
        "transcript": _tr("Transcript"),
    }.get(tab, _tr("Saved"))


def side_panel_tab_note(tab: str) -> str:
    """Beside-list explanation for Sessions' Side panel tab menu (PARITY row 47)."""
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
"""Its language choices, in mock order (PARITY row 57)."""


def language_label_words(choice: LanguageLabel) -> str:
    """Short choice name for Look's Its language menu (PARITY row 57)."""
    return {
        LanguageLabel.ON_CHANGE: _tr("On a change"),
        LanguageLabel.ALWAYS: _tr("Always"),
        LanguageLabel.NEVER: _tr("Never"),
    }[choice]


def language_label_note(choice: LanguageLabel) -> str:
    """Beside-list description for Look's Its language menu (PARITY row 57)."""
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
    """Look's three-way caption language label row (PARITY row 57)."""

    def __init__(self, look: LookView, parent: QWidget | None = None) -> None:
        super().__init__(_tr("Its language"), parent=parent)
        self._look = look
        self.combo = DescribedCombo()
        self.combo.setObjectName("settings.language_label")
        self.combo.setAccessibleName(_tr("Its language"))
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
        assert self.title is not None
        self.column.removeWidget(self.title)
        line = Flow()
        line.setContentsMargins(INSET, 0, INSET, 0)
        line.addWidget(self.title)
        line.addWidget(self.language_label_info)
        line.add_widget(self.combo, stretch=1)
        self.column.insertLayout(0, line)
        stop = look.subscribe(self._sync)
        self.destroyed.connect(lambda *_: stop())

    def _sync(self) -> None:
        index = max(0, self.combo.findData(self._look.value.language_label))
        blocked = self.combo.blockSignals(True)
        self.combo.setCurrentIndex(index)
        self.combo.blockSignals(blocked)


def focus_home_sound(home_page: QWidget, key: str = "speakers") -> bool:
    """Scroll Home to its Sound card and focus the requested control without
    modifying Home (PARITY row 58)."""
    scroll = getattr(home_page, "page", home_page)
    target_names = {
        "speakers": "sound.speakers",
        "microphone": "sound.mics",
        "own_speech": "sound.my_speech",
    }
    wanted = target_names.get(key, "sound.speakers")
    target = scroll.findChild(QWidget, wanted) or scroll.findChild(
        QWidget, "sound.speakers"
    )
    if target is None:
        return False

    def land() -> None:
        if isinstance(scroll, QScrollArea):
            inner = scroll.widget()
            if inner is not None and (layout := inner.layout()) is not None:
                layout.activate()
            scroll.ensureWidgetVisible(target)
        if target.focusPolicy() != Qt.FocusPolicy.NoFocus:
            target.setFocus(Qt.FocusReason.OtherFocusReason)

    land()
    QTimer.singleShot(0, target, land)
    return True


class ListeningCard(Card):
    """Settings › Listening: route to Home's Sound card and Mandarin script
    choice (PARITY row 58; Presets, Timing and Video stay cut)."""

    def __init__(
        self,
        open_sound: Callable[[], None],
        session_languages: LanguagesView | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(_tr("Sound and speech"), parent=parent)
        self.setObjectName("settings.listening_card")
        self.setProperty("settingsRow", True)
        self._languages = session_languages
        self.open_sound = QPushButton(_tr("Open Sound on Home"))
        self.open_sound.setObjectName("settings.listening.open_sound")
        self.open_sound.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_sound.clicked.connect(open_sound)
        sound_row = Flow()
        sound_row.setContentsMargins(INSET, 0, INSET, 0)
        sound_copy = label(
            _tr(
                "Speakers, microphone and your own speech live on Home, in its Sound card."
            ),
            "Dim",
            wrap=True,
        )
        sound_copy.setObjectName("settings.listening.sound_note")
        sound_row.addWidget(sound_copy)
        sound_row.add_stretch()
        sound_row.addWidget(self.open_sound)
        self.add(sound_row)

        self.mandarin_script: Segmented | None = None
        if session_languages is not None:
            self.mandarin_script = Segmented(
                [
                    (False, _tr("Simplified ({sample})").format(sample="汉字")),
                    (True, _tr("Traditional ({sample})").format(sample="漢字")),
                ],
                session_languages.value.traditional,
            )
            self.mandarin_script.setObjectName("settings.listening.mandarin_script")
            self.mandarin_script.setAccessibleName(_tr("Show Mandarin in"))
            self.mandarin_script.changed.connect(
                lambda on: session_languages.set_traditional(bool(on))
            )
            self.add(
                Row(
                    _tr("Show Mandarin in"),
                    _tr(
                        "The characters Mandarin captions are written in, with "
                        "Detect too."
                    ),
                    self.mandarin_script,
                )
            )
            stop = session_languages.subscribe(self.refresh)
            self.destroyed.connect(lambda *_: stop())

        self.pace_row = QFrame()
        self.pace_row.setObjectName("settings.listening.pace")
        self.pace_row.setProperty("settingsRow", True)
        self.pace_row.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.pace_row.setAccessibleName(_tr("Speaking pace"))
        pace_col = QVBoxLayout(self.pace_row)
        pace_col.setContentsMargins(INSET, 8, INSET, 8)
        pace_col.setSpacing(4)
        pace_head = Flow()
        pace_head.addWidget(label(_tr("Speaking pace"), "RowTitle", wrap=True))
        self.pace_info = InfoButton(
            _tr(
                "Measured in words per minute (wpm; default on for session "
                "summaries). Live caption pace display is kept on hold "
                "pending confirmation."
            ),
            "settings.listening.pace_info",
        )
        pace_head.addWidget(self.pace_info)
        pace_col.addLayout(pace_head)
        pace_note = label(
            _tr(
                "Tracked in words per minute (wpm) for session summaries; live "
                "caption pace display is held while its format is confirmed."
            ),
            "Dim",
            wrap=True,
        )
        pace_note.setObjectName("settings.listening.pace_note")
        pace_col.addWidget(pace_note)
        self.add(self.pace_row)

    def refresh(self) -> None:
        if self._languages is not None and self.mandarin_script is not None:
            self.mandarin_script.set_value(self._languages.value.traditional)

    def mandarin_words(self) -> str:
        if self._languages is None:
            return ""
        return (
            _tr("Traditional")
            if self._languages.value.traditional
            else _tr("Simplified")
        )

    def summary(self) -> str:
        sound = _tr("Sound on Home")
        script = self.mandarin_words()
        return f"{sound} · {script}" if script else sound


class SessionsExtras(QWidget):
    """Side panel default tab and truthful own-speech explanation inside
    Settings › Sessions (PARITY row 47; call copy stays cut per RULES #34)."""

    side_panel_tab_chosen = Signal(str)

    def __init__(
        self,
        open_own_speech: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("settings.sessions_extras")
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)

        self.side_panel_row = QFrame()
        self.side_panel_row.setObjectName("settings.sessions.side_panel")
        self.side_panel_row.setProperty("settingsRow", True)
        self.side_panel_row.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.side_panel_row.setAccessibleName(_tr("Side panel"))
        panel_col = QVBoxLayout(self.side_panel_row)
        panel_col.setContentsMargins(INSET, 8, INSET, 8)
        panel_col.setSpacing(6)
        self.side_panel_tab = DescribedCombo()
        self.side_panel_tab.setObjectName("settings.side_panel_tab")
        self.side_panel_tab.setAccessibleName(_tr("Side panel tab"))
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
        panel_line = Flow()
        panel_line.addWidget(label(_tr("Side panel"), "RowTitle", wrap=True))
        panel_line.addWidget(self.side_panel_info)
        panel_line.add_widget(self.side_panel_tab, stretch=1)
        panel_col.addLayout(panel_line)
        panel_note = label(
            _tr(
                "Drag a caption window's side panel edge to set its side and "
                "width; each window remembers its own."
            ),
            "Dim",
            wrap=True,
        )
        panel_note.setObjectName("settings.sessions.side_panel_note")
        panel_col.addWidget(panel_note)
        column.addWidget(self.side_panel_row)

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
        own_row = Flow()
        own_note = label(
            _tr(
                "Lines you speak are kept in History only while Show my speech "
                "is on, under the same Keep sessions choice."
            ),
            "Dim",
            wrap=True,
        )
        own_note.setObjectName("settings.sessions.own_speech_note")
        own_row.addWidget(own_note)
        own_row.add_stretch()
        self.open_sound = QPushButton(_tr("Open Sound on Home"))
        self.open_sound.setObjectName("settings.sessions.open_sound")
        self.open_sound.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_sound.clicked.connect(open_own_speech)
        own_row.addWidget(self.open_sound)
        own_col.addLayout(own_row)
        column.addWidget(self.own_speech_row)

    def show_side_panel_tab(self, tab: str) -> None:
        index = max(0, self.side_panel_tab.findData(tab))
        blocked = self.side_panel_tab.blockSignals(True)
        self.side_panel_tab.setCurrentIndex(index)
        self.side_panel_tab.blockSignals(blocked)


class WordsExtras(QWidget):
    """Per-language link limits, Readings route and New words row inside
    Settings › Words in captions (PARITY row 55)."""

    readings_wanted = Signal()
    language_link_limit_chosen = Signal(str, object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(10)
        self.link_limits_row, limits_col, self.link_limits_info = _subrow(
            "look.link_limits",
            _tr("Per-language link limits"),
            _tr(
                "When linking words beyond your level, set where links start per "
                "language: your level (default) or {low} to {high} commonest words."
            ).format(low=f"{min(LINKS_FROM):,}", high=f"{max(LINKS_FROM):,}"),
            "look.link_limits_info",
        )
        self._link_limits_box = QVBoxLayout()
        self._link_limits_box.setContentsMargins(0, 0, 0, 0)
        self._link_limits_box.setSpacing(6)
        limits_col.addLayout(self._link_limits_box)
        self.link_limit_combos: dict[str, DescribedCombo] = {}
        self.show_language_limits(())
        column.addWidget(self.link_limits_row)
        self.readings_row, readings_col, self.readings_info = _subrow(
            "look.words_readings",
            _tr("Readings"),
            _tr(
                "Reading lines above captions (default on for learned scripts). "
                "Each language's quick Readings switch also lives on Languages."
            ),
            "look.words_readings_info",
        )
        readings_line = Flow()
        self.readings_summary = label("", "Dim", wrap=True)
        self.readings_summary.setObjectName("look.words_readings_summary")
        readings_line.addWidget(self.readings_summary)
        readings_line.add_stretch()
        self.open_readings = QPushButton(_tr("Reading options…"))
        self.open_readings.setObjectName("look.open_readings")
        self.open_readings.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_readings.clicked.connect(self.readings_wanted)
        readings_line.addWidget(self.open_readings)
        readings_col.addLayout(readings_line)
        column.addWidget(self.readings_row)
        self.new_words_row, new_col, self.new_words_info = _subrow(
            "look.new_words",
            _tr("New words"),
            _tr(
                "Tracks unfamiliar words against your level (default: on via "
                "Words beyond your level). Older profiles' saved choice is kept "
                "on disk pending confirmation."
            ),
            "look.new_words_info",
        )
        new_note = label(
            _tr(
                "Unfamiliar words appear in the side panel's Words tab and in "
                "History; choose Words beyond your level to focus links on them."
            ),
            "Dim",
            wrap=True,
        )
        new_note.setObjectName("look.new_words_note")
        new_col.addWidget(new_note)
        column.addWidget(self.new_words_row)

    def event(self, event: QEvent) -> bool:
        """QLabel wraps between words. Break a longer run at grapheme boundaries."""
        handled = super().event(event)
        if event.type() in (QEvent.Type.Resize, QEvent.Type.LayoutRequest):
            for name in ("look.link_limits_empty", "look.new_words_note"):
                note = self.findChild(QLabel, name)
                if note is None or not note.width():
                    continue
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
                combo = self.link_limit_combos[code]
                index = max(0, combo.findData(limit))
                blocked = combo.blockSignals(True)
                combo.setCurrentIndex(index)
                combo.blockSignals(blocked)
            return
        while self._link_limits_box.count():
            old = self._link_limits_box.takeAt(0)
            if old is not None and (widget := old.widget()) is not None:
                widget.hide()
                widget.deleteLater()
        self.link_limit_combos = {}
        if not limits:
            note = label(
                _tr(
                    "Each language you add on Languages uses its own level until "
                    "you pick a word limit here."
                ),
                "Dim",
                wrap=True,
            )
            note.setObjectName("look.link_limits_empty")
            self._link_limits_box.addWidget(note)
            return
        for code, limit in limits:
            name = language_name(code)
            combo = DescribedCombo()
            combo.setObjectName(f"look.link_limit.{code}")
            combo.setAccessibleName(
                in_sentence(_tr("Link limit for {language}"), language=name)
            )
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
                        "Skips the %Ln commonest word(s) and links rarer words.",
                        count,
                    ),
                )
            combo.setCurrentIndex(max(0, combo.findData(limit)))
            combo.activated.connect(
                lambda _i, c=code, b=combo: self.language_link_limit_chosen.emit(
                    c, b.currentData()
                )
            )
            line = QWidget()
            row = Flow(line)
            row.addWidget(label(name, "Dim", wrap=True))
            row.add_widget(combo, stretch=1)
            self._link_limits_box.addWidget(line)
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
