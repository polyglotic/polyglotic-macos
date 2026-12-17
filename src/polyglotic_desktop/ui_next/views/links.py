"""Which of a caption's word links show, by what the learner knows.

A word link pairs words of what was said with words of its translation.
Each row of the pair may have a say, when its language is one the learner
learns and chose how its words are linked (`RowLinks`):

- **every word**: the link shows;
- **words past what I know**: it shows unless every word under it on that
  row is one the learner knows (`known`: the spans of those words). A word
  the dictionary doesn't have or can't place - most names, a foreign
  word - is not known: linked (nothing says the learner knows it, and its
  translation is what they'd look up). A number is no word: not linked.
  In a language with no full dictionary nothing says which words are
  common, so only key links show (`key_only`: content words, as the
  server marks them) - fewer links, honestly got;
- **off**: it doesn't.

Which row decides depends on the languages the learner studies.

1. When the learner studies the spoken language, apply its rule alone.
   Otherwise a translation set to "every word" would bring back links
   the learner has filtered out of the original.

2. If only the translation language is being learned, apply its rule.
   For example, a learner of Chinese hearing Japanese can filter links
   by the words they know in the Chinese translation.

3. If neither row has a preference, show the link.

These rules apply to the pair so both sides show the same links.

Qt-free: the caption windows' marks draw what this says. Links "On hover"
aren't asked: the learner pointed at the word.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from polyglotic_desktop.core.listening.display import CaptionRow, LinkedWords, RowKind

Span = tuple[int, int]


@dataclass(frozen=True)
class RowLinks:
    """What a row's language says about linking its words."""

    known: Sequence[Span] = ()
    """The words the learner knows, as spans of the row's text."""
    every: bool = False
    """Every word: each link shows, a number's too."""
    key_only: bool = False
    """Only key links: no dictionary says which words are common."""
    off: bool = False
    """No links on this language's words."""


def _all_known(text: str, word: LinkedWords, known: Sequence[Span]) -> bool:
    """Whether every letter under the link's word is in a known word. A
    number has no letters: 1940 and 100 don't need their translation, and
    were linked for every learner."""
    return all(
        any(start <= at < end for start, end in known)
        for at in range(word.start, min(word.end, len(text)))
        if text[at].isalpha()
    )


def _keeps(row: CaptionRow, words: Sequence[LinkedWords], say: RowLinks) -> bool:
    if say.every:
        return True
    if say.off or (say.key_only and not any(w.key for w in words)):
        return False
    return not all(_all_known(row.text, w, say.known) for w in words)


def hidden_links(
    rows: Sequence[CaptionRow], says: Sequence[RowLinks | None]
) -> set[tuple[int, int]]:
    """The links that don't show, each as (its clause, its number): `says`
    has each row's say, None for a row whose language has none."""
    heard = {  # clauses whose heard language has a say: it alone decides
        row.clause
        for row, say in zip(rows, says, strict=True)
        if say is not None and row.kind is RowKind.ORIGINAL
    }
    verdicts: dict[tuple[int, int], bool] = {}
    for row, say in zip(rows, says, strict=True):
        if say is None or (row.kind is not RowKind.ORIGINAL and row.clause in heard):
            continue
        by_link: dict[int, list[LinkedWords]] = {}
        for word in row.links:
            by_link.setdefault(word.link, []).append(word)
        for link, words in by_link.items():
            key = (row.clause, link)
            verdicts[key] = verdicts.get(key, False) or _keeps(row, words, say)
    return {key for key, kept in verdicts.items() if not kept}
