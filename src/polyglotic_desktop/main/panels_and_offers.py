"""Shared caption settings, language and dictionary choices, and interface lifetime."""

from __future__ import annotations

import importlib.util
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.adapters.caption_word_breaks import (
    CaptionWordSplit,
    PackWordBreaks,
)
from polyglotic_desktop.adapters.sqlite_dictionary import FORMAT as DICTIONARY_FORMAT
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import CaptionArchiveSubscription
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.packs import Reader
from polyglotic_desktop.core.listening.captions import (
    CaptionUpdate,
    Language,
    mandarin_written,
)
from polyglotic_desktop.core.listening.display import (
    JapaneseReading,
    LongLines,
    WordLinks,
)
from polyglotic_desktop.core.listening.pace import WordCount
from polyglotic_desktop.core.shared import language_rules
from polyglotic_desktop.main.hub import Hub, window_theme
from polyglotic_desktop.main.settings_projection import (
    SETTLE_MS,
    caption_look,
    reading_lines_of,
    readings_by_default,
)
from polyglotic_desktop.ui import interface_language, theme
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import (
    AppSettings,
    Settings,
    second_languages_changes,
    with_changed,
)
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, LineChoices
from polyglotic_desktop.ui_next.views.panels import (
    JapaneseReadingsView,
    LanguagesView,
    LookView,
    SessionLanguages,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.lexicon.traditional import TraditionalChinese
    from polyglotic_desktop.ui_next.history_page import HistoryPage


def line_choices(value: AppSettings) -> LineChoices:
    """Shared line layout for caption windows."""
    return LineChoices(LongLines(value.long_lines))


def traditional_here() -> bool:
    """Use the system's Chinese script as the initial preference."""
    app = QApplication.instance()
    running = interface_language.in_use(app) if app else interface_language.ENGLISH
    return interface_language.reads_traditional(
        running, interface_language.windows_languages()
    )


def shows_traditional(value: AppSettings) -> bool:
    """Use the selected Mandarin script or fall back to the system preference."""
    if value.mandarin_script is None:
        return traditional_here()
    return value.mandarin_script == "traditional"


class MandarinScript:
    """Convert Mandarin locally before display, copying, lookup or storage
    so all four use the same text (decision 0164).

    Update the dictionary when the script changes or a dictionary opens.
    A lookup from Words can precede the first caption."""

    def __init__(self, chinese: Callable[[], ChineseDictionary | None]) -> None:
        self._chinese = chinese
        self._traditional = False
        self.seconds: Mapping[Language, Language] = {}
        """Include Chinese second-language lines in script conversion.
        Replace the whole mapping on the UI thread."""
        self._converter: TraditionalChinese | None = None
        self._forms: dict[str, str] = {}
        """The converter's `simplified_of`, worked out once (40 ms)."""
        self._told: ChineseDictionary | None = None
        self._loading = threading.Lock()
        self._telling = threading.Lock()

    @property
    def traditional(self) -> bool:
        """Wanted now: set on the interface thread, read on the session's."""
        return self._traditional

    @traditional.setter
    def traditional(self, wanted: bool) -> None:
        self._traditional = wanted
        self.follow()

    def follow(self) -> None:
        """Load conversion data off the UI thread after first paint and keep
        the open dictionary in sync with the script preference."""
        if self._traditional and self._converter is None:
            threading.Thread(
                target=self._read_and_tell, name="traditional", daemon=True
            ).start()
        else:
            self._tell()

    def caption(self, update: CaptionUpdate) -> CaptionUpdate:
        """`update` as the learner reads Mandarin."""
        if not self._traditional:
            return update
        converter = self._read()
        self._tell()  # a dictionary opened since
        return mandarin_written(update, converter.convert, self.seconds)

    def _read_and_tell(self) -> None:
        self._read()
        self._tell()

    def _read(self) -> TraditionalChinese:
        """The converter, its table read now if not yet - once, whichever
        thread asks first."""
        with self._loading:
            if self._converter is None:
                from polyglotic_desktop.adapters.traditional_table import read_table
                from polyglotic_desktop.core.lexicon.traditional import (
                    TraditionalChinese,
                )

                converter = TraditionalChinese(read_table())
                self._forms = converter.simplified_of()
                self._converter = converter
            return self._converter

    def _tell(self) -> None:
        """The open dictionary told the forms or none, as wanted now (it may
        have changed while the table was read): quick, from any thread."""
        with self._telling:
            dictionary = self._chinese()
            if self._traditional and self._converter is not None:
                if dictionary is not None and dictionary is not self._told:
                    dictionary.read_traditional(self._forms)
                    self._told = dictionary
            elif not self._traditional and self._told is not None:
                self._told.read_traditional({})
                self._told = None


def session_languages(
    value: AppSettings, in_use: Sequence[str], recent: Sequence[str] = ()
) -> SessionLanguages:
    """Combine settings, active window languages and recent spoken languages."""
    return SessionLanguages(
        spoken=value.spoken_language,
        second_languages=value.second_languages_for(in_use),
        in_use=tuple(in_use),
        live_updates=True,
        recent_spoken=tuple(recent),
        mandarin_script=value.mandarin_script,
        traditional_here=traditional_here(),
        lyrics=value.lyrics,
    )


def languages_settings(
    value: AppSettings, languages: SessionLanguages
) -> dict[str, object]:
    """Update visible language pairs without storing the implicit English default."""
    shown = {t: languages.second_languages.get(t) for t in languages.in_use}
    preset = value.preset_second_languages
    return {
        "spoken_language": languages.spoken,
        **second_languages_changes(
            value, {t: s for t, s in shown.items() if t not in preset}
        ),
        "preset_second_languages": {
            **preset,
            **{t: s or "" for t, s in shown.items() if t in preset},
        },
        "mandarin_script": languages.mandarin_script,
        "lyrics": languages.lyrics,
    }


def shortcut_text(action: QAction) -> str:
    """`action`'s hotkey as the OS writes it ("Ctrl+Alt+L"; on a Mac, where
    Qt's Ctrl is Command and its Meta Control, "⌃⌘L"); "" for none."""
    return action.shortcut().toString(QKeySequence.SequenceFormat.NativeText)


def non_japanese(lines: Iterable[str]) -> tuple[str, ...]:
    furigana = language_rules.ReadingLine.FURIGANA
    return tuple(c for c in lines if language_rules.rules(c).reading is not furigana)


def settings_after_look(
    value: AppSettings,
    look: CaptionLook,
    own: Iterable[str] = (),
    *,
    restore_reading_default: bool = False,
) -> AppSettings:
    """Keep implicit reading defaults across unrelated or Japanese-only edits.
    Preserve explicit lists even when they match the defaults.

    A panel edit that began with implicit readings resumes following the
    default if it returns to that list. The Japanese Both choice likewise
    follows its default without a change marker."""
    changes = look_settings(look)
    scripts = non_japanese(look.reading_lines)
    scripts_changed = scripts != non_japanese(reading_lines_of(value, own))
    explicit_scripts = "reading_lines" in value.changed
    if not scripts_changed:
        # A Japanese-mode or unrelated look edit must not turn an explicit
        # script list into today's implicit default (or make an implicit
        # list explicit). Keep the filed value and its provenance exactly.
        changes["reading_lines"] = value.reading_lines
    resume_scripts = restore_reading_default and scripts == non_japanese(
        readings_by_default(value, own)
    )
    if resume_scripts:
        changes["reading_lines"] = ()

    # Infer the other markers before applying the two reading choices'
    # follow-default semantics. A compound edit still needs its other
    # markers, such as contrast, to keep those choices on the next start.
    updated = replace(value, **changes)  # type: ignore[arg-type]
    markers = tuple(
        name
        for name in with_changed(value, updated).changed
        if name not in ("reading_lines", "japanese_reading")
    )
    if explicit_scripts or scripts_changed:
        markers += ("reading_lines",)
    if look.japanese_reading is not JapaneseReading.BOTH:
        markers += ("japanese_reading",)
    # A no-op keeps its provenance, including an explicitly empty list.
    if resume_scripts and (updated != value or markers != value.changed):
        markers = tuple(name for name in markers if name != "reading_lines")
    return replace(updated, changed=markers)


def look_settings(look: CaptionLook) -> dict[str, object]:
    """The settings a change in the look makes: only the choices a learner
    still makes (`caption_look`). The retired ones are never written, so a
    learner's old values stay on disk as they were (decision 0306)."""
    return {
        "word_links": look.word_links.value,
        "word_link_coverage": look.word_link_coverage.value,
        "colour_original_links": look.said_in_link_colours,
        "colour_translation_links": look.translation_in_link_colours,
        "colour_reading_links": look.readings_in_link_colours,
        "reading_lines": look.reading_lines,
        "reading_system": look.reading_system.value,
        "japanese_reading": look.japanese_reading.value,
        "language_label": look.language_label.value,
        "caption_panel": look.panel,
        "caption_contrast": look.contrast,
    }


def caption_word_breaks(tools: LearningTools) -> PackWordBreaks:
    """Word edges from the installed pack for each caption language."""

    def splitter(code: str) -> CaptionWordSplit | None:
        found = next((each for each in tools.every if each.language == code), None)
        if found is None or not hasattr(found.dictionary, "split"):
            return None
        return CaptionWordSplit(found.dictionary.split)

    return PackWordBreaks(splitter)


def pace_word_counter(tools: LearningTools) -> WordCount:
    """Dictionary word counts for speaking pace, with ICU/spaced fallback."""
    from polyglotic_desktop.adapters.spoken_words import spoken_word_counter

    def dictionary_for(code: str) -> ChineseDictionary | BasicDictionary | None:
        basic = tools.basic.get(code)
        if basic is not None:
            return basic
        learner = tools.of(code)
        if learner.language == code and learner.dictionary_problem is None:
            dictionary = learner.dictionary
            if isinstance(dictionary, (ChineseDictionary, BasicDictionary)):
                return dictionary
        return None

    return spoken_word_counter(dictionary_for)


class Panels:
    """Share settings between the caption panels and transcript controls.

    Preview appearance changes immediately and save after the slider settles
    to avoid repeated file reads. Resetting appearance preserves positions."""

    def __init__(
        self,
        settings: Settings,
        windows: CaptionWindows,
        transcripts: Transcripts | None = None,
    ) -> None:
        self.settings, self.windows = settings, windows
        self.transcripts = transcripts
        value = settings.value
        self.languages = LanguagesView(
            session_languages(value, self.in_use(), windows.recent_spoken()),
            self._languages_chosen,
        )
        self.look = LookView(caption_look(value, self.in_use()), self._look_changed)
        self.look.app_dark = theme.current == "dark"
        self.japanese_readings = JapaneseReadingsView()
        windows.set_line_choices(line_choices(value))
        self.look_waiting = False
        """A look change waits to be saved."""
        self._reading_lines_followed_default = "reading_lines" not in value.changed
        """The current edit began with reading lines following the app default."""
        self._reading_lines_preference = (
            value.reading_lines,
            "reading_lines" in value.changed,
        )
        """The stored reading-lines value and whether it was an explicit choice."""
        self._look_settles = QTimer(singleShot=True, interval=SETTLE_MS)
        self._look_settles.timeout.connect(self.save_look)
        style.use(window_theme())
        settings.changed.connect(self.follow)
        windows.languages_changed.connect(self.follow)

    def _look_changed(self, look: CaptionLook) -> None:
        """The learner changed the look: the caption windows show it now;
        it's saved once it settles."""
        self.windows.set_look(look)
        self.look_waiting = True
        if look.panel != self.settings.value.caption_panel:
            self.save_look()
        else:
            self._look_settles.start()

    def follow_theme(self) -> None:
        """Repaint a matching panel without writing an OS change to settings."""
        if self.transcripts is not None:
            self.transcripts.set_theme(window_theme())
        self.look.app_dark = theme.current == "dark"
        if self.look.value.panel == "app":
            resolved = self.look.value.with_panel("app", self.look.app_dark)
            if resolved != self.look.value:
                self.look.follow(resolved)
                self.windows.set_look(resolved)

    def save_look(self) -> None:
        """The look as the panels have it, saved now if a change waits -
        once it settles, and at quit (`Interface.close`)."""
        self._look_settles.stop()
        if self.look_waiting:
            self.look_waiting = False
            reading_lines_followed_default = self._reading_lines_followed_default
            updated = settings_after_look(
                self.settings.value,
                self.look.value,
                self.in_use(),
                restore_reading_default=reading_lines_followed_default,
            )
            self.settings.change(updated)
            # ``Settings.change`` emits synchronously, so ``follow`` sees the
            # deliberately temporary choice after the first half of an
            # off/on pair. Keep how this edit began until an outside settings
            # refresh says otherwise; returning to the default can then put
            # the implicit preference back instead of fixing today's list.
            self._reading_lines_followed_default = reading_lines_followed_default
            self._reading_lines_preference = (
                self.settings.value.reading_lines,
                "reading_lines" in self.settings.value.changed,
            )

    def set_long_lines(self, choice: str) -> None:
        """A window's Long lines, every window's (the settings popover's)."""
        choice = LongLines(choice).value
        if choice != self.settings.value.long_lines:
            self.settings.update(long_lines=choice)

    def change_bar_look(
        self,
        on: bool,
        readings: tuple[str, ...],
    ) -> None:
        """Apply a Caption-bar appearance command as an immediate edit."""
        if on == (self.look.value.word_links is not WordLinks.OFF):
            return
        self.save_look()  # a look change waiting is saved first
        self.look.set_links_shown(on, readings)
        self.save_look()

    def _languages_chosen(self, languages: SessionLanguages) -> None:
        """Apply the panel's spoken language to all windows. Each window can
        then override it independently."""
        value = self.settings.value
        choices = languages_settings(value, languages)
        if languages.spoken != value.spoken_language:
            self.windows.set_spoken_everywhere(languages.spoken)
            choices["preset_languages"] = {
                key: (
                    {**current, "spoken_language": languages.spoken or ""}
                    if "spoken_language" in current
                    and not self.windows.music_player(key)
                    else current
                )
                for key, current in value.preset_languages.items()
            }
        self.settings.update(**choices)

    def in_use(self, leaving_out: str | None = None) -> list[str]:
        """The caption windows' languages, in order - but the window of
        `leaving_out` (a source key)'s."""
        found = (
            t
            for source, langs in self.windows.targets().items()
            if source != leaving_out
            for t in langs
        )
        return [str(t) for t in dict.fromkeys(found)]

    def follow(self) -> None:
        value = self.settings.value
        reading_lines_preference = (
            value.reading_lines,
            "reading_lines" in value.changed,
        )
        if reading_lines_preference != self._reading_lines_preference:
            self._reading_lines_followed_default = "reading_lines" not in value.changed
            self._reading_lines_preference = reading_lines_preference
        style.use(window_theme())
        self.languages.follow(
            session_languages(value, self.in_use(), self.windows.recent_spoken())
        )
        if not self.look_waiting:  # else the panels' is newer
            self.look.follow(caption_look(value, self.in_use()))
        self.windows.set_line_choices(line_choices(value))


@dataclass
class Interface:
    """The new interface's parts as `main` builds them: the caption windows,
    the transcripts, the shared panels and the main window."""

    windows: CaptionWindows
    transcripts: Transcripts
    panels: Panels
    hub: Hub
    history: CaptionArchiveSubscription | None = None
    """Subscribe to History while enabled."""
    history_archive: SqliteHistory | None = None
    finish_history_close: Callable[[], None] | None = None
    history_page: HistoryPage | None = None
    refresh_recent_sessions: Callable[[], None] = lambda: None
    recovered_orphans: frozenset[str] = frozenset()
    quitting: bool = False

    def close(self) -> None:
        """Every window closed, their choices saved (the app is quitting) -
        and a look change still settling, and the main window's size."""
        self.quitting = True
        self.panels.save_look()
        self.hub.keep_size()  # while the caption windows still follow a change
        self.transcripts.close()
        self.windows.close()
        if self.history is not None:
            self.hub.desktop.feed.record.on_delayed_words = None
            self.history.close()
        if self.finish_history_close is not None:
            self.finish_history_close()
        if self.history_page is not None:
            self.history_page.close()
        if self.history_archive is not None:
            self.history_archive.close()
        self.hub.close()


PAGES_STYLED_AFTER_START_MS = 1000
"""The main window's pages not on show get its stylesheet this long after
the first paint, one a turn (`MainWindow.style_ahead`, decision 0158)."""


def pack_meanings(interface: str) -> str:
    """Use Chinese meanings for Chinese interfaces and English otherwise."""
    return "zh" if interface.lower().startswith("zh") else "en"


def meanings_wanted(interface: str) -> str | None:
    """The language a dictionary's meanings file is looked for in
    (decision 0234): the interface's, as the files name it - `pt` for
    Brazilian Portuguese. Chinese keeps its rider locale so Japanese drafts
    use Simplified (`zh`) or Taiwan Traditional (`zh_TW`). None for English,
    whose dictionary has its own meanings (`learner_dictionary_file`)."""
    normalized = interface.lower().replace("-", "_")
    if normalized == "zh_tw":
        return "zh_TW"
    if normalized.startswith("zh"):
        return "zh"
    code = normalized.split("_")[0]
    return None if code == "en" else code


def pack_reader(version: str) -> Reader:
    """Advertise supported dictionary formats and word splits.

    Vietnamese (decision 0121), Thai (decision 0173) and Cantonese
    (decision 0160) use the pack's own words. Simplemma is optional
    (decision 0123). Sudachi requires its dictionary."""
    splits = {
        *("spaced", "elided", "marks", "clitics", "turkish", "vietnamese"),
        *("joiners", "affixes", "thai", "han", "korean"),
    }
    if importlib.util.find_spec("sudachipy") is not None:
        splits.add("japanese")
    from polyglotic_desktop.adapters import audio_file, meanings_file

    riders = {  # decision 0133 and decision 0234
        (audio_file.KIND, audio_file.FORMAT),
        (meanings_file.KIND, meanings_file.FORMAT),
        (FONTS_KIND, "1"),  # Caption fonts
    }
    return Reader(
        frozenset({DICTIONARY_FORMAT}), frozenset(splits), version, frozenset(riders)
    )


FONTS_KIND = "font"
"""Pack list identifier for caption fonts."""


def fonts_folder(data: Path) -> Path:
    """Where the downloaded caption faces are kept: with the learner's data,
    never in the install folder an update replaces (as the packs are)."""
    return data / "fonts"
