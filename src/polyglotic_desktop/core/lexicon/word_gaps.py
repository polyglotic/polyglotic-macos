"""Privacy filters for dictionary misses, before any word leaves the app."""

import re

from polyglotic_desktop.core.lexicon.scripts import fits
from polyglotic_desktop.core.shared.language_rules import primary, rules

_EMAIL_OR_LINK = re.compile(r"(?:@|://|www\.)", re.IGNORECASE)
MAX_LOOKUP_GAP_CHARACTERS = 40
"""Tunable maximum word length, in characters (range 1-40).

Forty matches the service boundary and leaves room for long real words while
excluding pasted text that is unlikely to be one dictionary entry.
"""


def allowed_lookup_gap(word: str, language: str) -> bool:
    """Whether an empty lookup is safe to share.

    A lookup has no sentence position, so every capital is excluded except
    in German, where nouns are routinely capitalised. Digits, email/link
    shapes, and letters outside the language's script are excluded too.
    """
    code = primary(language)
    return bool(
        word
        and len(word) <= MAX_LOOKUP_GAP_CHARACTERS
        and not any(c.isspace() for c in word)
        and not any(c.isdigit() for c in word)
        and not _EMAIL_OR_LINK.search(word)
        and (rules(code).capitalised_nouns or not any(c.isupper() for c in word))
        and fits(word, code)
    )
