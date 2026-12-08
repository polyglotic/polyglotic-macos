"""What the learner knows, one model (polyglotic-hq 1721 section 2.6,
2402; 349's design, built by 373): each kind of evidence, which one wins,
how sure the answer is, the line read as a rank - and that word links and
every word's status answer exactly as they did before it (no change a
learner sees, DECISIONS #176 (a)). Made-up words."""

from datetime import UTC, datetime

from tests.learning.fakes import facts

from polyglotic_desktop.core.learning.knowing import (
    Confidence,
    Known,
    Reason,
    WordKnowledge,
)
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.shared import EntryFacts, EntryId, Level, WordStatus

AT = datetime(2026, 11, 16, tzinfo=UTC)
COMMON = facts("的", level=1, rank=1, level_words=300)
MIDDLE = facts("旅游", level=2, rank=468, level_words=500)
RARE = facts("榴莲", level=None, rank=30000)
OUT_OF_SYLLABUS = facts("与", level=4, rank=27, level_words=2000)
UNPLACED = facts("中的", level=None, rank=None)
PART = facts("中", level=1, rank=14, level_words=300)
NAME = facts("张伟", level=None, rank=None, is_name=True)
TWENTY = EntryFacts(EntryId("test:二十"), None, None, False, None, is_number=True)


def hsk_words(scheme: str, level: int) -> int | None:
    if scheme != "hsk-2025":
        return None  # as HSK 3.0's 2021 standard: no number of words
    return (0, 300, 500, 1000, 2000, 3600, 5400, 11000)[level]


class Learner:
    """A `WordKnowledge` over statuses and a line a test sets."""

    def __init__(self) -> None:
        self.own: dict[EntryId, StatusRecord] = {}
        self.line: KnownLine | None = None
        self.knowledge = WordKnowledge(
            self.own.get,
            lambda: self.line,
            KnownLine.starting("hsk-2025"),
            hsk_words,
        )

    def says(
        self,
        word: EntryFacts,
        status: WordStatus,
        source: StatusSource = StatusSource.LEARNER,
    ) -> None:
        self.own[word.entry_id] = StatusRecord(status, source, AT)

    def of(self, word: EntryFacts, as_if_knowing: int | None = None) -> Known:
        """The answer word links read (`links_answer`)."""
        return self.knowledge.links_answer(word, as_if_knowing)


def test_until_the_learner_says_anything_every_answer_is_a_guess() -> None:
    """The starting line (HSK 3, about 1,000 words) is the app's own
    assumption, and the answer says so."""
    learner = Learner()
    assert learner.of(COMMON) == Known(
        WordStatus.KNOWN, Confidence.GUESS, Reason.STARTING_LINE
    )
    assert learner.of(RARE) == Known(WordStatus.NEW, Confidence.GUESS, Reason.PAST_LINE)
    assert learner.of(NAME) == Known(
        WordStatus.NEW, Confidence.GUESS, Reason.NOT_PLACED
    )


def test_the_line_is_one_number_of_words() -> None:
    """No levels (the user, DECISIONS #176 (b)): the line is "I know about
    N words", and a level kept from before reads as its number."""
    learner = Learner()
    assert learner.knowledge.known_words == 1000  # HSK 3, the starting line
    assert not learner.knowledge.line_set
    learner.line = KnownLine.words(2500)
    assert learner.knowledge.known_words == 2500
    assert learner.knowledge.line_set
    learner.line = KnownLine.picked(Level("hsk-2025", 5))
    assert learner.knowledge.known_words == 3600
    learner.line = KnownLine.picked(Level("hsk-2021", 5))
    assert learner.knowledge.known_words is None  # the scheme says no number


def test_the_line_the_learner_set_answers_as_likely() -> None:
    learner = Learner()
    learner.line = KnownLine.words(1000)
    assert learner.of(MIDDLE) == Known(WordStatus.KNOWN, Confidence.LIKELY, Reason.LINE)
    assert learner.of(RARE) == Known(
        WordStatus.NEW, Confidence.LIKELY, Reason.PAST_LINE
    )
    learner.line = KnownLine.words(300)
    assert not learner.of(MIDDLE).known


