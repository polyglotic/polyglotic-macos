"""Translated labels, voice instructions, and font-selection helpers for LookupCard."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.learning.languages import learned_code
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.core.shared.language_rules import Han, rules
from polyglotic_desktop.os_words import on_linux, pc_or_mac
from polyglotic_desktop.ports.dictionary import DictionaryProblem
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.fonts import CJK_FAMILIES, LATIN_FAMILIES
from polyglotic_desktop.ui_next.kit.languages import (
    an_before,
    in_sentence,
    learned_name,
)
from polyglotic_desktop.ui_next.kit.word_classes import class_name
from polyglotic_desktop.ui_next.views.lookup import Card, Shows
from polyglotic_desktop.ui_next.views.speech import notice_language

if TYPE_CHECKING:
    from polyglotic_desktop.core.lexicon.entries import DictionarySense

SMALLEST_HEADWORD = 0.7


def _tr(text: str) -> str:
    return QApplication.translate("LookupCard", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("LookupCard", text, None, n)


def _font(
    px: float, families: Sequence[str] = LATIN_FAMILIES, bold: bool = False
) -> QFont:
    font = QFont()
    font.setFamilies(list(families))
    font.setPixelSize(style.px(px))
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def _ui(px: float, bold: bool = False) -> QFont:
    return _font(px, style.UI_FAMILIES, bold)


def dialect_name(code: str) -> str:
    """Short translated label for a sense's dialect code, or ""."""
    names = {
        #: Short Arabic dialect label on a dictionary sense
        "arz": _tr("Egyptian"),
        #: Short Arabic dialect label on a dictionary sense
        "ajp": _tr("Levantine"),
        #: Short Arabic dialect label on a dictionary sense
        "apc": _tr("Levantine"),
        #: Short Arabic dialect label on a dictionary sense
        "afb": _tr("Gulf"),
        #: Short Arabic dialect label on a dictionary sense
        "acw": _tr("Hijazi"),
        #: Short Arabic dialect label on a dictionary sense
        "ary": _tr("Moroccan"),
        #: Short Arabic dialect label on a dictionary sense
        "aeb": _tr("Tunisian"),
    }
    return names.get(code, "")


def _sense_parts(sense: DictionarySense) -> tuple[str, str, str]:
    dialect = dialect_name(sense.dialect) if sense.dialect else ""
    classes = (
        " / ".join(class_name(cls) for cls in sense.classes) if sense.classes else ""
    )
    labels = " · ".join(part for part in (dialect, classes) if part)
    if not labels:
        return sense.gloss, "", ""
    before, _, after = _tr("{classes} · {gloss}").partition("{classes}")
    return before.format(gloss=sense.gloss), labels, after.format(gloss=sense.gloss)


def _sense_text(sense: DictionarySense) -> str:
    return "".join(_sense_parts(sense))


def no_voice_steps(language: str, system_voice: bool = True) -> str:
    """Explain how to install a system voice for `language`."""
    name = learned_name(learned_code(language))
    if on_linux():
        if not system_voice:
            return in_sentence(
                _tr(
                    "No {language} voice yet: Polyglotic speaks with the "
                    "system's speech-dispatcher, which isn't installed or didn't "
                    "start. Install speech-dispatcher and "
                    "speech-dispatcher-espeak-ng from your software manager."
                ),
                language=name,
            )
        return in_sentence(
            _tr(
                "No {language} voice yet: the system's speech-dispatcher has "
                "none. speech-dispatcher-espeak-ng, from your software manager, "
                "adds voices for over 100 languages."
            ),
            language=name,
        )
    return in_sentence(
        pc_or_mac(
            _tr(
                "No {language} voice on this PC yet. Windows adds one for free: "
                "Settings > Time & language > Speech > Add voices, then "
                "{language}."
            ),
            _tr(
                "No {language} voice on this Mac yet. macOS adds one for free: "
                "System Settings > Accessibility > Spoken Content > System "
                "voice > Manage Voices, then {language}."
            ),
        ),
        language=name,
    )


