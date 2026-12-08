"""What the learner knows of each word in one language: one model, one
query (polyglotic-hq 1721 §2.6, unit 2402; it joins 349's one answer per
word, 373, and 489's chance, decision 0226 - the user, DECISIONS #170 and
#176, 2026-11-16, and 2026-11-18: "every word has a colour based on your
knowledge of the language ... red (or completely unknown) ... green
(mastered word). everything in between represents exposure or partial
knowledge").

Every surface asks `WordKnowledge.known(word)` and reads the answer
(`Known`): the word's status (new, learning, known, ignored - the
glossary's), how sure it is and why, and the chance from 0 to 1 that the
learner knows it, with its ink (red, between, green). Words' status column
and bands, Learning's highlights, the lookup card, coverage and the
caption's colours all read it; word links ask the same question as if the
line were elsewhere (`needs_no_link`). `Vocabulary` is the write side and
holds one over its own statuses, line and evidence (`Vocabulary.knowledge`).

**The line is a frequency rank** (#176: "we don't really need levels for
any languages, can just use word frequency ranking"): "I know about N
words" (`known_words`). A word is within it when its place (`levels.place`)
is no further than N. A line kept as a level from before - the level
picker's HSK 3, or the starting line - is read as the number of words its
level stands for (HSK 3: about 1,000), and its own levels' words too; only
a scheme that says no number (HSK 3.0's 2021 standard) is read by level
alone.

**The status, strongest evidence first.** The first kind that says
anything about the word answers:

1. **What the learner said about this word** - known, new again, in the
   deck, ignored. Sure. **What another tool said** (an import). Likely.
   **What they looked up**: two pinned lookups of a word only assumed
   known (`lookups.TURNS_NEW_AFTER`; kept as a status "new" whose source
   is "estimated", `Vocabulary.looked_up`). Likely.
2. **A name** is ignored: never pointed out, coloured or counted - unless
   the learner said otherwise. Links place it as any word (338).
3. **A number written as a word of numerals** (二十): known (360). Likely.
4. **The line**: within it, known - likely if the learner set it, a guess
   while it is the app's starting line; placed past it, new.
5. **Nothing**: a word nothing places is new, as a guess.

A line kept as a level is read two ways, as before this model
(`STATUS_BY_RANK`): a word's status by its level alone, links and the
chance by its rank as well - a common word past HSK 3 is new in Words yet
needs no link, and starts at its place on the curve.

**The chance** is worked out on the log-odds scale, `x`, read as
`1 / (1 + e^-x)`, from where the word starts and what moved it since:

| Where it starts (`Start`) | x | Chance |
|---|---|---|
| The learner said known | +4.0 | 0.98 |
| Known by an import; a number in numerals | +3.0 | 0.95 |
| Placed: `SLOPE` x ln(line / place), kept within -3.0 and +4.0 | | 0.05 - 0.98 |
| In the deck; turned new by lookups | -1.0 | 0.27 |
| Said new, or an import did | -3.0 | 0.05 |
| Placed by nothing: as the `UNPLACED`th (30,000th) word | the curve there | |
| Ignored, or a name | not coloured | - |

A placed word's chance falls smoothly with its place: 0.5 at the line
(019: the line is where the learner knows about half the words), with
`SLOPE` = 2.13, 019's simulation's spread. Where the curve and the status
meet they agree: within the line is 0.5 or more, past it under 0.5. A
compound is no rarer than `PARTS_FACTOR` times its rarest part (输掉 is the
83,039th word in CC-CEDICT's list, but 输 the 2,836th and 掉 the 987th),
so it is placed at 5,672.

| What moved it (`Moved`), each at most once, in this order | x |
|---|---|
| Heard (from what the PC played) on separate days before today | +0.5 a day, at most +2.5 |
| Saved | +0.5 |
| Looked up (pinned), then heard on a later day without another lookup | +1.0 |
| Looked up (pinned) in the last `FRESH` days | -1.5 |
| Looked up (pinned) `CHECK_AFTER` times since the learner said they know it | -1.5 |

A word met - heard, saved or looked up - is at least `MET`, just past red.
Today's hearing counts from tomorrow: every word of a caption was just
heard, and a colour mustn't change while it is read. What raises a word
never takes it past `EXPOSURE_CAP` (hearing isn't knowing) nor lowers it;
what lowers it does so from wherever it is. The result stays within
`LOWEST` and `HIGHEST`. The ink: red under `UNKNOWN_BELOW`, green from
`MASTERED_FROM`, the colours between them.

Cheap enough for every word of every caption: a few dictionary reads and
one logarithm a word. Plain rules: no storage, no Qt.
"""

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import IntEnum, StrEnum

