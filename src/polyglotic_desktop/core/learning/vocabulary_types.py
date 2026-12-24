"""Shared types, constants, and storage conversion helpers for Vocabulary."""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from functools import wraps
from typing import TYPE_CHECKING, Any, Concatenate

from polyglotic_desktop.core.learning.exposures import ExposureCount
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import (
    SavedSentence,
    SentenceId,
    SentenceLink,
    SentencePart,
)
from polyglotic_desktop.core.learning.statuses import StatusRecord
from polyglotic_desktop.core.shared import EntryFacts, EntryId, LearningEvent
from polyglotic_desktop.ports.anki_deck import DeckNote, DeckSentence
from polyglotic_desktop.ports.dictionary import Gender
from polyglotic_desktop.ports.learning import (
    StoredSavedWord,
    StoredSentence,
    StoredSentencePart,
)

KEEP_DAILY_WEEKS = 8
"""Daily counts per entry are kept on this PC this long, then deleted
(decision 0041)."""

QUIET_SET = "quiet"

FROM_SERVER = "server"
"""A status change's source in the history when it came from the server
(set on another PC, or this one before)."""


class LineSource(StrEnum):
    """How the known line moved, in its history."""

    PICKED = "picked"  # a level picked
    WORDS = "words"  # "I know about N words"
    FIRST_KNOWN = "first_known"  # "Mark the first N words known"
    RESTORED = "restored"  # Undo or Reset after a quick mark


KEEP_HEARING_MIN = 2
"""A word is in "words you keep hearing" once heard in this many captions
(a guess, to tune)."""

FactsLookup = Callable[[EntryId, str], EntryFacts | None]
"""The facts about an entry for a learner in a level scheme (entry ID,
scheme ID) - None if the dictionary no longer has it."""


@dataclass(frozen=True)
class EntryText:
    """What a saved word keeps from its dictionary entry: the headword, its
    traditional form, the reading and a short meaning."""

    headword: str
    traditional: str
    reading: str
    meaning: str
    genders: tuple[Gender, ...] = ()


Describe = Callable[[EntryId], EntryText | None]
"""An entry's text from this PC's dictionary - None if it hasn't got it."""


class Changed(StrEnum):
    LEVEL = "level"
    STATUSES = "statuses"
    SAVED_WORDS = "saved_words"
    EXPOSURES = "exposures"  # exposures, or the days' coverage or listening
    SENTENCES = "sentences"  # saved sentences


@dataclass(frozen=True)
class VocabularyChanged:
    """Something views show has changed; not sent anywhere."""

    what: Changed
    unsaved: tuple[EntryId, ...] = field(default=(), compare=False)


Listener = Callable[[LearningEvent | VocabularyChanged], None]


@dataclass(frozen=True)
class VocabularyRow:
    """A word the learner has met (heard, looked up, saved or set), as the
    vocabulary list shows it."""

    entry_id: EntryId
    status: StatusRecord
    exposures: ExposureCount
    saved: SavedWord | None


@dataclass(frozen=True)
class FactsRead:
    """Words' facts read ahead, in the scheme `scheme`
    (`Vocabulary.facts_to_read`): only those the dictionary had."""

    scheme: str
    found: Mapping[EntryId, EntryFacts]


class AnkiFormat(StrEnum):
    """The kind of file an Anki export writes. Each remembers its own
    exports: "only words not exported yet" is the words
    not yet in a file of that kind - a learner who keeps a deck file for
    Anki and a CSV for something else wants each to get every word once,
    and the CSV after a deck file came out empty."""

    DECK = "deck"
    CSV = "csv"


@dataclass(frozen=True)
class AnkiExport:
    """The words for Anki as a CSV file's text and as notes for a deck
    file (same words, same GUIDs), and the entries in them - to mark as
    exported (`Vocabulary.mark_exported`) once the file is written."""

    text: str
    notes: tuple[DeckNote, ...]
    entry_ids: tuple[EntryId, ...]
    """The words' entries, then each saved sentence's `sentence_key`."""
    sentences: tuple[DeckSentence, ...] = ()

    @property
    def counts(self) -> tuple[int, int]:
        """How many words, and how many sentences, it holds."""
        return words_and_sentences(self.entry_ids)


def sentence_key(sentence_id: SentenceId) -> EntryId:
    """A saved sentence as Anki exports remember it, beside the words'
    entries (`Vocabulary.mark_exported`): `sentence:<its ID>`, which no
    dictionary entry ID is (they start with their dictionary's name)."""
    return EntryId(f"sentence:{sentence_id}")


def words_and_sentences(entry_ids: Iterable[EntryId]) -> tuple[int, int]:
    """How many of `entry_ids` are words, and how many sentences
    (`sentence_key`)."""
    ids = tuple(entry_ids)
    sentences = sum(1 for e in ids if e.startswith("sentence:"))
    return len(ids) - sentences, sentences


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _local_day(at: datetime) -> date:
    """The day `at` falls on by the PC's own clock: the learner's day."""
    return at.astimezone().date()


_NEVER = datetime.min.replace(tzinfo=UTC)


def _admitted[R, **P](
    method: Callable[Concatenate[Any, P], R],
) -> Callable[Concatenate[Any, P], R]:
    """Reserve an opted-in vocabulary for a complete synchronous edit."""

    @wraps(method)
    def write(self: Any, /, *args: P.args, **kwargs: P.kwargs) -> R:
        if self._owner is None:
            return method(self, *args, **kwargs)
        with self._owner.writing():
            return method(self, *args, **kwargs)

    return write


def _latest_first(found: tuple[datetime | None, EntryId]) -> tuple[float, str]:
    at, entry_id = found
    return (-(at.timestamp() if at else 0.0), entry_id)


