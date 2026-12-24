"""Reading-line lookup and Colour readings options for Saved Sentences."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.display import JapaneseReading
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.views.lookup import Learner

if TYPE_CHECKING:
    from PySide6.QtGui import QColor

    from polyglotic_desktop.core.lexicon.readings import Reading
    from polyglotic_desktop.ui_next.kit import style

type ReadingColorizer = Callable[
    [str, Sequence[reading_lines.Placed], QColor, style.Theme],
    Sequence[QColor | None],
]


@dataclass(frozen=True, slots=True)
class ReadingAppearance:
    """Appearance hook for saved-sentence readings and Colour readings."""

    colour_readings: bool = False
    reading_colour: str | None = None
    colour_for: ReadingColorizer | None = None
    share: float = reading_lines.SHARE


DEFAULT_READING_APPEARANCE = ReadingAppearance()


class SentenceReadings:
    """Manages reading-line lookup and Colour readings options for Words."""

    def __init__(self, learner: Learner | None, default_language: str = "") -> None:
        self._learner = learner
        self.default_language = default_language
        self.enabled_languages: frozenset[str] | None = None
        self.japanese = JapaneseReading.KANA
        self.reading_past = False
        self.respelling_past = True
        self.appearance = ReadingAppearance()
        self._source = self._build_source()

    def _build_source(self) -> reading_lines.Readings | None:
        if self._learner is None:
            return None
        return reading_lines.source_of(
            self._learner,
            past=self.reading_past,
            respelling_past=self.respelling_past,
            japanese=self.japanese,
        )

    def configure(
        self,
        *,
        enabled_languages: Iterable[str] | None = None,
        japanese: JapaneseReading | None = None,
        reading_past: bool | None = None,
        respelling_past: bool | None = None,
        appearance: ReadingAppearance | None = None,
    ) -> bool:
        changed = False
        if enabled_languages is not None:
            languages = frozenset(enabled_languages)
            if languages != self.enabled_languages:
                self.enabled_languages = languages
                changed = True
        rebuild = False
        if japanese is not None and japanese is not self.japanese:
            self.japanese, rebuild = japanese, True
        if reading_past is not None and reading_past != self.reading_past:
            self.reading_past, rebuild = reading_past, True
        if respelling_past is not None and respelling_past != self.respelling_past:
            self.respelling_past, rebuild = respelling_past, True
        if rebuild:
            self._source = self._build_source()
            changed = True
        if appearance is not None and appearance != self.appearance:
            self.appearance = appearance
            changed = True
        return changed

    def for_sentence(self, text: str, spoken_code: str) -> tuple[Reading, ...]:
        if self._source is None or not text:
            return ()
        lang = spoken_code or self.default_language
        code = reading_lines.language_of(lang)
        if code is None:
            return ()
        if self.enabled_languages is None and code == "en":
            return ()
        if self.enabled_languages is not None and code not in self.enabled_languages:
            return ()
        found = self._source(text, lang)
        return tuple(found) if found else ()