from polyglotic_desktop.core.learning.levels import (
    KnownLine,
    LevelWords,
    place,
    placed_within,
)
from polyglotic_desktop.core.learning.lookups import CHECK_AFTER, LookupCount
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordStatus

SLOPE = 2.13
"""How steeply the chance falls with a word's place, per natural-log step
of it: 1.702 / 0.8 - 019's simulation's word-by-word spread as a logistic."""

SAID_KNOWN = 4.0
IMPORTED_KNOWN = 3.0
NUMBER = 3.0
LEARNING = -1.0
LOOKED_UP_NEW = -1.0
UNKNOWN = -3.0
"""Where words start (x): see the module's table."""

CURVE = (UNKNOWN, SAID_KNOWN)
"""A placed word's start is kept within these: no line makes a word less
known than one said new, nor more known than one said known."""

PARTS_FACTOR = 2
"""A compound is placed at most this many times further than its rarest
part (a guess, to tune: rarer than its parts, not much rarer)."""

UNPLACED = 30_000
"""A word nothing places is taken as this rare: red for a learner of a
few thousand words, between for a near-native one (489, real captions)."""

LEVEL_KNOWN, LEVEL_NEW = 2.0, -2.0
"""A line kept in a scheme that says no number of words has no curve."""

PER_DAY = 0.5
DAYS = 5
SAVED = 0.5
NOT_AGAIN = 1.0
FRESH_LOOKUP = -1.5
SINCE_KNOWN = -1.5
"""What moves a word (x): see the module's table."""

FRESH = timedelta(days=3)
"""A pinned lookup this recent says the learner didn't know the word just
now; older, and the word heard on a later day without another, says
they've kept it."""

MET = 0.16
"""A word the learner has met is at least this: no longer red."""

EXPOSURE_CAP = 0.80
"""What raises a word never takes it past this chance: exposure and
partial knowledge, never mastery."""

LOWEST, HIGHEST = 0.01, 0.99

UNKNOWN_BELOW = 0.15
MASTERED_FROM = 0.85

STATUS_BY_RANK = False
"""Whether a word's status reads a line kept as a level by rank too, as
links and the chance do. False keeps what a learner who set nothing sees
(their starting line is HSK 3's level): no visible change until it is
measured on real captions and shown to the founder (DECISIONS #176 (a),
2026-11-16). True: one reading everywhere."""


def _logit(p: float) -> float:
    return math.log(p / (1.0 - p))


_CAP = _logit(EXPOSURE_CAP)
_MET = _logit(MET)
_LOW, _HIGH = _logit(LOWEST), _logit(HIGHEST)


class Confidence(IntEnum):
    """How sure a status is. Three grades, not a number: nothing measured
    yet would tell 0.7 from 0.8 (349)."""

    GUESS = 1  # the app's own assumption
    LIKELY = 2  # follows from what the learner said in general, or did
    SURE = 3  # the learner said so about this word


class Reason(StrEnum):
    """Why a word has the status it has - one a learner could be told."""

    SAID = "said"  # the learner set this word's status
    IMPORTED = "imported"  # another tool did
    LOOKED_UP = "looked_up"  # they looked it up, so it isn't known
    NAME = "name"  # a name: never pointed out
    NUMBER = "number"  # a number written in numerals
    LINE = "line"  # within what they said they know
    STARTING_LINE = "starting_line"  # within the line the app assumes meanwhile
    PAST_LINE = "past_line"  # placed, past the line
    NOT_PLACED = "not_placed"  # nothing says how common it is


class Ink(IntEnum):
    """The user's three: red, the colours between, green."""

    UNKNOWN = 0  # red: never met, or far past the line
    PARTIAL = 1  # between: exposure, or partial knowledge
    MASTERED = 2  # green


def ink(chance: float) -> Ink:
    if chance < UNKNOWN_BELOW:
        return Ink.UNKNOWN
    if chance >= MASTERED_FROM:
        return Ink.MASTERED
    return Ink.PARTIAL


