"""Word-class names for lookup and contrast backing for caption links."""

from functools import lru_cache

from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.captions import WordClass
from polyglotic_desktop.ui_next.views.contrast import (
    _mix,
    contrast,
    luminance,
)

CLASS_CONTRAST = 3.0
"""Minimum contrast ratio (1–21) for class marks, WCAG 2.2 non-text contrast."""

APART_FROM_TEXT = 22.0
"""Minimum CIEDE2000 distance from the row's ink. Project 554 chose 22
after Classic's gold clashed with orange and olive (18.8 and 18.0)."""


def _tr(text: str) -> str:
    return QApplication.translate("WordClasses", text)


def class_name(pos: str | None) -> str:
    names: dict[str | None, str] = {
        WordClass.NOUN: _tr("Noun"),
        WordClass.VERB: _tr("Verb"),
        WordClass.ADJECTIVE: _tr("Adjective"),
        WordClass.ADVERB: _tr("Adverb"),
        WordClass.PRONOUN: _tr("Pronoun or determiner"),
        WordClass.PARTICLE: _tr("Particle, connector or interjection"),
        WordClass.NUMBER: _tr("Number"),
        None: _tr("Class unavailable"),
    }
    return names.get(pos, names[None])


@lru_cache(maxsize=1024)
def class_backing(colour: str, background: str, opacity: float) -> str | None:
    """A contrasting edge when a scene can come too close to the mark."""
    dark = _mix("#000000", background, opacity)
    light = _mix("#ffffff", background, opacity)
    between = luminance(dark) <= luminance(colour) <= luminance(light)
    if (
        not between
        and min(contrast(colour, dark), contrast(colour, light)) >= CLASS_CONTRAST
    ):
        return None
    return max(("#000000", "#ffffff"), key=lambda ink: contrast(colour, ink))