def _stored_word(word: SavedWord) -> StoredSavedWord:
    return StoredSavedWord(
        word.entry_id,
        word.headword,
        word.traditional,
        word.reading,
        word.meaning,
        word.source_sentence,
        word.source_translation,
        word.saved_at,
        word.note,
        word.note_edited_at,
    )


def _stored_sentence(sentence: SavedSentence) -> StoredSentence:
    return StoredSentence(
        sentence.id,
        sentence.original,
        sentence.translation,
        tuple(
            StoredSentencePart(
                p.original,
                p.translation,
                tuple((*k.original, *k.translation, k.key) for k in p.links),
                p.speaker,
            )
            for p in sentence.parts
        ),
        sentence.translation_language,
        sentence.saved_at,
        sentence.session_id,
        sentence.line_number,
        sentence.export_revised_at,
        sentence.spoken_language,
        sentence.start_line_id,
        sentence.start_word_index,
        sentence.end_line_id,
        sentence.end_word_index,
        sentence.clip_start_ms,
        sentence.clip_end_ms,
        sentence.edited_text,
    )


def _sentence(stored: StoredSentence) -> SavedSentence:
    return SavedSentence(
        stored.id,
        stored.original,
        stored.translation,
        tuple(
            SentencePart(
                p.original,
                p.translation,
                tuple(SentenceLink((a, b), (c, d), key) for a, b, c, d, key in p.links),
                p.speaker,
            )
            for p in stored.parts
        ),
        stored.saved_at,
        stored.translation_language,
        stored.session_id,
        stored.line_number,
        stored.export_revised_at,
        stored.spoken_language,
        stored.start_line_id,
        stored.start_word_index,
        stored.end_line_id,
        stored.end_word_index,
        stored.clip_start_ms,
        stored.clip_end_ms,
        stored.edited_text,
    )


if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from polyglotic_desktop.core.learning.coverage import Coverage, CoverageCounter
    from polyglotic_desktop.core.learning.deck_words import DeckWord
    from polyglotic_desktop.core.learning.exposures import (
        ExposureChange,
        ExposureCounter,
    )
    from polyglotic_desktop.core.learning.knowing import WordKnowledge
    from polyglotic_desktop.core.learning.levels import KnownLine
    from polyglotic_desktop.core.learning.listening_time import ListeningCounter
    from polyglotic_desktop.core.learning.lookups import LookupCount
    from polyglotic_desktop.core.learning.saved_words import SavedWordMatcher
    from polyglotic_desktop.core.learning.sentences import SentenceSearch
    from polyglotic_desktop.core.learning.status_owner import StatusOwner
    from polyglotic_desktop.core.learning.statuses import StatusSource
    from polyglotic_desktop.core.learning.words_index import WordsIndex
    from polyglotic_desktop.core.shared import WordStatus
    from polyglotic_desktop.ports.clips import SentenceClips
    from polyglotic_desktop.ports.history import SessionMarks
    from polyglotic_desktop.ports.learning import (
        LearningStore,
        StoredCurriculumWord,
        StoredSetWord,
    )

    class _VocabularyState:
        _clock: Callable[[], datetime]
        _day_of: Callable[[datetime], date]
        _store: LearningStore
        _owner: StatusOwner | None
        _facts: FactsLookup
        _default_scheme: str
        _describe: Describe | None
        _line: KnownLine | None
        _statuses: dict[EntryId, StatusRecord]
        _lookups: dict[EntryId, LookupCount]
        _exposures: dict[EntryId, ExposureCount]
        _counter: ExposureCounter
        _covering: CoverageCounter
        _listening_runs: ListeningCounter
        _coverage: dict[date, Coverage]
        _listening: dict[tuple[date, str], float]
        _saved: dict[EntryId, SavedWord]
        _saved_sentences: SentenceSearch | None
        _matcher: SavedWordMatcher
        _deck: dict[EntryId, DeckWord]
        _exported: dict[AnkiFormat, dict[EntryId, datetime]]
        _delivery: object | None
        _looked_up: dict[tuple[EntryId, str], EntryFacts | None]
        _curriculum_words: dict[EntryId, StoredCurriculumWord]
        _quiet_set: dict[EntryId, StoredSetWord]
        sentence_clips: SentenceClips | None
        session_marks: SessionMarks | None
        words_index: WordsIndex
        knowledge: WordKnowledge

        @property
        def line(self) -> KnownLine | None: ...
        @property
        def estimating(self) -> KnownLine: ...
        @property
        def scheme(self) -> str: ...
        def _facts_of(self, entry_id: EntryId) -> EntryFacts | None: ...
        def _publish(self, event: LearningEvent | VocabularyChanged) -> None: ...
        def _status_owner(self) -> StatusOwner: ...
        def _counting(
            self, delivery: object | None
        ) -> AbstractContextManager[None]: ...
        def _sentences(self) -> SentenceSearch: ...
        def sentence(self, sentence_id: SentenceId) -> SavedSentence | None: ...
        def is_exported(self, entry_id: EntryId) -> bool: ...
        def status(self, facts: EntryFacts) -> StatusRecord: ...
        def status_of_entry(self, entry_id: EntryId) -> StatusRecord: ...
        def set_status(
            self, entry_id: EntryId, status: WordStatus, source: StatusSource = ...
        ) -> None: ...
        def _set_statuses(
            self,
            entry_ids: Iterable[EntryId],
            status: WordStatus,
            source: StatusSource,
            at: datetime,
        ) -> None: ...
        def _save_counts(
            self, counts: dict[EntryId, ExposureCount], shared: Sequence[ExposureChange]
        ) -> None: ...
        def lookups(self, entry_id: EntryId) -> LookupCount: ...
        def _keep_lookups(self, entry_id: EntryId, count: LookupCount) -> None: ...
else:
    _VocabularyState = object
