"""The shared panels - Languages and the look's groups (Word links,
Readings) - each one widget class bound to one view
(`views.panels`), usable in any container: Settings > Captions, a
transcript's rail.

A panel draws its view's value and hands the learner's changes to it;
every panel bound to the same view shows a change at once (it's told
through `subscribe`, and stops being told when it goes).

- **Languages:** "This window" (its language - or
  Original only - and Show my speech here) only in a transcript's rail,
  otherwise one line saying each window picks its own; Spoken language;
  When they already speak the window's language (its second language, named by the
  window's), a row per language in use.
  Settings > Captions shows it as **Speech**, without what's learned (the
  Learning page's).
- **Word links:** which words get links, and how links are drawn, in Settings.
- **Readings:** which scripts get a reading line, Pinyin or Zhuyin, and
  Japanese readings with its dictionary.

Settings keeps the fixed appearance defaults on disk (desktop decision 0306).
A caption window's "All caption settings…" opens Word links in Settings.

In Settings each setting has its line under its name (`notes`); in a
transcript's narrow rail, on hover. No stylesheet of their own: the
window they're in dresses them (`style.stylesheet`), so they take its
theme.
"""

from collections.abc import Callable, Sequence
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QHBoxLayout,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.lexicon.pack_download import Step
from polyglotic_desktop.core.lexicon.readings import RESPELLED_WORD_LIMIT
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    ReadingSystem,
    WordLinks,
)
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.explain import DescribedCombo, InfoButton
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import (
    INSET,
    Card,
    Combo,
    Flow,
    Row,
    Segmented,
    SwitchButton,
    SwitchRow,
    WrapCheckBox,
    label,
)
from polyglotic_desktop.ui_next.kit.languages import (
    in_sentence,
    language_name,
    not_offered_note,
    target_languages,
)
from polyglotic_desktop.ui_next.settings_accordion import NestedCollapsible
from polyglotic_desktop.ui_next.settings_groups import WordsExtras
from polyglotic_desktop.ui_next.spoken_list import SpokenPicker
from polyglotic_desktop.ui_next.views.caption_window import ORIGINAL_ONLY
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadingsView,
    LanguagesView,
    LookView,
    Shared,
    WindowLanguageView,
)


