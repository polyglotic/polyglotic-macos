"""The learner's level as a known line, and the learning window past it.

Three kinds of word (polyglotic-hq 323, the user, 2026-11-14; decision
0114), each estimated from how common a word is, never stored, so moving
the line moves every estimate at once:

- **known**: the words up to the known line - "I know about the 3,000
  most common words";
- **learning**: the learning window - the next 1,000 words past the
  line: the ones a caption points out;
- **rarer**: everything past the window - never pointed out, still looked
  up on hover or a click.

A word's status set by hand (known, in the deck, ignored, new again)
always wins over the estimate (`statuses`).

**A word's place** on the scale is about how many words a learner knows
before it: its frequency rank, or the size of the vocabulary of its level
in the language's syllabus (HSK 3's 1,000 words) when that is smaller. The
frequency list for Chinese is counted from written text, where 谢谢 is the
6,361st word and 你好 the 8,621st: a learner of 1,000 words knows both,
and the syllabus says so. A word with neither is past every line: rarer.

**A line kept as a level** (`KnownLine.by_level`) is how every level was
kept before 323 - an HSK level or an English frequency band, as the level
picker set it. It reads as it always did: words at or below the level are
known, the level above is the learning window, and words the scheme leaves
out are rarer. Nothing a learner sees changes until they say how many
words they know.

Before 323 the level was a curve (a midpoint, a slope, and the chance from
which a word counted as known). With whole levels the curve only ever cut
at the level picked, so it is a line now; what was stored (a scheme and a
midpoint half a level above the level picked) reads as the same line.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from polyglotic_desktop.core.shared import EntryFacts, Level

WORDS = "words"
"""The scale of a line said as a number of words. Any other scale is a
level scheme's ID: a line kept as a level."""

STARTING_LEVEL = 3
"""The level words are estimated at until the learner sets theirs - the
first run doesn't ask (polyglotic-hq 293): the middle of the level
picker's eight choices, HSK 3 (about 1,000 words on the 2025 syllabus) or
the 3,000 most common English words."""


DEFAULT_WINDOW = 1000
"""The learning window's size: the next 1,000 words past the known line.
Learners chose it per language before 0.2.0 (decision 0144); that choice
went with Learning's window editor (1872, DECISIONS #301), and what an
older settings file keeps for it stays there, unread (`LanguageChoices`)."""


LevelWords = Callable[[str, int], int | None]
"""About how many words a learner at a level of a scheme knows (the
scheme's ID, the level; 0 for "just starting"), None where the scheme
doesn't say: Lexicon's `LevelScheme.words_at`, handed in by `main` -
contexts don't import each other."""


def place(facts: EntryFacts) -> int | None:
    """A word's place on the words scale: about how many words a learner
    knows before it - the smaller of its frequency rank and the size of
    its level's vocabulary. None: neither is known - rarer than any line."""
    rank, level_words = facts.frequency_rank, facts.level_words
    if rank is None:
        return level_words
    return rank if level_words is None else min(rank, level_words)


@dataclass(frozen=True)
class KnownLine:
    """The learner's level: on the `WORDS` scale, they know about the
    `known` most common words; on a level scheme's (a line kept as a
    level), the words at or below level `known`."""

    scale: str
    known: int

    @classmethod
    def words(cls, known: int) -> "KnownLine":
        """ "I know about the `known` most common words." """
        return cls(WORDS, max(0, known))

    @classmethod
    def picked(cls, level: Level) -> "KnownLine":
        """The line for a level chosen in the level picker: words at or
        below `level.value` known. Level 0 is "just starting"."""
        return cls(level.scheme, max(0, level.value))

    @classmethod
    def starting(cls, scheme: str) -> "KnownLine":
        """The line words are estimated on in `scheme` until the learner
        sets theirs: `STARTING_LEVEL`, as if picked."""
        return cls.picked(Level(scheme, STARTING_LEVEL))

    @classmethod
    def stored(cls, scheme: str, midpoint: float) -> "KnownLine":
        """The line kept as `scheme` and `midpoint` (the store's two
        values, from when the level was a curve): the number of words on
        the `WORDS` scale; for a level scheme the midpoint half a level
        above the level picked."""
        if scheme == WORDS:
            return cls.words(int(midpoint))
        return cls(scheme, max(0, math.floor(midpoint)))

    @property
    def midpoint(self) -> float:
        """What the store keeps beside the scale (`stored`)."""
        return float(self.known) if self.scale == WORDS else self.known + 0.5

    @property
    def by_level(self) -> bool:
        """A line kept as a level of a scheme, not as a number of words."""
        return self.scale != WORDS

    def knows(self, facts: EntryFacts) -> bool:
        """Whether the line estimates the word known."""
        at = facts.level if self.by_level else place(facts)
        return at is not None and at <= self.known

    def words_known(self, level_words: LevelWords | None = None) -> int | None:
        """About how many words the line stands for: on the words scale,
        its own; kept as a level, that level's in its scheme
        (`level_words`: HSK 3 is about 1,000 words) - None where that isn't
        known."""
        if not self.by_level:
            return self.known
        return level_words(self.scale, self.known) if level_words else None

    def window(self) -> "LearningWindow":
        """The learning window past this line: its next `DEFAULT_WINDOW`
        words. A line kept as a level has the level above it."""
        return LearningWindow(self)


