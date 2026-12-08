"""Startup settings projections."""

from __future__ import annotations

from collections.abc import (
    Callable,
    Iterable,
    Mapping,
)
from dataclasses import replace
from typing import Protocol

from PySide6.QtCore import (
    QObject,
    QTimer,
)
from PySide6.QtWidgets import (
    QApplication,
)

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.captions import (
    Language,
)
from polyglotic_desktop.core.listening.display import (
    READING_LANGUAGES,
    JapaneseReading,
    ReadingSystem,
    WordLinks,
)
from polyglotic_desktop.core.listening.settings import (
    ListeningSettings,
    agreed_language,
)
from polyglotic_desktop.core.listening.sources import (
    DICTATION,
    EVERYTHING_ELSE,
    WHOLE_SYSTEM,
    Capture,
    SourceId,
    capture_of,
)
from polyglotic_desktop.ui import (
    interface_language,
)
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import (
    SOURCE_KEY_EVERYTHING_ELSE,
    SOURCE_KEY_SYSTEM,
    AppSettings,
)
from polyglotic_desktop.ui_next.languages import (
    target_languages,
)
from polyglotic_desktop.ui_next.reading_lines import reader as reading_line_reader
from polyglotic_desktop.ui_next.views.caption_window import (
    LIMIT,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.lab import CaptionLab


def listening_settings(
    value: AppSettings,
    own: Mapping[SourceId, tuple[Language, ...]] | None = None,
    spoken: Mapping[SourceId, Language | None] | None = None,
) -> ListeningSettings:
    """What the server needs from the user's settings. `own`: each source's
    languages from the new interface's caption windows (the developer
    switch; none: Original only). The session's targets are then all of
    theirs together - or, if every window is Original only, today's as
    before, which an older server translates into and the windows don't
    show. `spoken`: each source's spoken language from its window (None:
    Detect); the session's is then the one they all name, or Detect
    (`agreed_language`: what a server before 2026-11-09 hears every
    source as) - without windows, today's setting as before. Dictation,
    when it's on, is a source of its own: never translated, heard in its
    own language (decision 0073) - left out of the session's own."""
    targets = tuple(Language(t) for t in value.targets)
    if own:
        together = tuple(dict.fromkeys(t for langs in own.values() for t in langs))
        targets = together or targets
    heard = Language(value.spoken_language) if value.spoken_language else None
    if spoken:
        heard = agreed_language(spoken.values())
    source_targets, source_spoken = dict(own or {}), dict(spoken or {})
    # Dictation is never translated and is always detected (0073).
    # A forced dictation language or translated typing in an older file is
    # kept there, never read (1871, DECISIONS #301).
    if value.dictation:
        source_targets[DICTATION] = ()
        source_spoken[DICTATION] = None
    # Translation is requested for live updates whenever an open window can
    # draw it: Instant always translates.
    live_translation = any(own.values()) if own is not None else value.show_translation
    return ListeningSettings(
        spoken_language=heard,
        targets=targets,
        source_targets=source_targets,
        source_spoken=source_spoken,
        # each target's: the learner's, or English for all but English (555)
        second_languages={
            Language(t): Language(s)
            for t, s in value.second_languages_for(map(str, targets)).items()
        },
        # Spelling hints are retired: the field stays in the message and the
        # file, the hints are never sent (1871).
        spelling_hints=(),
        # Instant-type windows always translate. Paced windows translate
        # their clauses live unless Acquisition deliberately holds
        # the translation until after the original.
        translate_live=live_translation,
    )


SETTLE_MS = 300

"""How long a change waits for the next before the session is handed the
listening settings: a control dragged hands over its last value once it
stops, never each mouse move (polyglotic-hq 273)."""


class TakesSettings(Protocol):
    """What the settings are handed to: the listening session."""

    def change_settings(self, settings: ListeningSettings) -> None: ...


class SettingsHandoff(QObject):
    """The listening settings handed to the session once a change has
    settled - `SETTLE_MS` after the last - and only when what the server
    needs differs from what the session last had (polyglotic-hq 273: a
    drag of the panel's slider sent the server a settings message on every
    mouse move; it answered `rate_limited` six times, dropping what came
    with them, and each hand-over held the interface up to 410 ms). A drag
    of a control the server doesn't need - the look - hands over nothing.
    `session`: the listening session now, if any; `chosen`: the listening
    settings now."""

    def __init__(
        self,
        session: Callable[[], TakesSettings | None],
        chosen: Callable[[], ListeningSettings],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._session, self._chosen = session, chosen
        self._last: tuple[TakesSettings, ListeningSettings] | None = None
        self._settle = QTimer(self, singleShot=True, interval=SETTLE_MS)
        self._settle.timeout.connect(self.hand_over)

    @property
    def waiting(self) -> bool:
        """A change waits to settle."""
        return self._settle.isActive()

    def changed(self) -> None:
        """Something the listening settings come from changed: handed over
        once nothing else has for `SETTLE_MS`."""
        self._settle.start()

    def started(self, session: TakesSettings, settings: ListeningSettings) -> None:
        """A session started with `settings`: they aren't handed it again."""
        self._last = (session, settings)

    def hand_over(self) -> None:
        """The settings now, to the session - unless it has them already."""
        self._settle.stop()
        session = self._session()
        if session is None:
            return
        now = self._chosen()
        last = self._last
        if last is not None and last[0] is session and last[1] == now:
            return
        self._last = (session, now)
        session.change_settings(now)


def captioned_apps(
    value: AppSettings, per_app: bool, app_id: Callable[[str], SourceId]
) -> list[tuple[str, SourceId]]:
    """The caption windows' sources, in order, each with its key: the
    first LIMIT apps picked (by name), then everything else the PC plays
    beside the one app, if it's on; or everything the PC plays, one window
    ("system") - also for apps picked where Windows can't capture one app
    alone (Windows 10)."""
    if not value.source_chosen:
        return []
    if value.whole_system or not per_app:
        return [(SOURCE_KEY_SYSTEM, WHOLE_SYSTEM)]
    picked = [(name, app_id(name)) for name in value.apps[:LIMIT]]
    if value.captions_everything_else:
        picked.append((SOURCE_KEY_EVERYTHING_ELSE, EVERYTHING_ELSE))
    return picked


def chosen_capture(value: AppSettings) -> Capture:
    """What the learner chose to caption, for `source_selected`: the mode,
    how many apps are picked (at most LIMIT), and their own speech."""
    return capture_of(
        value.source_chosen,
        value.whole_system,
        0 if value.whole_system else len(value.apps[:LIMIT]),
        value.caption_mic,
        value.captions_everything_else,
    )


def captured(value: AppSettings) -> AppSettings:
    """What capture follows with the new interface's caption windows: the
    first LIMIT apps picked only. Home's picker adds no 4th (`adding_app`);
    this keeps one picked in today's interface from being captured with no
    window."""
    return replace(value, apps=value.apps[:LIMIT])


def readings_by_default(value: AppSettings, own: Iterable[str] = ()) -> tuple[str, ...]:
    """The reading lines of a learner who hasn't chosen them (the user,
    2026-11-18: "default pinyin/script assistance on for next release";
    polyglotic-hq 511): every language with a reading line but the
    learner's own - the interface's language (chosen, else the one it runs
    in), the overlays' and `own`, the caption windows' translations. An
    English learner reading Chinese sees pinyin; a Chinese one sees none
    over Chinese."""
    app = QApplication.instance()
    running = interface_language.in_use(app) if app else interface_language.ENGLISH
    theirs = (value.interface_language or running, *value.targets, *own)
    mine = {str(each).replace("_", "-").split("-")[0].lower() for each in theirs}
    return tuple(sorted(code for code in READING_LANGUAGES if code not in mine))


def reading_lines_of(value: AppSettings, own: Iterable[str] = ()) -> tuple[str, ...]:
    """The reading lines shown: the learner's choice once they made one
    (`AppSettings.changed`), else `readings_by_default`."""
    lines = (
        value.reading_lines
        if "reading_lines" in value.changed
        else readings_by_default(value, own)
    )
    # `japanese_reading` is the one current setting.  `reading_lines` is
    # only migration input for the retired Furigana switch and must not
    # override the four-way choice in a caption.
    japanese = set(lines)
    if value.japanese_reading == JapaneseReading.OFF.value:
        japanese.discard("ja")
    else:
        japanese.add("ja")
    return tuple(sorted(japanese))


def japanese_readings_status(tools: LearningTools | None) -> str:
    """Settings' honest availability note for Japanese word readings."""
    if tools is None:
        return "missing"
    japanese = tools.of("ja")
    if japanese.dictionary_problem is not None:
        return "failed"
    return "ready" if reading_line_reader(tools, "ja") is not None else "missing"


FROZEN_SHOW_ON_SPEECH = True

"""A hidden caption window comes back when its app's speech starts:
`show_hidden_on_speech`'s fresh value (REMOVALS.md F row, on; a bool, no
range), fixed since its Behaviour row went (decision 0306)."""


def caption_look(value: AppSettings, own: Iterable[str] = ()) -> CaptionLook:
    """How every caption window looks. Only the choices a learner still
    makes are read - word links, readings, the Lab's own-speech keys,
    contrast, what the bar's Show turns and the quiet
    view (2402's to settle); every retired look setting
    (REMOVALS.md's F rows: colours, opacity, fonts, faces, edges, weight,
    vibrance, fades, link style, reading size and colour,
    the word-class palette...) is `CaptionLook`'s default, today's fresh
    look, whatever the file holds (decision 0306). `own`: the caption
    windows' translations, the learner's own languages
    (`readings_by_default`)."""
    return CaptionLook(
        # with no translation (a preset's Original only, 556) what was said
        # always shows: else nothing would
        show_original=value.show_original or not value.show_translation,
        show_on_speech=FROZEN_SHOW_ON_SPEECH,
        # a diagnostic, off unless the file says so: its tray switch went
        # in 1871, and the windows still follow the file
        show_delay=value.show_delay,
        word_links=WordLinks(value.word_links),
        word_link_coverage=LinkChoice(value.word_link_coverage),
        lab=CaptionLab(),
        reading_lines=reading_lines_of(value, own),
        reading_system=ReadingSystem(value.reading_system),
        japanese_reading=JapaneseReading(value.japanese_reading),
        contrast=value.caption_contrast,
    )


def second_language_chosen(
    value: AppSettings, target: str, second: str
) -> dict[str, object]:
    """A preset's second-language choice for every window using `target`."""
    return {
        "preset_second_languages": {
            **value.preset_second_languages,
            target: "" if second == target else second,
        }
    }


def second_languages(value: AppSettings) -> dict[Language, Language]:
    """Each target's second language, for every language captions can be
    translated into - a window can switch to any - and those chosen: the
    learner's, or English for all but English (`AppSettings.
    second_language_of`; polyglotic-hq 555). The server is sent those of
    the session's targets alone (`connection.listening.settings`)."""
    every = [str(code) for code in target_languages(())]
    found = value.second_languages_for([*every, *value.targets])
    return {Language(t): Language(s) for t, s in found.items()}


def stop_captioning(value: AppSettings, key: str) -> dict[str, object]:
    """The settings change a caption window's close (or Home's x) asks for:
    its app unticked - with everything else beside it, which goes with its
    one app; for everything else, that alone; for everything the PC plays,
    nothing captioned."""
    if key == SOURCE_KEY_EVERYTHING_ELSE:
        return {"everything_else": False}
    off = {"everything_else": False} if value.everything_else else {}
    if key == SOURCE_KEY_SYSTEM:
        return {"whole_system": False, "apps": (), **off}
    return {"apps": tuple(app for app in value.apps if app != key), **off}


def switching_app(value: AppSettings, old: str, new: str) -> dict[str, object] | None:
    """Replace one captioned app with another, retaining its colour."""
    if new == old or new in value.apps or old not in value.apps:
        return None
    colours = dict(value.source_colors)
    colours[new] = colours.get(old) or value.source_colors_for([old])[old]
    return {
        "apps": tuple(new if app == old else app for app in value.apps),
        "source_colors": colours,
    }
