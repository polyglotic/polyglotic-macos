"""LearningStore: the learner's own learning data, kept on this PC.

The learner's level, the word statuses they set (and those Learning
estimated from a lookup), saved words with their source
sentences, saved sentences, exposure counts, each day's coverage and listening time,
our curriculum's active set, the histories of
statuses and of the known line, and named word sets.
Core's Learning reads it all once at start
and writes each change through this port; it gives the values their
meaning (statuses, sources, the known line).

Privacy (DOMAIN.md, "Data and privacy"): a saved word's source sentence, saved sentences,
the exposure counts and the days' coverage and listening stay on this PC. What goes to the server - entry
IDs and times - is sent by the connection, not read from here.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple, Protocol


@dataclass(frozen=True)
class StoredLevel:
    """The learner's level, as two values (from when it was a curve):
    `words` and how many of the most common words they know; or a level
    scheme (`hsk-2025`) and the point half a level above the level picked
    (`core.learning.levels.KnownLine.stored`)."""

    scheme: str
    midpoint: float


@dataclass(frozen=True)
class StoredStatus:
    """A word status set explicitly - `status` is `new`, `learning`,
    `known` or `ignored`; `source` is `estimated`, `learner` or
    `imported`. `at` is timezone-aware (UTC)."""

    entry_id: str
    status: str
    source: str
    at: datetime


@dataclass(frozen=True)
class StoredSavedWord:
    """A saved word, with what it was saved with: its headword and
    traditional form, reading, a short meaning, and the line it was saved
    from with that line's translation (the user's own data)."""

    entry_id: str
    headword: str
    traditional: str
    reading: str
    meaning: str
    source_sentence: str
    source_translation: str
    saved_at: datetime
    note: str = ""
    note_edited_at: datetime | None = None


@dataclass(frozen=True)
class StoredSentencePart:
    """A clause of a saved sentence: what was said (as much as was
    selected), its translation, the word links between them - each
    `(original start, end, translation start, end, key)` - and the
    speaker's label."""

    original: str
    translation: str
    links: tuple[tuple[int, int, int, int, bool], ...]
    speaker: str


@dataclass(frozen=True)
class StoredSentence:
    """A saved sentence (version 9): each side's text,
    its parts, the language of its translation ("" for none), its
    time it was saved (the user's own data, kept on this
    PC)."""

    id: str
    original: str
    translation: str
    parts: tuple[StoredSentencePart, ...]
    translation_language: str
    saved_at: datetime
    session_id: str | None = None
    line_number: int | None = None
    export_revised_at: datetime | None = None
    spoken_language: str = ""
    start_line_id: str | None = None
    start_word_index: int | None = None
    end_line_id: str | None = None
    end_word_index: int | None = None
    clip_start_ms: int | None = None
    clip_end_ms: int | None = None
    edited_text: str | None = None


@dataclass(frozen=True)
class StoredDeckWord:
    """A word the learner put in the deck, with the line it was in when they
    did (`sentence`, `translation`: the user's own data, kept on this PC)
    and what it says about the entry, so it can be exported even if the
    word was never saved."""

    entry_id: str
    headword: str
    traditional: str
    reading: str
    meaning: str
    sentence: str
    translation: str
    learned_at: datetime


@dataclass(frozen=True)
class StoredAnkiExport:
    """When a word was last written to an Anki file of a kind (`kind`:
    "deck" or "csv" - each remembers its own)."""

    entry_id: str
    exported_at: datetime
    kind: str = "deck"


@dataclass(frozen=True)
class StoredLookups:
    """How often a word was looked up on this PC and when last
    (version 8): pinned (a click) and on hover;
    `pinned_since_known`: pinned lookups since the learner last said they
    know it."""

    entry_id: str
    pinned: int
    hovered: int
    last_at: datetime
    pinned_since_known: int = 0


class StoredExposures(NamedTuple):
    """How many finished captions an entry was heard in: from what the PC
    played (`heard`), from the user's own mic (`heard_by_you`), and from
    the PC since it last went into the deck (`heard_in_deck`).

    A named tuple, not a dataclass like the rest: there's one for every
    word met, all read at start - 30,000 for a long-time learner - and a
    frozen dataclass takes about three times as long to make."""

    entry_id: str
    heard: int
    heard_by_you: int
    heard_in_deck: int
    first_heard: date | None = None
    """The UTC day it was first heard from what the PC played; None if not,
    or before the app kept it."""
    days_heard: int = 0
    """The separate days it was heard on from what the PC played - the
    learner's own days (version 11)."""
    last_heard: date | None = None
    """The last of them, the learner's day; None if not heard."""


@dataclass(frozen=True)
class StoredCoverage:
    """A UTC day's coverage: the tokens of its finished captions from what
    the PC played that were known (names included), in the deck and new
    as each caption finished - or a change to them (negative when a join
    or a withdrawal takes a caption's back). Never sent anywhere."""

    day: date
    known: int
    deck: int
    new: int


