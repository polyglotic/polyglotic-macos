"""Word classes shared by the caption protocol and dictionary packs."""

from enum import StrEnum


class WordClass(StrEnum):
    # Definition order is the bit order in the format-1 pack extension.
    NOUN = "noun"
    VERB = "verb"
    ADJECTIVE = "adjective"
    ADVERB = "adverb"
    PRONOUN = "pronoun"
    PARTICLE = "particle"
    NUMBER = "number"


type SenseClasses = tuple[WordClass, ...] | None
"""None means pending. The empty tuple means reviewed outside the taxonomy."""