def test_a_level_kept_from_before_is_read_as_its_number_of_words() -> None:
    """与 is HSK 4 and the 27th commonest word: a learner of HSK 3 (about
    1,000 words) knows it by its rank; 旅游 by its level."""
    learner = Learner()
    learner.line = KnownLine.picked(Level("hsk-2025", 3))
    assert learner.of(OUT_OF_SYLLABUS).known
    assert learner.knowledge.status(OUT_OF_SYLLABUS) is WordStatus.NEW
    assert learner.of(MIDDLE).known
    assert not learner.of(RARE).known


def test_a_level_in_a_scheme_that_says_no_number_is_read_by_level() -> None:
    learner = Learner()
    learner.line = KnownLine.picked(Level("hsk-2021", 3))
    assert learner.of(MIDDLE).known  # level 2
    assert not learner.of(OUT_OF_SYLLABUS).known  # level 4, as before 323


def test_what_the_learner_said_about_a_word_wins_and_is_sure() -> None:
    learner = Learner()
    learner.line = KnownLine.words(1000)
    learner.says(MIDDLE, WordStatus.NEW)  # "new again"
    learner.says(RARE, WordStatus.KNOWN)
    learner.says(NAME, WordStatus.IGNORED)
    assert learner.of(MIDDLE) == Known(WordStatus.NEW, Confidence.SURE, Reason.SAID)
    assert learner.of(RARE) == Known(WordStatus.KNOWN, Confidence.SURE, Reason.SAID)
    assert learner.of(NAME).known  # ignored: not pointed out either
    # wherever the line is asked to be ("Start links at")
    assert not learner.of(MIDDLE, 5000).known and learner.of(RARE, 500).known


def test_an_import_is_likely_and_a_lookup_says_not_known() -> None:
    learner = Learner()
    learner.line = KnownLine.words(1000)
    learner.says(RARE, WordStatus.KNOWN, StatusSource.IMPORTED)
    assert learner.of(RARE) == Known(
        WordStatus.KNOWN, Confidence.LIKELY, Reason.IMPORTED
    )
    # a pinned lookup of a word only assumed known (`Vocabulary.looked_up`)
    learner.says(MIDDLE, WordStatus.NEW, StatusSource.ESTIMATED)
    assert learner.of(MIDDLE) == Known(
        WordStatus.NEW, Confidence.LIKELY, Reason.LOOKED_UP
    )


def test_a_number_in_numerals_is_known_unless_the_learner_said_otherwise() -> None:
    learner = Learner()
    assert learner.of(TWENTY) == Known(
        WordStatus.KNOWN, Confidence.LIKELY, Reason.NUMBER
    )
    learner.says(TWENTY, WordStatus.NEW)
    assert not learner.of(TWENTY).known


def test_start_links_at_asks_as_if_the_line_were_elsewhere() -> None:
    learner = Learner()
    learner.line = KnownLine.words(3000)
    assert learner.of(MIDDLE).known and not learner.of(MIDDLE, 300).known
    assert learner.of(RARE, 50000) == Known(
        WordStatus.KNOWN, Confidence.LIKELY, Reason.LINE
    )


def test_a_language_with_ranks_alone_answers_by_a_line() -> None:
    """A basic dictionary's language keeps no learning data (decision
    0035): the same question, with a line and nothing else."""
    russian = WordKnowledge.by_line(1000)
    common = facts("и", None, 1)
    boundary = facts("слово", None, 1000)
    just_past = facts("земля", None, 1001)
    rarer = facts("природа", None, 1800)
    assert russian.links_answer(common) == Known(
        WordStatus.KNOWN, Confidence.GUESS, Reason.STARTING_LINE
    )
    assert not russian.links_answer(rarer).known
    assert russian.links_answer(boundary).known
    assert not russian.links_answer(just_past).known
    assert russian.links_answer(rarer, 2000) == Known(
        WordStatus.KNOWN, Confidence.LIKELY, Reason.LINE
    )
    assert russian.known_words == 1000


def test_a_name_is_ignored_in_its_status_and_placed_for_links() -> None:
    learner = Learner()
    learner.line = KnownLine.words(1000)
    known = learner.knowledge.known(NAME)
    assert (known.status, known.reason, known.chance) == (
        WordStatus.IGNORED,
        Reason.NAME,
        None,
    )
    assert learner.of(NAME).reason is Reason.NOT_PLACED  # as links read it