class Start(StrEnum):
    """Where a word's chance starts - one a learner could be told."""

    SAID_KNOWN = "said_known"
    IMPORTED_KNOWN = "imported_known"
    NUMBER = "number"
    LINE = "line"  # placed, against the line the learner set
    STARTING_LINE = "starting_line"  # placed, against the line assumed meanwhile
    LEARNING = "learning"  # in the deck
    LOOKED_UP = "looked_up"  # turned new by pinned lookups
    SAID_NEW = "said_new"
    NOT_PLACED = "not_placed"


class Moved(StrEnum):
    """What moved a word's chance from its start."""

    HEARD = "heard"  # on separate days
    SAVED = "saved"
    NOT_AGAIN = "not_again"  # looked up, then heard without another lookup
    FRESH_LOOKUP = "fresh_lookup"
    SINCE_KNOWN = "since_known"  # looked up since they said they know it


@dataclass(frozen=True, slots=True)
class Evidence:
    """What the learner did with a word besides saying what they know of
    it: the separate days they heard it on and the last (the learner's own
    day), their lookups, and whether it is saved."""

    days_heard: int = 0
    last_heard: date | None = None
    lookups: LookupCount | None = None
    saved: bool = False


NO_EVIDENCE = Evidence()


@dataclass(frozen=True, slots=True)
class Known:
    """The answer about one word: its status, how sure and why; and how
    well it is known - `chance` (0-1; None: not coloured, a name or a word
    ignored), where that started, what moved it, and the word's place."""

    status: WordStatus
    confidence: Confidence
    reason: Reason
    chance: float | None = None
    start: Start | None = None
    moved: tuple[tuple[Moved, float], ...] = ()
    place: int | None = None
    days_heard: int = 0

    @property
    def known(self) -> bool:
        """Known, or a word the learner said to ignore: either way one
        they don't want pointed out or linked."""
        return self.status in (WordStatus.KNOWN, WordStatus.IGNORED)

    @property
    def ink(self) -> Ink | None:
        """The only thing a colour mark reads; None: not coloured."""
        return None if self.chance is None else ink(self.chance)


Parts = Callable[[EntryFacts], Sequence[EntryFacts]]
"""The words a word is made of - for Chinese its characters, each a word
of its own - empty when it isn't made of others."""


def _no_evidence(_: EntryId) -> Evidence:
    return NO_EVIDENCE


def _utc_now() -> datetime:
    return datetime.now(UTC)