@dataclass(frozen=True)
class LearningWindow:
    """The words being learned: the `DEFAULT_WINDOW` places past the known
    `line` - or, past a line kept as a level, the next level."""

    line: KnownLine

    @property
    def last(self) -> int:
        """The last place (or level) in the window."""
        return self.line.known + (1 if self.line.by_level else DEFAULT_WINDOW)

    def reaches(self, facts: EntryFacts) -> bool:
        """Whether the word is no rarer than the window's end: a new word
        that is, is one to point out - a word past it is rarer. (A word
        before the line is new only if the learner said so.)"""
        at = facts.level if self.line.by_level else place(facts)
        return at is not None and at <= self.last


class LinkChoice(StrEnum):
    """Which of a language's words are linked to their translation (the
    user, 2026-11-14: "didn't want basic words to be linked ... probably
    make it configurable")."""

    EVERY = "every"  # as before 323
    PAST_KNOWN = "past_known"  # only words past what the learner knows
    OFF = "off"


LINKS_FROM = (500, 1000, 2000, 3000, 5000, 8000)
"""The places a learner can start links from instead of their line."""

UNKNOWN_LEVEL_LINKS_FROM = 1000
"""Where "past what you know" starts in a language whose words are ranked
but whose level isn't kept - one with a basic dictionary, which keeps no
learning data (decision 0035; its pack's frequency ranks, decision 0120)
- until the learner chooses: about the words a learner is estimated to
know until they set a level (HSK 3, `STARTING_LEVEL`). Before 338 only
key links showed there, and the server marks every Russian or Spanish
word key: every word was linked."""


def placed_within(facts: EntryFacts, words: int) -> bool:
    """Whether the word is placed (`place`) within the `words` most common:
    one a learner who knows them knows."""
    at = place(facts)
    return at is not None and at <= words


@dataclass(frozen=True)
class LanguageChoices:
    """What the learner chose for one language they learn, beside their
    line: which of its words are linked (`links`), and with "past what I
    know", from which place (`links_from`; None: the known line itself).
    Settings, kept per language; the line itself is learning data.

    A learning window's size kept here by a version before 0.2.0
    (`"window"`) is no longer read, and stays in the file: a save keeps
    every key it doesn't know (`kept_with`)."""

    links: LinkChoice = LinkChoice.EVERY
    links_from: int | None = None

    @classmethod
    def from_stored(cls, stored: object) -> "LanguageChoices":
        """From what the settings keep for a language; anything missing or
        not valid takes its default (a newer version's values too)."""
        if not isinstance(stored, dict):
            return cls()
        links = stored.get("links")
        return cls(
            links=LinkChoice(links)
            if isinstance(links, str) and links in set(LinkChoice)
            else LinkChoice.EVERY,
            links_from=_count(stored.get("links_from")),
        )

    def to_stored(self) -> dict[str, object]:
        """Only what was chosen: {} when nothing was."""
        stored: dict[str, object] = {}
        if self.links is not LinkChoice.EVERY:
            stored["links"] = self.links.value
        if self.links_from is not None:
            stored["links_from"] = self.links_from
        return stored

    def kept_with(self, stored: object) -> dict[str, object]:
        """What to keep for the language: these choices over what was kept
        before, whose keys this version doesn't read (an older version's
        window, a newer version's own) stay as they were."""
        kept = (
            {k: v for k, v in stored.items() if k not in ("links", "links_from")}
            if isinstance(stored, dict)
            else {}
        )
        return {**kept, **self.to_stored()}


def _count(value: object) -> int | None:
    """A number of words as stored, or None for anything else."""
    valid = isinstance(value, int) and not isinstance(value, bool) and value >= 0
    return value if valid and isinstance(value, int) else None