@dataclass(frozen=True)
class StoredListening:
    """Seconds of listening with captions on, on a UTC day, from a source
    category (`browser`, `video`, `call`, `game`, `music`, `system`,
    `other`) - or seconds to add to them. Never sent anywhere."""

    day: date
    category: str
    seconds: float


class StoredCurriculumWord(NamedTuple):
    """A word our curriculum's active set keeps: whether it is in the set or retired
    (`standing`: `in`, `retired`), why it came in (`came`: `heard`,
    `order`), when it entered (UTC), the separate days it has been met on
    since and the last of them (the learner's day), the sittings begun
    while it was in, and when it retired. Never sent anywhere."""

    entry_id: str
    standing: str
    came: str
    entered_at: datetime
    days_met: int = 0
    last_day: date | None = None
    sittings: int = 0
    retired_at: datetime | None = None


@dataclass(frozen=True)
class StoredStatusChange:
    """One change of a word's status, as it happened: what it was before (estimated
    or set) and after, who set
    it (`source`: `learner`, `estimated`, `imported`, `server`) and when
    (UTC). Kept in order, never changed; never sent anywhere."""

    entry_id: str
    before: str
    after: str
    source: str
    at: datetime


@dataclass(frozen=True)
class StoredStatusEdit:
    """One planned mark, including any reset of lookups since Known."""

    status: StoredStatus
    reset: StoredLookups | None
    history: StoredStatusChange


type StatusBatch = tuple[StoredStatusEdit, ...]


class StatusBatchResult(StrEnum):
    """Only COMMITTED permits publication. UNCERTAIN and DAMAGED require recovery."""

    COMMITTED = "committed"
    REJECTED = "rejected"  # no edit attempted
    FAILED = "failed"  # rolled back
    UNCERTAIN = "uncertain"
    DAMAGED = "damaged"


@dataclass(frozen=True)
class StoredLineChange:
    """One move of the known line: where it went (`scheme` and
    `midpoint`, as `StoredLevel`; both None: no line set any more), how
    (`source`: `picked`, `words`, `first_known`, `restored`) and when
    (UTC). Kept in order, never changed; never sent anywhere."""

    scheme: str | None
    midpoint: float | None
    source: str
    at: datetime


@dataclass(frozen=True)
class StoredSetWord:
    """A word of a named word set (the quiet view's chosen words,
    `quiet`, so a later learning mode reads the same set), with where it
    came from (`sources`: `curriculum`, `load`, `saved`) and when it was
    added (UTC). Never sent anywhere."""

    name: str
    entry_id: str
    sources: tuple[str, ...]
    added_at: datetime


@dataclass(frozen=True)
class LearningSnapshot:
    """Everything stored, as read at start. `level` is None until the
    learner has picked one (first run)."""

    level: StoredLevel | None
    statuses: Sequence[StoredStatus]
    saved_words: Sequence[StoredSavedWord]
    exposures: Sequence[StoredExposures]
    deck_words: Sequence[StoredDeckWord] = ()
    anki_exports: Sequence[StoredAnkiExport] = ()
    coverage: Sequence[StoredCoverage] = ()
    listening: Sequence[StoredListening] = ()
    lookups: Sequence[StoredLookups] = ()
    curriculum_words: Sequence[StoredCurriculumWord] = ()
    set_words: Sequence[StoredSetWord] = ()


class LearningDataProblem(StrEnum):
    """Why the learning data file couldn't be read.
    Content-free: the log and `--check-install`'s report carry it as it
    is."""

    DAMAGED = "damaged"
    """Not readable as SQLite, or SQLite's own check finds it damaged: cut
    off, or overwritten in places."""
    NOT_LEARNING_DATA = "not_learning_data"
    """A SQLite file, but not the app's learning data."""
    FOLDER = "folder"
    """A folder where the file should be."""


@dataclass(frozen=True)
class SetAsideLearningData:
    """A learning data file that couldn't be read, renamed aside - never
    deleted or written over - with a new one started in its place."""

    path: Path
    """Where it's kept now, beside the new one:
    `learning.sqlite.damaged-<UTC time>`."""
    problem: LearningDataProblem


