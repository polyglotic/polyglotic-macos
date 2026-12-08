"""Declarative JMdict preferences for ambiguous Japanese grammar words.

The strings are pack data rather than entry IDs: JMdict's typed sense classes
still decide which entry wins.  Keep this module free of adapters so both the
pack builder and core can use the same finite vocabulary.
"""

INFO_KEY = "japanese_grammar_preferences"

DEFAULT_PREFERENCES = (
    ("て", "particle"),
    ("は", "particle"),
    ("が", "particle"),
    ("を", "particle"),
    ("に", "particle"),
    ("で", "particle"),
    ("の", "particle"),
    ("と", "particle"),
    ("た", "verb"),
    ("ます", "verb"),
)
"""Legacy choices used when a pack has no valid preference metadata."""

PACK_VALUE = "\n".join(
    f"{word}={word_class}" for word, word_class in DEFAULT_PREFERENCES
)
"""The value written to new JMdict packs' ``info`` table."""
