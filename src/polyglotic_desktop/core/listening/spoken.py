"""The spoken languages (glossary: the language a source's speech is in):
every language the speech model can be told to hear, and the ones the
learner named last (polyglotic-hq 317).

A source is heard as **Detect** - the speech model finds the language,
each caption, among all of these - or as one language the learner names:
the model is then told it, and hears every caption as it (the server's
`core/listening/language.py` still marks an English line under a named
Chinese or Vietnamese setting as English). Both work; naming one is what
the app suggests, since short or mumbled speech is then never taken for
another language (decision 0108).
"""

from collections.abc import Iterable

from polyglotic_desktop.core.listening.captions import Language

SPOKEN_LANGUAGES: tuple[Language, ...] = tuple(
    Language(code)
    for code in (
        "en", "zh", "yue", "ar", "de", "fr", "es", "pt", "id", "it", "ko", "ru",
        "th", "vi", "ja", "tr", "hi", "ms", "nl", "sv", "da", "fi", "pl", "cs",
        "tl", "fa", "el", "hu", "mk", "ro",
    )
)  # fmt: skip
"""Every language a source's speech, or dictation, can be named as: the
speech model's own list (Qwen3-ASR's 30 - polyglotic-server's
`adapters/qwen_asr.py`, `LANGUAGE_CODES`, read 2026-11-14). The server
takes any language code (protocol.md, `spoken_language`); one its model
doesn't know is heard as Detect, so only these are offered. Detect finds
the same 30. Mandarin is `zh` (its captions in Simplified characters) and
Cantonese `yue` (in Hong Kong characters): the server's scripts. No other
dialect or script can be told to the model."""

RECENT_KEPT = 3
"""How many named languages are remembered as the learner's recent ones."""


def with_recent(recent: Iterable[str], named: str | None) -> tuple[str, ...]:
    """`recent` (newest first) with `named` - a language just named - put
    first, each once, at most RECENT_KEPT; unchanged for Detect (None) or a
    language that isn't one of SPOKEN_LANGUAGES."""
    kept = [code for code in recent if code in SPOKEN_LANGUAGES]
    if named in SPOKEN_LANGUAGES:
        kept = [str(named), *(code for code in kept if code != named)]
    return tuple(dict.fromkeys(kept))[:RECENT_KEPT]