class LearningStore(Protocol):
    """Where the learner's learning data is kept on the PC."""

    def load(self) -> LearningSnapshot:
        """Everything stored that can be read. A new store holds no level
        and nothing else. A row that can't be read - garbled, or with a
        value this app doesn't know - is left out and kept as it is; a store with
        more of them than a few garbled
        rows explain is refused, by raising."""
        ...

    def save_level(self, level: StoredLevel) -> None: ...

    def clear_level(self) -> None:
        """No level kept any more - the learner took back a quick mark
        made before they set one: `load` reads None,
        and so does a store started again."""
        ...

    def save_status(self, status: StoredStatus) -> None:
        """Adds or replaces the entry's status."""
        ...

    def submit_status_batch(
        self,
        edits: StatusBatch,
        post: Callable[[Callable[[], None]], None],
        done: Callable[[StatusBatchResult], None],
    ) -> None:
        """Commit the edits and their ordered history together. The owner
        supplies one edit per entry and keeps conflicting writes out until
        completion. Direct stores call done inline. A background store uses
        post once, even on rejection. Keep post available through shutdown
        and drain its callbacks before replacing the owner."""
        ...

    def save_word(self, word: StoredSavedWord) -> None:
        """Adds or replaces the saved word."""
        ...

    def delete_word(self, entry_id: str) -> None: ...

    def saved_sentences(self) -> Sequence[StoredSentence]:
        """The saved sentences that can be read - read when they're first
        wanted, not at the start (`load`): a learner's thousands of them
        would slow every start. One that can't be read
        is left out and kept, as `load` leaves a row out."""
        ...

    def saved_sentence_lines(self, session_id: str) -> Sequence[int]:
        """Distinct archived lines with a saved sentence, in transcript order."""
        ...

    def saved_sentence_at(
        self, session_id: str, line_number: int
    ) -> StoredSentence | None:
        """The sentence saved at one durable History line, if there is one."""
        ...

    def save_sentence(
        self, sentence: StoredSentence, clear_export: str | None = None
    ) -> None:
        """Save the sentence and clear its optional export key in one write."""
        ...

    def delete_sentence(self, sentence_id: str) -> None: ...

    def save_deck_word(self, word: StoredDeckWord) -> None:
        """Adds or replaces the entry's deck word."""
        ...

    def delete_deck_word(self, entry_id: str) -> None: ...

    def save_anki_exports(self, exports: Iterable[StoredAnkiExport]) -> None:
        """Adds or replaces these entries' export times."""
        ...

    def save_curriculum_words(self, words: Sequence[StoredCurriculumWord]) -> None:
        """Adds or replaces these words of our curriculum's set, together."""
        ...

    def delete_curriculum_words(self, entry_ids: Sequence[str]) -> None:
        """Deletes these words of our curriculum's set."""
        ...

    def add_status_changes(self, changes: Sequence[StoredStatusChange]) -> None:
        """Adds to the history of statuses, in order; never changes it."""
        ...

    def add_line_change(self, change: StoredLineChange) -> None:
        """Adds to the history of the known line; never changes it."""
        ...

    def status_changes(self) -> Sequence[StoredStatusChange]:
        """The history of statuses, in the order it was kept (the map a week ago);
        rows that can't be read left out."""
        ...

    def line_changes(self) -> Sequence[StoredLineChange]:
        """The history of the known line, in order; rows that can't
        be read left out."""
        ...

    def save_set_words(self, words: Sequence[StoredSetWord]) -> None:
        """Adds or replaces these words of their named sets, together."""
        ...

    def delete_set_words(self, name: str, entry_ids: Sequence[str]) -> None:
        """Takes these words out of the set `name`."""
        ...

    def save_lookups(self, lookups: StoredLookups) -> None:
        """Adds or replaces a word's lookups."""
        ...

    def forget_entry(self, entry_id: str) -> None:
        """Deletes the entry's status, saved word, deck word, export time,
        exposure counts, lookups, its place in the learning load and in our
        curriculum's set and in named word sets (not its daily counts or
        the histories) - for an entry merged into another, once its data
        has been saved under the new ID."""
        ...

    def save_exposures(
        self, counts: Sequence[StoredExposures], daily: Mapping[date, Mapping[str, int]]
    ) -> None:
        """Replaces these entries' counts, and adds `daily` - per UTC date,
        per entry, a change in the number of captions it was heard in from
        what the PC played (not the mic) - to the daily counts kept for
        sharing, if the learner opts in (protocol.md's `exposures`)."""
        ...

    def daily_exposures(self, day: date) -> Mapping[str, int]:
        """The daily counts for `day` (UTC), per entry; entries at 0 left out."""
        ...

    def exposure_days(self) -> Sequence[date]:
        """The UTC dates daily counts are kept for, oldest first."""
        ...

    def days_to_hand_over(self) -> Sequence[date]:
        """The UTC dates with daily counts not handed over yet, oldest first."""
        ...

    def mark_handed_over(self, days: Iterable[date]) -> None:
        """These days' counts were handed over (shared if the learner opted
        in): kept, and not handed over again."""
        ...

    def forget_daily_exposures(self, days: Iterable[date]) -> None:
        """Deletes these days' daily counts, and that they were handed over
        (once they're 8 weeks old)."""
        ...

    def add_coverage(self, changes: Iterable[StoredCoverage]) -> None:
        """Adds each change to its day's coverage (a day not kept yet starts
        at 0)."""
        ...

    def add_listening(self, listened: Iterable[StoredListening]) -> None:
        """Adds the seconds to their day's and category's (a day not kept yet
        starts at 0)."""
        ...

    def delete_learning_data(self) -> None:
        """Deletes every status, saved word, saved sentence, deck word,
        export time, exposure count, daily count, day's coverage and
        listening, lookup count, the learning load's words, our curriculum's
        set, the histories of statuses and of the known line and the named
        word sets - the learner deleted their learning data. The level stays.
        None of what's deleted stays readable in the store's files, and any
        copy of the store set aside after damage (`SetAsideLearningData`) is
        deleted whole: it holds the same data."""
        ...