def better_voice_steps(language: str) -> str:
    """Explain how to add a higher-quality voice when a basic voice spoke."""
    name = learned_name(notice_language(language))
    if on_linux():
        return in_sentence(
            _tr(
                "That was the system's basic {language} voice, from "
                "speech-dispatcher. Polyglotic can't use a more natural one on "
                "Linux yet; words with a recording play in a natural voice."
            ),
            language=name,
        )
    if an_before(name):
        #: "an" before a language name said with a vowel first ("an English voice"). Translate as the text with "then a {language} voice"
        said = _tr(
            "That was macOS's basic {language} voice. A more natural one is "
            "free: System Settings > Accessibility > Spoken Content > System "
            "voice > Manage Voices, then an {language} voice marked Enhanced "
            "or Premium."
        )
    else:
        said = _tr(
            "That was macOS's basic {language} voice. A more natural one is "
            "free: System Settings > Accessibility > Spoken Content > System "
            "voice > Manage Voices, then a {language} voice marked Enhanced or "
            "Premium."
        )
    return in_sentence(said, language=name)


def never_again_text(language: str) -> str:
    """The better-voice notice's checkbox."""
    name = learned_name(notice_language(language))
    return in_sentence(_tr("Don't show again for {language}"), language=name)


def dismiss_text() -> str:
    """The better-voice notice's button."""
    return _tr("Dismiss")


def heard_in(count: int) -> str:
    """How many captions the word was heard in."""
    return _trn("Heard in %Ln caption(s)", count)


def more_readings(count: int) -> str:
    """Extra readings count label."""
    return _trn("+%Ln more reading(s)", count)


def here(words: str) -> tuple[str, tuple[int, int]]:
    """The card's line for a word's counterpart in its line's translation."""
    #: what the word looked up is in the translation of its caption line, e.g. "Here: ngân hàng": what it means here
    label = _tr("Here: {words}")
    before, _, after = label.partition("{words}")
    return f"{before}{words}{after}", (len(before), len(before) + len(words))


def answered_by(language: str) -> str:
    """Line naming the fallback dictionary that answered."""
    #: the card's word was found in another language's dictionary than its caption line's, e.g. "From the English dictionary"
    said = _tr("From the {language} dictionary")
    return in_sentence(said, language=learned_name(language))


def _here_font(card: Card) -> QFont:
    own = CJK_FAMILIES.get(card.counterpart_language, ())
    families = (*own, *LATIN_FAMILIES, *style.UI_FAMILIES)
    return _font(16 if card.shows is Shows.NO_DICTIONARY else 14, families)


def dictionary_out(problem: DictionaryProblem, chinese: bool) -> tuple[str, str]:
    """What's wrong with the learner's dictionary, and how to fix it."""
    what = {
        DictionaryProblem.MISSING: (
            _tr("The Chinese dictionary is missing")
            if chinese
            else _tr("The English dictionary is missing")
        ),
        DictionaryProblem.UNREADABLE: (
            _tr("The Chinese dictionary can't be opened")
            if chinese
            else _tr("The English dictionary can't be opened")
        ),
    }.get(
        problem,
        _tr("The Chinese dictionary is damaged")
        if chinese
        else _tr("The English dictionary is damaged"),
    )
    fix = _tr(
        "Reinstall Polyglotic to repair it (ask us for the installer). "
        "Your words and settings are kept."
    )
    return what, fix


def _status_name(status: WordStatus) -> str:
    """Label for a word's status."""
    return {
        WordStatus.NEW: _tr("unknown"),
        WordStatus.LEARNING: _tr("unknown"),
        WordStatus.KNOWN: _tr("known"),
        WordStatus.IGNORED: _tr("ignored"),
    }[status]


def _meanings(card: Card) -> Sequence[str]:
    if rules(card.language).han is Han.KANJI:
        return LATIN_FAMILIES
    return (*CJK_FAMILIES["zh-hant" if card.traditional else "zh"], *LATIN_FAMILIES)


def _families(card: Card) -> Sequence[str]:
    if rules(card.language).han is Han.KANJI:
        return (*CJK_FAMILIES["ja"], *LATIN_FAMILIES)
    return LATIN_FAMILIES


def _recorded_as(card: Card) -> tuple[str, ...]:
    return (
        *(card.simplified or (card.word,)),
        *((card.base,) if card.base else ()),
    )