def _tr(text: str) -> str:
    return QApplication.translate("Panels", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("Panels", text, None, n)


def _row(layout: QHBoxLayout | QVBoxLayout, widget: QWidget) -> QHBoxLayout:
    """`widget` at the left of a row of its own (it keeps its own width)."""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(widget)
    row.addStretch(1)
    layout.addLayout(row)
    return row


class Panel(Card):
    """A card bound to views: refreshed when any of them changes, and
    unbound when it goes."""

    def bind(self, *views: Shared[Any]) -> None:
        stops = [view.subscribe(self._changed) for view in views]
        self.destroyed.connect(lambda *_: [stop() for stop in stops])

    def _changed(self) -> None:
        with spans.span("panels.refresh"):
            self.refresh()

    def refresh(self) -> None:
        raise NotImplementedError


# -- Languages -------------------------------------------------------------------------


class LanguagesPanel(Panel):
    """The session's languages; with `window`, its transcript's "This
    window" rows too. `speech`: Settings > Captions' Speech - without
    what's learned (the Learning page's) or live translation (Timing's)."""

    def __init__(
        self,
        session: LanguagesView,
        window: WindowLanguageView | None = None,
        parent: QWidget | None = None,
        speech: bool = False,
    ) -> None:
        super().__init__(_tr("Speech") if speech else _tr("Languages"), parent=parent)
        self.setObjectName("Card")
        self.session = session
        self.this_window = window
        value = session.value

        self.translate_into: QComboBox | None = None
        self.show_mic: SwitchButton | None = None
        if window is None:
            self.add(
                label(
                    _tr(
                        "Each caption window picks its own language, or Original "
                        "only, and whether your speech shows in it."
                    ),
                    "Dim",
                    wrap=True,
                )
            )
        else:
            self._this_window(window)
            # after the window's own two rows, the rest is every window's
            self.add(label(_tr("Every caption window").upper(), "SectionLabel"))

        # every language the speech model hears, findable by name, the
        # recent ones first (`spoken_list`)
        self.spoken = SpokenPicker(
            value.spoken, recent=lambda: session.value.recent_spoken
        )
        self.spoken.changed.connect(lambda v: session.set_spoken(str(v) if v else None))
        spoken = Row(
            _tr("Spoken language"),
            _tr(
                "Detect finds the language each time someone speaks, and handles "
                "mixed talk. Name it and every caption is heard as that language: "
                "steadier for an app that speaks one, but a line in another may "
                "come out wrong."
            ),
            self.spoken,
        )
        self.add(spoken)

        # songs mode for music players on Detect, under what it depends on
        # (decision 0287): Settings' half of the switch a
        # music player's window offers
        self.lyrics: SwitchButton | None = None
        if speech:
            lyrics = SwitchRow(
                _tr("Lyrics in music players"),
                _tr(
                    "Captions singing in Spotify and other music players whose "
                    "spoken language is Detect. Their sound is sent even without "
                    "speech, a few seconds at a time. Off: only speech is sent."
                ),
                "languages.lyrics",
            )
            self.lyrics = lyrics.switch
            self.lyrics.set_quietly(value.lyrics)
            self.lyrics.toggled.connect(session.set_lyrics)
            self.add(lyrics)

        # beside the language it's about: Mandarin's script, converted on
        # this PC - with Detect too (decision 0164)
        self.mandarin_script = Segmented(
            [
                (False, _tr("Simplified ({sample})").format(sample="汉字")),
                (True, _tr("Traditional ({sample})").format(sample="漢字")),
            ],
            value.traditional,
        )
        self.mandarin_script.setObjectName("languages.mandarin_script")
        self.mandarin_script.changed.connect(
            lambda on: session.set_traditional(bool(on))
        )
        self.mandarin_row = Row(
            _tr("Show Mandarin in"),
            _tr(
                "The characters Mandarin captions are written in, with Detect too. "
                "Lookups, transcripts, copies and Anki use the same. Translations "
                "into Chinese keep the script you translate into."
            ),
            self.mandarin_script,
        )
        self.add(self.mandarin_row)

        self.second_box = QWidget()
        self.second_rows = QVBoxLayout(self.second_box)
        self.second_rows.setContentsMargins(0, 0, 0, 0)
        self.second_rows.setSpacing(6)
        self.second: dict[str, QComboBox] = {}
        self._in_use: tuple[str, ...] | None = None
        self.add(
            Row(
                # Use the same language label as the caption window.
                _tr("Lines already in a window's language"),
                _tr(
                    "They aren't translated there unless you pick a second "
                    "language for them."
                ),
                self.second_box,
            )
        )

        self.bind(session, *([window] if window is not None else []))
        self.refresh()

    def _this_window(self, window: WindowLanguageView) -> None:
        self.window_title = label("", "SectionLabel")
        self.add(self.window_title)
        box = Combo()
        box.setObjectName("languages.translate_into")
        box.setAccessibleName(_tr("Translate into"))
        box.addItem(_tr("Original only (no translation)"), ORIGINAL_ONLY)
        for code in target_languages():
            box.addItem(language_name(str(code)), str(code))
        box.currentIndexChanged.connect(
            lambda _: window.set_translate_into(str(box.currentData()))
        )
        self.translate_into = box
        self.add(Row(_tr("Translate into"), not_offered_note(), box))
        mic = SwitchRow(
            _tr("Show my speech here"),
            _tr("Your mic is sent for your captions only while this is on."),
            "languages.show_mic",
        )
        self.show_mic = mic.switch
        self.show_mic.set_quietly(window.value.show_mic)
        self.show_mic.toggled.connect(window.set_show_mic)
        self.add(mic)

    def refresh(self) -> None:
        value = self.session.value
        self.spoken.set_value(value.spoken)
        self.mandarin_script.set_value(value.traditional)
        # only where Mandarin can be heard: Detect, or Mandarin named
        self.mandarin_row.setHidden(value.spoken not in (None, "zh"))
        if self.lyrics is not None:
            self.lyrics.set_quietly(value.lyrics)
        if value.in_use != self._in_use:
            self._second_rows(value.in_use)
        for target, box in self.second.items():
            index = max(0, box.findData(value.second_languages.get(target)))
            if index != box.currentIndex():
                blocked = box.blockSignals(True)
                box.setCurrentIndex(index)
                box.blockSignals(blocked)
        if self.this_window is not None and self.translate_into is not None:
            own = self.this_window.value
            self.window_title.setText(
                _tr("This window - {app}").format(app=own.label).upper()
            )
            box = self.translate_into
            index = max(0, box.findData(own.translate_into))
            if index != box.currentIndex():
                blocked = box.blockSignals(True)
                box.setCurrentIndex(index)
                box.blockSignals(blocked)
            if self.show_mic is not None:
                self.show_mic.set_quietly(own.show_mic)

    def _second_rows(self, in_use: tuple[str, ...]) -> None:
        """A row for each language in use - rebuilt only when they change."""
        self._in_use = in_use
        while self.second_rows.count():
            old = self.second_rows.takeAt(0)
            widget = old.widget() if old is not None else None
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self.second = {}
        if not in_use:
            self.second_rows.addWidget(
                label(
                    _tr(
                        "Add an app on Home first: each caption window's language "
                        "gets a row here."
                    ),
                    "Faint",
                    wrap=True,
                )
            )
        for target in in_use:
            box = Combo()
            box.setObjectName(f"languages.second.{target}")
            box.setAccessibleName(
                in_sentence(
                    _tr(
                        "For windows translating into {language}, translate "
                        "{language} lines into"
                    ),
                    language=language_name(target),
                )
            )
            box.addItem(_tr("None"), None)
            for code in target_languages():
                if code != target:
                    box.addItem(language_name(str(code)), str(code))
            box.setMinimumWidth(style.px(160))
            box.currentIndexChanged.connect(
                lambda _, b=box, t=target: self.session.set_second(t, b.currentData())
            )
            line = QWidget()
            row = QVBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(3)
            row.addWidget(
                label(
                    # Group windows by their translation language.
                    in_sentence(
                        _tr(
                            "For windows translating into {language}, translate "
                            "{language} lines into:"
                        ),
                        language=language_name(target),
                    ),
                    "Dim",
                    wrap=True,
                )
            )
            _row(row, box)
            self.second_rows.addWidget(line)
            self.second[target] = box
        # made after the panel: Tab reaches them where they are, under
        # Spoken language and Show Mandarin in, not after the panel's end
        before: QWidget = self.mandarin_script.buttons[-1]
        for second in self.second.values():
            QWidget.setTabOrder(before, second)
            before = second


# -- Look ------------------------------------------------------------------------------


class _LookGroup(Panel):
    """A group of the look's settings, bound to the one `LookView`.
    `notes`: each setting's line under its name (Settings > Captions);
    without, it's said on hover only (a transcript's narrow rail)."""

    def __init__(
        self,
        title: str,
        view: LookView,
        notes: bool,
        subtitle: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(title, subtitle, parent=parent)
        self.view = view
        self.notes = notes

    def _row(self, title: str, line: str, control: QWidget) -> Row:
        row = Row(title, line if self.notes else "", control, tip=line)
        self.add(row)
        return row

    def _switch(
        self,
        name: str,
        title: str,
        line: str,
        then: Callable[[bool], None],
    ) -> SwitchButton:
        row = SwitchRow(title, line if self.notes else "", f"look.{name}", line)
        row.switch.toggled.connect(then)
        self.add(row)
        return row.switch


class WordLinksPanel(_LookGroup):
    """Global word-link coverage, style, per-language limits and the
    Readings route."""

    readings_wanted = Signal()
    language_link_limit_chosen = Signal(str, object)

    def __init__(
        self,
        view: LookView,
        notes: bool = False,
        parent: QWidget | None = None,
        *,
        collapsible: bool = False,
    ) -> None:
        super().__init__(_tr("Word links"), view, notes, parent=parent)
        self._collapsible = collapsible
        value = view.value
        title = _tr("Which words are linked")
        self.coverage_info = InfoButton(
            _tr(
                "Default: Every word with Arrows (on by default). Choose Words "
                "beyond your level to link only unfamiliar words, or Off."
            ),
            "look.word_link_coverage_info",
        )
        assert self.title is not None
        self.column.removeWidget(self.title)
        top = Flow()
        top.setContentsMargins(INSET, 0, INSET, 0)
        top.addWidget(self.title)
        top.addWidget(self.coverage_info)
        self.column.insertLayout(0, top)
        self.coverage = Segmented(
            [
                (LinkChoice.EVERY, _tr("Every word")),
                (LinkChoice.PAST_KNOWN, _tr("Words beyond your level")),
                (LinkChoice.OFF, _tr("Off")),
            ],
            value.word_link_coverage,
        )
        self.coverage.setObjectName("look.word_link_coverage")
        self.coverage.setAccessibleName(title)
        self.coverage.changed.connect(
            lambda chosen: view.set_word_link_coverage(LinkChoice(chosen))
        )
        coverage_note = _tr(
            "When linking words beyond your level, each language uses its own level."
        )
        coverage_row = Row(
            title, coverage_note if self.notes else "", self.coverage, tip=coverage_note
        )
        self.word_links = Segmented(
            [
                (WordLinks.OFF, _tr("Off")),
                (WordLinks.HOVER, _tr("On hover")),
                (WordLinks.COLOURS, _tr("Underline")),
                (WordLinks.ARROWS, _tr("Arrows")),  # its curves back
            ],
            value.word_links,
        )
        self.word_links.setObjectName("look.word_links")
        self.word_links.changed.connect(lambda v: view.set_word_links(WordLinks(v)))
        style_note = _tr(
            "Word links connect matching words in the original and translation. "
            "They appear on hover, with underlines or with arrows."
        )
        style_row = Row(
            _tr("Style"),
            style_note if self.notes else "",
            self.word_links,
            tip=style_note,
        )
        self.colour_original = WrapCheckBox(_tr("Colour original text"))
        self.colour_translation = WrapCheckBox(_tr("Colour translations"))
        #: Use each linked word's colour for the pronunciation text above it.
        self.colour_readings = WrapCheckBox(_tr("Colour readings"))
        colour_boxes = (
            ("original", self.colour_original),
            ("translation", self.colour_translation),
            ("reading", self.colour_readings),
        )
        for key, box in colour_boxes:
            box.setObjectName(f"look.colour_{key}_links")
            box.clicked.connect(self._choose_colours)
        self._extras = WordsExtras()
        self._extras.readings_wanted.connect(self.readings_wanted)
        self._extras.language_link_limit_chosen.connect(self.language_link_limit_chosen)
        self.link_limits_row = self._extras.link_limits_row
        self.link_limits_info = self._extras.link_limits_info
        self.readings_row = self._extras.readings_row
        self.readings_info = self._extras.readings_info
        self.readings_summary = self._extras.readings_summary
        self.open_readings = self._extras.open_readings
        self.style_sub: NestedCollapsible | None = None
        self.limits_sub: NestedCollapsible | None = None
        if collapsible:
            self.style_sub = NestedCollapsible(
                "word_links_style", _tr("Word links & colours")
            )
            for item in (coverage_row, style_row, *(box for _, box in colour_boxes)):
                self.style_sub.add_widget(item)
            self.limits_sub = NestedCollapsible(
                "link_limits",
                QApplication.translate("Settings", "Per-language link limits"),
            )
            if (extras_layout := self._extras.layout()) is not None:
                extras_layout.removeWidget(self.readings_row)
            self.limits_sub.add_widget(self._extras)
            self.style_sub.toggled.connect(
                lambda on: self._on_sub_toggled("word_links_style", on)
            )
            self.limits_sub.toggled.connect(
                lambda on: self._on_sub_toggled("link_limits", on)
            )
            self.style_sub.set_expanded(True)
            for part in (self.style_sub, self.limits_sub, self.readings_row):
                self.add(part)
        else:
            for item in (
                coverage_row,
                style_row,
                *(box for _, box in colour_boxes),
                self._extras,
            ):
                self.add(item)
        self.bind(view)
        self.refresh()

    def _on_sub_toggled(self, key: str, expanded: bool) -> None:
        if not expanded:
            return
        other = self.limits_sub if key == "word_links_style" else self.style_sub
        if other is not None:
            other.set_expanded(False)

    def expand_sub(self, key: str) -> None:
        """Expand one nested collapsible inside Words in captions, collapsing the other."""
        if self.style_sub is None or self.limits_sub is None:
            return
        self.style_sub.set_expanded(key == "word_links_style")
        self.limits_sub.set_expanded(key == "link_limits")

    def expanded_sub(self) -> str:
        if self.style_sub is not None and self.style_sub.is_expanded():
            return "word_links_style"
        if self.limits_sub is not None and self.limits_sub.is_expanded():
            return "link_limits"
        return ""

    @property
    def link_limit_combos(self) -> dict[str, DescribedCombo]:
        return self._extras.link_limit_combos

    def show_language_limits(self, limits: Sequence[tuple[str, int | None]]) -> None:
        self._extras.show_language_limits(limits)
        if self.limits_sub is not None:
            custom = sum(1 for _code, lim in limits if lim is not None)
            self.limits_sub.set_summary(
                _trn("%n custom", custom)
                if custom
                else QApplication.translate("Settings", "Your level")
            )

    def _choose_colours(self) -> None:
        self.view.set_link_colours(
            self.colour_original.isChecked(),
            self.colour_translation.isChecked(),
            self.colour_readings.isChecked(),
        )

    def refresh(self) -> None:
        look = self.view.value
        self.coverage.set_value(look.word_link_coverage)
        self.word_links.set_value(look.word_links)
        self.colour_original.setChecked(look.said_in_link_colours)
        self.colour_translation.setChecked(look.translation_in_link_colours)
        self.colour_readings.setChecked(look.readings_in_link_colours)
        self._extras.refresh_readings(look)
        if self.style_sub is not None:
            if (
                look.word_links is WordLinks.OFF
                or look.word_link_coverage is LinkChoice.OFF
            ):
                summary = _tr("Off")
            else:
                button = self.word_links.button_for(look.word_links)
                summary = button.text() if button is not None else ""
            self.style_sub.set_summary(summary)


class ReadingLinesPanel(_LookGroup):
    """Choose readings by language for both original and translated rows.
    Japanese combines the script choice and on/off state in one control."""

    def __init__(
        self,
        view: LookView,
        notes: bool = False,
        parent: QWidget | None = None,
        japanese_readings: JapaneseReadingsView | None = None,
    ) -> None:
        #: Settings > Readings: the card of reading lines over captions - pinyin above Chinese, Jyutping above Cantonese, furigana above Japanese, stress marks over Russian, romanization above Korean and Hindi, a respelling above English
        super().__init__(_tr("Readings"), view, notes, parent=parent)
        self.setProperty("settingsRow", True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        value = view.value
        self.chinese = self._switch(
            "reading_zh",
            _tr("Pinyin above Chinese"),
            _tr(
                "A small syllable over each Chinese character, in what was said "
                "and in translations into Chinese. Copying and lookups leave it "
                "out."
            ),
            lambda on: view.set_reading_line("zh", on),
        )
        chinese_row = self.chinese.parentWidget()
        assert isinstance(chinese_row, SwitchRow)
        # SwitchRow's side insets otherwise take this note just beyond the
        # readable measure with Segoe UI (about 82 characters on one line).
        # Leave room for its natural word breaks while keeping it below the
        # lab's 80-character limit on every native font.
        chinese_row.detail.setMaximumWidth(round(chinese_row.detail.measure() * 1.2))
        self.reading_system = Segmented(
            [
                (ReadingSystem.PINYIN, _tr("Pinyin")),
                (ReadingSystem.ZHUYIN, _tr("Zhuyin")),
            ],
            value.reading_system,
        )
        self.reading_system.setObjectName("look.reading_system")
        self.reading_system.changed.connect(
            lambda v: view.set_reading_system(ReadingSystem(v))
        )
        self._row(
            _tr("Chinese readings in"),
            _tr(
                "Zhuyin (bopomofo, ㄅㄆㄇㄈ) is how readers in Taiwan learn the sounds: "
                "the same readings as pinyin, in its symbols and tone marks."
            ),
            self.reading_system,
        )
        self.cantonese = self._switch(
            "reading_yue",
            _tr("Jyutping above Cantonese"),
            _tr(
                "A small syllable over each Cantonese character, its tone as a "
                "raised number (hai⁶), from the Cantonese dictionary - once its "
                "dictionary is here."
            ),
            lambda on: view.set_reading_line("yue", on),
        )
        self.japanese = Segmented(
            [
                (JapaneseReading.KANA, _tr("Kana")),
                (JapaneseReading.ROMAJI, _tr("Romaji")),
                (JapaneseReading.BOTH, _tr("Both")),
                (JapaneseReading.OFF, _tr("Off")),
            ],
            value.japanese_reading,
        )
        self.japanese.setObjectName("look.japanese_reading")
        self.japanese.changed.connect(
            lambda v: view.set_japanese_reading(JapaneseReading(v))
        )
        self._row(
            _tr("Japanese readings"),
            _tr(
                "Kana stays above each word's kanji. Romaji uses modified Hepburn; "
                "Both keeps kana above and adds romaji below."
            ),
            self.japanese,
        )
        self.japanese_note = label("", "Faint", wrap=True)
        self.japanese_note.setObjectName("look.reading_ja_availability")
        self.add(self.japanese_note)
        self._japanese_readings = japanese_readings or JapaneseReadingsView()
        self._japanese_readings.subscribe(self._refresh_japanese)
        self._refresh_japanese()
        self.russian = self._switch(
            "reading_ru",
            _tr("Stress marks over Russian"),
            _tr(
                "An accent over the stressed vowel of each Russian word (молоко́), "
                "from the Russian dictionary - none where the dictionary has a word "
                "stressed two ways (ру́ки, руки́): its card shows both. Shows once "
                "the Russian dictionary is here."
            ),
            lambda on: view.set_reading_line("ru", on),
        )

        self.korean = self._switch(
            "reading_ko",
            _tr("Romanization above Korean"),
            _tr(
                "Each Korean word in Revised Romanization, the official system, "
                "written as it's said (한국어: hangugeo, 국물: gungmul) - by rule, "
                "no dictionary needed."
            ),
            lambda on: view.set_reading_line("ko", on),
        )
        self.hindi = self._switch(
            "reading_hi",
            _tr("Latin letters above Hindi"),
            _tr(
                "Each Hindi word in Latin letters, as dictionaries write it "
                "(किताब: kitāb), the a's that aren't said left out - by rule, no "
                "dictionary needed."
            ),
            lambda on: view.set_reading_line("hi", on),
        )
        self.english = self._switch(
            "reading_en",
            _tr("Respelling above English"),
            _trn(
                "How each English word sounds, in plain letters, its stressed part "
                "in capitals (KAY-oss, ri-SEET) - for the %Ln commonest word(s), "
                "in what was said and in translations into English, once you "
                "learn English.",
                RESPELLED_WORD_LIMIT,
            ),
            lambda on: view.set_reading_line("en", on),
        )
        self.bind(view)
        self.refresh()

    def control_for(self, language: str) -> QWidget | None:
        if language == "ja":
            return self.japanese.button_for(self.japanese.value())
        return self.findChild(SwitchButton, f"look.reading_{language}")

    def _refresh_japanese(self) -> None:
        state = self._japanese_readings.value
        progress = state.progress
        if not state.supported:
            words = _tr("Japanese readings aren't in this version yet.")
        elif progress is not None and progress.step not in (Step.DONE, Step.CANCELLED):
            words = _tr("The Japanese dictionary is downloading: {percent}%.").format(
                percent=round(progress.share * 100)
            )
        elif state.dictionary_here:
            words = ""
        else:
            words = _tr("Shows once the Japanese dictionary is here.")
        self.japanese_note.setText(words)
        self.japanese_note.setVisible(bool(words))

    def refresh(self) -> None:
        value = self.view.value
        chinese = "zh" in value.reading_lines
        self.chinese.set_quietly(chinese)
        self.cantonese.set_quietly("yue" in value.reading_lines)
        # The four-way choice is authoritative.  `reading_lines` is only
        # migration input for old settings files, not a second UI state.
        self.japanese.set_value(value.japanese_reading)
        self.russian.set_quietly("ru" in value.reading_lines)
        self.korean.set_quietly("ko" in value.reading_lines)
        self.hindi.set_quietly("hi" in value.reading_lines)
        self.english.set_quietly("en" in value.reading_lines)
        self.reading_system.set_value(value.reading_system)
        self.reading_system.setEnabled(chinese)