class WordKnowledge:
    """What the learner knows of each word in one language."""

    def __init__(
        self,
        own: Callable[[EntryId], StatusRecord | None],
        line: Callable[[], KnownLine | None],
        starting: KnownLine,
        level_words: LevelWords | None = None,
        evidence: Callable[[EntryId], Evidence] = _no_evidence,
        now: Callable[[], datetime] = _utc_now,
        day_of: Callable[[datetime], date] = lambda at: at.date(),
    ) -> None:
        """`own`: the status kept for a word, if one is (the learner's, an
        import's, or what a lookup left); `line`: the learner's line, None
        until they set one - `starting` is assumed meanwhile;
        `level_words`: about how many words a level of a scheme stands
        for, to read a line kept as a level as a rank; `evidence`: what
        the learner did with a word; `now` and `day_of`: the time, and the
        learner's day a time falls on (the PC's own)."""
        self._own = own
        self._line = line
        self._starting = starting
        self._level_words = level_words
        self._evidence = evidence
        self._now = now
        self._day_of = day_of
        self.parts: Parts | None = None
        """The words a word is made of - for Chinese its characters, each
        a word of its own - set by the wiring (`main`); None: none."""

    @classmethod
    def by_line(cls, starting_words: int) -> "WordKnowledge":
        """A language with ranks and no learning data (a basic dictionary's
        pack): nothing but a line, assumed at `starting_words` until
        `needs_no_link(..., links_from)` says where."""
        return cls(lambda _: None, lambda: None, KnownLine.words(starting_words))

    @property
    def estimating(self) -> KnownLine:
        """The line words are estimated on: the learner's, or the starting
        one until they set theirs."""
        return self._line() or self._starting

    @property
    def known_words(self) -> int | None:
        """The line as one number: "I know about N words". None only for a
        line kept in a scheme that says no number of words."""
        return self.estimating.words_known(self._level_words)

    @property
    def line_set(self) -> bool:
        """Whether the learner set the line (else it is the starting one)."""
        return self._line() is not None

    def status(self, word: EntryFacts) -> WordStatus:
        """`known(word).status`, without the chance: what a list of every
        word met reads (Words' index)."""
        return self._answer(word, None, True, STATUS_BY_RANK)[0]

    def needs_no_link(self, word: EntryFacts, links_from: int | None = None) -> bool:
        """Whether the word is one the learner knows too well to link to
        its translation (word links "past what I know", 323): the same
        question as if their line were at `links_from`, if they moved where
        links start. A name is placed as any word is (338). Asked of every
        word a caption paints, so it reads the status alone, as
        `Known.known` does, and makes no `Known`."""
        status = self._answer(word, links_from, False, True)[0]
        return status is WordStatus.KNOWN or status is WordStatus.IGNORED

    def links_answer(self, word: EntryFacts, links_from: int | None = None) -> Known:
        """The status word links read, how sure and why (no chance): the
        line read as a rank, a name placed as any word, as if the line were
        at `links_from` if given."""
        return Known(*self._answer(word, links_from, False, True))

    def known(self, word: EntryFacts) -> Known:
        """The one question."""
        return self.each((word,))[0]

    def each(self, words: Sequence[EntryFacts]) -> list[Known]:
        """`known` for every word of a caption, the time read once."""
        now = self._now()
        today = self._day_of(now)
        line = self.known_words
        line_set = self.line_set
        # the two readings differ only for a line kept as a level
        one_reading = STATUS_BY_RANK or not self.estimating.by_level
        found = []
        for word in words:
            answer = Known(*self._answer(word, None, True, STATUS_BY_RANK))
            if answer.status is not WordStatus.IGNORED and not word.is_name:
                by_rank = answer if one_reading else self.links_answer(word)
                answer = self._chance(word, answer, by_rank, line, line_set, now, today)
            found.append(answer)
        return found

    # -- the status ----------------------------------------------------------------

    def _answer(
        self, word: EntryFacts, as_if_knowing: int | None, names: bool, by_rank: bool
    ) -> tuple[WordStatus, Confidence, Reason]:
        """The status, how sure and why. `names`: a name is ignored (links
        place it as any word); `by_rank`: a line kept as a level is read
        as a rank too (`STATUS_BY_RANK`)."""
        own = self._own(word.entry_id)
        if own is not None:
            if own.source is StatusSource.LEARNER:
                return own.status, Confidence.SURE, Reason.SAID
            if own.source is StatusSource.IMPORTED:
                return own.status, Confidence.LIKELY, Reason.IMPORTED
            # estimated and kept: pinned lookups turned an assumed-known word new
            return own.status, Confidence.LIKELY, Reason.LOOKED_UP
        if names and word.is_name:
            return WordStatus.IGNORED, Confidence.GUESS, Reason.NAME
        if word.is_number:  # 二十, as 20 is (polyglotic-hq 360)
            return WordStatus.KNOWN, Confidence.LIKELY, Reason.NUMBER
        return self._by_line(word, as_if_knowing, by_rank)

    def _by_line(
        self, word: EntryFacts, as_if_knowing: int | None, by_rank: bool
    ) -> tuple[WordStatus, Confidence, Reason]:
        """The answer from what the learner said they know in general."""
        said = self._line()
        if as_if_knowing is not None:
            line = KnownLine.words(as_if_knowing)
        else:
            line = said or self._starting
        chosen = said is not None or as_if_knowing is not None
        sure = Confidence.LIKELY if chosen else Confidence.GUESS
        if self._within(word, line) if by_rank else line.knows(word):
            return (
                WordStatus.KNOWN,
                sure,
                Reason.LINE if chosen else Reason.STARTING_LINE,
            )
        if place(word) is None and not (line.by_level and word.level is not None):
            return WordStatus.NEW, Confidence.GUESS, Reason.NOT_PLACED
        return WordStatus.NEW, sure, Reason.PAST_LINE

    def _within(self, word: EntryFacts, line: KnownLine) -> bool:
        """Whether the word is within the line, read as a rank: its place
        no further than the number of words the line stands for - or, a
        line kept as a level, at its own levels too."""
        words = line.words_known(self._level_words)
        if words is None:
            return line.knows(word)
        return placed_within(word, words) or line.knows(word)

    # -- the chance ------------------------------------------------------------------

    def _chance(
        self,
        word: EntryFacts,
        answer: Known,
        by_rank: Known,
        line: int | None,
        line_set: bool,
        now: datetime,
        today: date,
    ) -> Known:
        start, x, at = self._start(word, by_rank, line, line_set)
        evidence = self._evidence(word.entry_id)
        moved: list[tuple[Moved, float]] = []
        raised = x
        # today's hearing counts from tomorrow: a caption's words were all just
        # heard, and what was heard today is the same day, not another
        days = evidence.days_heard - (1 if evidence.last_heard == today else 0)
        last = evidence.last_heard if evidence.last_heard != today else None
        if days > 0:
            step = PER_DAY * min(days, DAYS)
            moved.append((Moved.HEARD, step))
            raised += step
        if evidence.saved:
            moved.append((Moved.SAVED, SAVED))
            raised += SAVED
        lookups = evidence.lookups
        fresh = False
        if lookups is not None and lookups.pinned and lookups.last is not None:
            fresh = now - lookups.last < FRESH
            if not fresh and last is not None and last > self._day_of(lookups.last):
                moved.append((Moved.NOT_AGAIN, NOT_AGAIN))
                raised += NOT_AGAIN
        if days > 0 or evidence.saved or bool(lookups and lookups.pinned):
            raised = max(raised, _MET)
        if raised > x:  # never past the cap, nor below where it started
            x = max(x, min(raised, _CAP))
        if fresh:
            moved.append((Moved.FRESH_LOOKUP, FRESH_LOOKUP))
            x += FRESH_LOOKUP
        if (
            lookups is not None
            and start is Start.SAID_KNOWN
            and lookups.pinned_since_known >= CHECK_AFTER
        ):
            moved.append((Moved.SINCE_KNOWN, SINCE_KNOWN))
            x += SINCE_KNOWN
        x = min(max(x, _LOW), _HIGH)
        chance = 1.0 / (1.0 + math.exp(-x))
        return Known(
            answer.status,
            answer.confidence,
            answer.reason,
            chance,
            start,
            tuple(moved),
            at,
            max(0, days),
        )

    def _start(
        self, word: EntryFacts, answer: Known, line: int | None, line_set: bool
    ) -> tuple[Start, float, int | None]:
        """Where the word's chance starts: why, x, and its place if placed."""
        reason, status = answer.reason, answer.status
        if reason in (Reason.SAID, Reason.IMPORTED):
            if status is WordStatus.KNOWN:
                if reason is Reason.SAID:
                    return Start.SAID_KNOWN, SAID_KNOWN, None
                return Start.IMPORTED_KNOWN, IMPORTED_KNOWN, None
            if status is WordStatus.LEARNING:
                return Start.LEARNING, LEARNING, None
            return Start.SAID_NEW, UNKNOWN, None
        if reason is Reason.LOOKED_UP:
            return Start.LOOKED_UP, LOOKED_UP_NEW, None
        if reason is Reason.NUMBER:
            return Start.NUMBER, NUMBER, None
        start = Start.LINE if line_set else Start.STARTING_LINE
        at = self._placed(word)
        if reason is Reason.NOT_PLACED:
            if line is None:  # a line said by level alone: no curve
                return Start.NOT_PLACED, UNKNOWN, None
            if at is None:  # nor its parts
                return Start.NOT_PLACED, _curve(UNPLACED, line), None
            return start, _curve(at, line), at
        # by the line: within it, or placed past it
        if line is None or at is None:  # a line said by level alone
            known = status is WordStatus.KNOWN
            return start, LEVEL_KNOWN if known else LEVEL_NEW, at
        return start, _curve(at, line), at

    def _placed(self, word: EntryFacts) -> int | None:
        """The word's place - or its rarest part's, `PARTS_FACTOR` times,
        where that is nearer and every part is placed."""
        at = place(word)
        found = self.parts(word) if self.parts is not None else ()
        if len(found) < 2:
            return at
        each = [place(part) for part in found]
        if any(p is None for p in each):
            return at
        by_parts = PARTS_FACTOR * max(p for p in each if p is not None)
        return by_parts if at is None else min(at, by_parts)


def _curve(at: int, line: int) -> float:
    if line <= 0:  # "just starting": nothing known yet
        return UNKNOWN
    x = SLOPE * math.log(line / max(at, 1))
    return min(max(x, CURVE[0]), CURVE[1])


def curve(at: int, line: int) -> float:
    """The chance of a word placed `at` with nothing but a line of `line`
    words to go on."""
    return 1.0 / (1.0 + math.exp(-_curve(at, line)))
