"""Startup settings projections."""

from __future__ import annotations

from collections.abc import (
    Callable,
    Iterable,
    Mapping,
)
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
    LanguageLabel,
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
    theme,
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


def listening_settings(
    value: AppSettings,
    own: Mapping[SourceId, tuple[Language, ...]] | None = None,
    spoken: Mapping[SourceId, Language | None] | None = None,
) -> ListeningSettings:
    """Combine per-window targets and use the shared spoken language or Detect.

    Keep session targets for older servers when every window shows only the
    original. Dictation uses a separate source and never affects the session
    language (decision 0073)."""
    targets = tuple(Language(t) for t in value.targets)
    if own:
        together = tuple(dict.fromkeys(t for langs in own.values() for t in langs))
        targets = together or targets
    heard = Language(value.spoken_language) if value.spoken_language else None
    if spoken:
        heard = agreed_language(spoken.values())
    source_targets, source_spoken = dict(own or {}), dict(spoken or {})
    # Ignore any forced language or translation stored for dictation (decision 0073).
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
        second_languages={
            Language(t): Language(s)
            for t, s in value.second_languages_for(map(str, targets)).items()
        },
        # Keep spelling hints on disk for rollback only.
        # Instant-type windows always translate. Paced windows translate
        # their clauses live unless Acquisition deliberately holds
        # the translation until after the original.
        translate_live=live_translation,
    )


SETTLE_MS = 300

"""Milliseconds to wait after the last change before sending settings."""


class TakesSettings(Protocol):
    """What the settings are handed to: the listening session."""

    def change_settings(self, settings: ListeningSettings) -> None: ...


class SettingsHandoff(QObject):
    """Coalesce slider changes to avoid rate limiting. Send only settings
    that differ from the session's last update."""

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


def readings_by_default(value: AppSettings, own: Iterable[str] = ()) -> tuple[str, ...]:
    """Default to readings except for the learner's own languages, including
    the interface, overlay and caption translation languages."""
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

"""Show hidden windows when speech resumes (decision 0306)."""


def caption_look(value: AppSettings, own: Iterable[str] = ()) -> CaptionLook:
    """Apply active display preferences and use defaults for retired settings
    (decision 0306). Include each window's translations in reading defaults."""
    label = LanguageLabel(value.language_label)
    return CaptionLook(
        # Always leave at least one line visible.
        show_original=value.show_original or not value.show_translation,
        show_language=label is not LanguageLabel.NEVER,
        language_label=label,
        show_on_speech=FROZEN_SHOW_ON_SPEECH,
        show_delay=value.show_delay,
        word_links=WordLinks(value.word_links),
        word_link_coverage=LinkChoice(value.word_link_coverage),
        said_in_link_colours=value.colour_original_links,
        translation_in_link_colours=value.colour_translation_links,
        readings_in_link_colours=value.colour_reading_links,
        reading_lines=reading_lines_of(value, own),
        reading_system=ReadingSystem(value.reading_system),
        japanese_reading=JapaneseReading(value.japanese_reading),
        contrast=value.caption_contrast,
    ).with_panel(value.caption_panel, theme.current == "dark")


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
    """Resolve second languages for all available and selected targets.
    Only session targets go to the server."""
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
