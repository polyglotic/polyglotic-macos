"""The learner's vocabulary: their level, word statuses, saved words and
exposures - Learning's rules in one place, kept through the
`LearningStore` port.

The UI and the connection talk to Learning through `Vocabulary`:
- the lookup popup reports lookups, saves words and sets statuses;
- finished captions are counted as exposures and towards the day's
  coverage and listening time;
- the vocabulary page lists statuses, saved words, "words you keep
  hearing", and exports saved words and deck words for Anki.

Learning doesn't know Lexicon (decision 0002): words arrive as
`WordInLine`s, and the facts about entries it needs to list them - level,
rank, name flag - come through `facts`, a function `main` wires to the
dictionary.

Every change is published to listeners: learning data for the server
(`core.shared`'s `LearningEvent`s - entry IDs and times only) and
`VocabularyChanged` for views to redraw. Our curriculum's active set
(`curriculum`, polyglotic-hq 477) is told of finished captions, statuses
and the line here, and changed through here. The quiet view's chosen
words (`set_chosen`, `chosen`) are kept as the named word set `quiet`,
and every change of a status and of the known line is kept in order
(474's store hooks) - on this PC only. What comes back from the server -
statuses and saved words set on another PC - is applied by
`apply_from_server` without being published again; `delete_learning_data`
empties the learner's data on this PC. Finished days' exposure counts are
handed over once (`take_finished_exposure_days`) for the connection to
share, if the learner opted in, and kept on this PC for
`KEEP_DAILY_WEEKS` (decision 0041). Not thread-safe: use it from one
thread (the UI's).
"""

import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

from polyglotic_desktop.core.learning import exposures as exposure_rules
from polyglotic_desktop.core.learning.anki import (
    AnkiNote,
    anki_csv,
    deck_notes,
    deck_sentences,
    sentence_note,
)
from polyglotic_desktop.core.learning.bands import BandCounts, MetWord
from polyglotic_desktop.core.learning.coverage import (
    RECENT_DAYS,
    Coverage,
    CoverageCounter,
    coverage_of,
)
from polyglotic_desktop.core.learning.curriculum import (
    EDGE_PER_CAPTION,
    ChosenWords,
    Curriculum,
    CurriculumStore,
)
from polyglotic_desktop.core.learning.deck_words import DeckWord
from polyglotic_desktop.core.learning.exposures import (
    ExposureChange,
    ExposureCount,
    ExposureCounter,
)
from polyglotic_desktop.core.learning.knowing import (
    NO_EVIDENCE,
    Evidence,
    Ink,
    WordKnowledge,
)
from polyglotic_desktop.core.learning.levels import (
    KnownLine,
    LearningWindow,
    LevelWords,
    place,
)
from polyglotic_desktop.core.learning.listening_time import ListeningCounter
from polyglotic_desktop.core.learning.lookups import (
    DEEP_WITHIN,
    TURNS_NEW_AFTER,
    LookupContext,
    LookupCount,
)
from polyglotic_desktop.core.learning.saved_words import (
    SavedSpan,
    SavedWord,
    SavedWordMatcher,
)
from polyglotic_desktop.core.learning.sentences import (
    Found,
    SavedSentence,
    SentenceId,
    SentenceLink,
    SentencePart,
    SentenceSearch,
    saved_words_in,
)
from polyglotic_desktop.core.learning.statuses import (
    StatusRecord,
    StatusSource,
)
from polyglotic_desktop.core.learning.theme import everyday, known_by_speech
from polyglotic_desktop.core.learning.words_index import Touched, Watched, WordsIndex
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    LearningEvent,
    Level,
    WordInLine,
    WordLookedUp,
    WordSaved,
    WordStatus,
    WordStatusChanged,
    WordUnsaved,
)
from polyglotic_desktop.ports.anki_deck import DeckNote, DeckSentence
from polyglotic_desktop.ports.clips import CaptionRefs, SentenceClips
from polyglotic_desktop.ports.dictionary import Gender
from polyglotic_desktop.ports.history import SessionMark, SessionMarks
from polyglotic_desktop.ports.learning import (
    LearningStore,
    StoredAnkiExport,
    StoredCoverage,
    StoredExposures,
    StoredLevel,
    StoredLineChange,
    StoredListening,
    StoredLookups,
    StoredSavedWord,
    StoredSentence,
    StoredSentencePart,
    StoredSetWord,
    StoredStatus,
    StoredStatusChange,
)

KEEP_DAILY_WEEKS = 8
"""Daily counts per entry are kept on this PC this long, then deleted
(decision 0041; polyglotic-hq DECISIONS.md #64 may change it)."""

QUIET_SET = "quiet"

FROM_SERVER = "server"
"""A status change's source in the history when it came from the server
(set on another PC, or this one before)."""


class LineSource(StrEnum):
    """How the known line moved, in its history (474)."""

    PICKED = "picked"  # a level picked
    WORDS = "words"  # "I know about N words"
    FIRST_KNOWN = "first_known"  # "Mark the first N words known" (342)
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


PlacedWords = Callable[[int, int, str], Sequence[tuple[int, EntryFacts]]]
"""The dictionary's words placed past a place on the words scale
(`levels.place`), each with its place, earliest first, about so many, with
their facts in a level scheme (place, limit, scheme ID) - what our
curriculum takes in. Empty when there are no more, or for a dictionary
without ranks."""

Describe = Callable[[EntryId], EntryText | None]
"""An entry's text from this PC's dictionary - None if it hasn't got it."""


class Changed(StrEnum):
    LEVEL = "level"
    STATUSES = "statuses"
    SAVED_WORDS = "saved_words"
    EXPOSURES = "exposures"  # exposures, or the days' coverage or listening
    SENTENCES = "sentences"  # saved sentences (459)
    CURRICULUM = "curriculum"  # our curriculum's set, or the chosen words (477)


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
    exports (polyglotic-hq 368): "only words not exported yet" is the words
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


@dataclass(frozen=True)
class AnkiWords:
    """What an Anki export is made from, copied from the vocabulary
    (`Vocabulary.anki_words`): the statuses, the
    saved words, the words in the deck, and those to leave out (exported
    already, if only new ones are wanted). Its own copies: made into the
    file on another thread while the vocabulary changes."""

    statuses: Mapping[EntryId, StatusRecord]
    saved: Mapping[EntryId, SavedWord]
    deck: Mapping[EntryId, DeckWord]
    leave_out: frozenset[EntryId]
    sentences: Sequence[SavedSentence] = ()
    """The saved sentences (polyglotic-hq 459), those exported already left
    out if only new ones are wanted."""

    def export(
        self,
        describe: Describe | None = None,
        pack_language: str | None = None,
        language: str = "",
    ) -> AnkiExport:
        """The saved words and the words in the deck as a CSV file's text
        for Anki (`anki`) and a deck file's notes - a pack language's
        learning data's in that language's note type and sub-deck
        (`pack_language`: its code; None for Chinese's and English's,
        `anki.deck_note`). A word's sentence is the
        line it went into the deck with, else the one it was saved from.
        One put in the deck on another PC has none here, and its text comes
        from `describe` (this PC's dictionary); one `describe` doesn't know
        is left out. A note's `changed` is the latest time of what it's
        made from: the deck word's, the saved word's, or the status's for
        text from `describe`."""
        learning = {
            e for e, s in self.statuses.items() if s.status is WordStatus.LEARNING
        }
        notes = []
        for entry_id in sorted(learning | set(self.saved)):
            if entry_id in self.leave_out:
                continue
            saved = self.saved.get(entry_id)
            deck = self.deck.get(entry_id) if entry_id in learning else None
            status = self.statuses.get(entry_id)
            status_at = (status.at if status else None) or _NEVER
            changes = []
            if deck is not None and deck.sentence:
                sentence, translation = deck.sentence, deck.translation
                changes.append(deck.learned_at)
            elif saved is not None:
                sentence, translation = saved.source_sentence, saved.source_translation
                changes.append(saved.saved_at)
            else:
                sentence = translation = ""
            described = describe(entry_id) if describe else None
            text = (
                (saved if saved is not None and saved.headword else None)
                or (deck if deck is not None and deck.headword else None)
                or described
            )
            if text is None or not text.headword:
                continue
            genders = (
                described.genders
                if described is not None and described.genders
                else text.genders
                if isinstance(text, EntryText)
                else ()
            )
            changes.append(
                saved.saved_at if saved else deck.learned_at if deck else status_at
            )
            added = saved.saved_at if saved else None
            if deck is not None:
                added = min(deck.learned_at, added or deck.learned_at)
            note = saved.note if saved is not None else ""
            if saved is not None and note:
                changes.append(saved.note_edited_at or saved.saved_at)
            notes.append(
                AnkiNote(
                    entry_id,
                    text.headword,
                    text.traditional,
                    text.reading,
                    text.meaning,
                    sentence,
                    translation,
                    added or status_at,
                    max(changes),
                    note,
                    genders=genders,
                )
            )
        saved_words = list(self.saved.values())
        sentences = [
            sentence_note(s, saved_words_in(s, saved_words)) for s in self.sentences
        ]
        export_language = language or pack_language
        return AnkiExport(
            anki_csv(notes, sentences, export_language),
            deck_notes(notes, pack_language, export_language),
            (
                *(EntryId(n.entry_id) for n in notes),
                *(sentence_key(s.sentence_id) for s in sentences),
            ),
            deck_sentences(sentences, language or pack_language or "en"),
        )


class Vocabulary:
    def __init__(
        self,
        store: LearningStore,
        facts: FactsLookup,
        default_scheme: str,
        clock: Callable[[], datetime] = _utc_now,
        placed: PlacedWords | None = None,
        day_of: Callable[[datetime], date] = _local_day,
        level_words: LevelWords | None = None,
        starting: KnownLine | None = None,
        describe: Describe | None = None,
    ) -> None:
        """`default_scheme` is the level scheme for this learner until they
        pick a level (`hsk-2025` for Chinese learners, `en-frequency` for
        English learners). `placed`: the dictionary's words in the order
        of their places, for our curriculum (None: none); `day_of`: the day a
        time falls on for the learner - the PC's own - for meetings
        counted once a day; `level_words`: about how many words a level of
        a scheme stands for, so a line kept as a level places word links
        by how common words are (`needs_no_link`; None: by level alone);
        `starting`: the line words are estimated on until the learner sets
        theirs (None: the scheme's middle level, `KnownLine.starting`) - a
        number of words for a language with no levels (decision 0175)."""
        self.sentence_clips: SentenceClips | None = None
        self.session_marks: SessionMarks | None = None
        self._store = store
        self._day_of = day_of
        self._starting = starting or KnownLine.starting(default_scheme)
        self._facts = facts
        self._default_scheme = default_scheme
        self._clock = clock
        self._listeners: list[Listener] = []
        self._counter = ExposureCounter()
        self._covering = CoverageCounter()
        self._listening_runs = ListeningCounter()
        self._looked_up: dict[tuple[EntryId, str], EntryFacts | None] = {}
        """Facts read from the dictionary (`_facts_of`): the same while the
        app runs, and each a dictionary read - Words asks for every word
        met at each refresh (polyglotic-hq project 163)."""
        data = store.load()
        self._line = (
            KnownLine.stored(data.level.scheme, data.level.midpoint)
            if data.level
            else None
        )
        self._touched = Touched()
        """What changed in the three maps Words reads (`words_index`)."""
        had_learning: dict[EntryId, datetime] = {}
        loaded_statuses: dict[EntryId, StatusRecord] = {}
        for s in data.statuses:
            eid = EntryId(s.entry_id)
            raw = WordStatus(s.status)
            if raw is WordStatus.LEARNING:
                had_learning[eid] = s.at or self._clock()
                raw = WordStatus.NEW
            loaded_statuses[eid] = StatusRecord(raw, StatusSource(s.source), s.at)
        self._statuses = Watched(self._touched, loaded_statuses)
        self._saved = Watched(
            self._touched,
            {
                EntryId(w.entry_id): SavedWord(
                    EntryId(w.entry_id),
                    w.headword,
                    w.traditional,
                    w.reading,
                    w.meaning,
                    w.source_sentence,
                    w.source_translation,
                    w.saved_at,
                    w.note,
                    w.note_edited_at,
                )
                for w in data.saved_words
            },
        )
        self._exposures = Watched(
            self._touched,
            {
                EntryId(e.entry_id): ExposureCount(
                    e.heard,
                    e.heard_by_you,
                    e.heard_in_deck,
                    e.first_heard,
                    e.days_heard,
                    e.last_heard,
                )
                for e in data.exposures
            },
        )
        self._deck = {
            EntryId(w.entry_id): DeckWord(
                EntryId(w.entry_id),
                w.headword,
                w.traditional,
                w.reading,
                w.meaning,
                w.sentence,
                w.translation,
                w.learned_at,
            )
            for w in data.deck_words
        }
        deck_merged = any(w.name == "deck_merged" for w in data.set_words)
        if not deck_merged and (self._deck or had_learning):
            for eid, dw in self._deck.items():
                existing = self._saved.get(eid)
                if existing is None:
                    self._keep_saved_word(
                        SavedWord(
                            eid,
                            dw.headword,
                            dw.traditional,
                            dw.reading,
                            dw.meaning,
                            dw.sentence,
                            dw.translation,
                            dw.learned_at,
                        )
                    )
                elif (not existing.source_sentence and dw.sentence) or (
                    not existing.headword and dw.headword
                ):
                    self._keep_saved_word(
                        SavedWord(
                            eid,
                            existing.headword or dw.headword,
                            existing.traditional or dw.traditional,
                            existing.reading or dw.reading,
                            existing.meaning or dw.meaning,
                            existing.source_sentence or dw.sentence,
                            existing.source_translation or dw.translation,
                            existing.saved_at,
                            existing.note,
                            existing.note_edited_at,
                        )
                    )
            for eid, at in had_learning.items():
                if eid not in self._saved:
                    if describe is not None:
                        text = describe(eid)
                        if text is not None and text.headword:
                            self._keep_saved_word(
                                SavedWord(
                                    eid,
                                    text.headword,
                                    text.traditional,
                                    text.reading,
                                    text.meaning,
                                    "",
                                    "",
                                    at,
                                )
                            )
                    else:
                        self._keep_saved_word(
                            SavedWord(eid, "", "", "", "", "", "", at)
                        )
            self._store.save_set_words(
                [StoredSetWord("deck_merged", "*", (), self._clock())]
            )
        self._exported: dict[AnkiFormat, dict[EntryId, datetime]] = {
            file: {} for file in AnkiFormat
        }
        """When each word was last written to each kind of Anki file (368)."""
        kinds = {file.value: file for file in AnkiFormat}
        for export in data.anki_exports:
            file = kinds.get(export.kind)  # None: a kind this app doesn't make
            if file is not None:
                self._exported[file][EntryId(export.entry_id)] = export.exported_at
        self._coverage = {
            c.day: Coverage(c.known, c.deck, c.new) for c in data.coverage
        }
        self._listening: dict[tuple[date, str], float] = {}
        for e in data.listening:
            key = (e.day, e.category)
            self._listening[key] = self._listening.get(key, 0.0) + e.seconds
        self._matcher = SavedWordMatcher(self._saved.values())
        self._saved_sentences: SentenceSearch | None = None
        """The saved sentences, read when first wanted (`_sentences`)."""
        self.knowledge = WordKnowledge(
            self._statuses.get,
            lambda: self._line,
            self._starting,
            level_words,
            self._evidence,
            clock,
            day_of,
        )
        """What the learner knows of each word in this language: the one
        model every surface reads (polyglotic-hq 1721 §2.6) - statuses,
        word links, the chance and its colour. This class is its write
        side."""
        self._lookups = {
            EntryId(k.entry_id): LookupCount(
                k.pinned, k.hovered, k.last_at, k.pinned_since_known
            )
            for k in data.lookups
        }
        for entry_id in [
            e for e, own in self._statuses.items() if self._one_click(e, own)
        ]:
            del self._statuses[entry_id]  # kept in the file; not evidence (397)
        self.curriculum = Curriculum(
            data.curriculum_words,
            CurriculumStore(store.save_curriculum_words, store.delete_curriculum_words),
            self._facts_of,
            self.could_learn,
            lambda: ((e, c.heard) for e, c in self._exposures.items()),
            lambda after, limit: placed(after, limit, self.scheme) if placed else (),
            lambda: 0 if self.estimating.by_level else self.estimating.known,
            day_of,
            reaches=lambda facts: self.learning_window.reaches(facts),
            known_words=self._known_words,
            known=self._knows,
        )
        """Our curriculum's active set (polyglotic-hq 477): on while the
        quiet view's chosen words include it (`set_chosen`); the
        conversation's words light in it (491), and retire once known
        (496)."""
        self._chosen: frozenset[ChosenWords] | None = None
        """The quiet view's explicit replay choice. None keeps old rows passive."""
        self._quiet_set: dict[EntryId, StoredSetWord] = {
            EntryId(w.entry_id): w for w in data.set_words if w.name == QUIET_SET
        }
        """The quiet view's chosen words as kept (`QUIET_SET`)."""
        self.words_index = WordsIndex(
            self._statuses,
            self._saved,
            self._exposures,
            self._touched,
            self._facts_of,
            self.knowledge.status,
            KEEP_HEARING_MIN,
        )
        """Words' read model (polyglotic-hq 1044): its lists, kept up to
        date by each change to the maps above and the level line."""

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        """Stop a view that has closed from receiving vocabulary changes."""
        if listener in self._listeners:
            self._listeners.remove(listener)

    def saved_sentence_lines(self, session_id: str) -> Sequence[int]:
        """Archived line numbers saved from one kept session."""
        return self._store.saved_sentence_lines(session_id)

    def sentences_saved_in(self, session_id: str) -> list[SavedSentence]:
        """Saved sentences whose durable line belongs to one session."""
        return [s for s in self.sentences if s.session_id == session_id]

    def sentence_saved_at(
        self, session_id: str, line_number: int
    ) -> SavedSentence | None:
        """A saved History occurrence, without loading every saved sentence."""
        stored = self._store.saved_sentence_at(session_id, line_number)
        return _sentence(stored) if stored is not None else None

    def words_first_saved_between(
        self, started_at: datetime, ended_at: datetime
    ) -> list[SavedWord]:
        """Words first saved in this time range, newest first."""
        return sorted(
            (w for w in self._saved.values() if started_at <= w.saved_at <= ended_at),
            key=lambda w: w.saved_at,
            reverse=True,
        )

    def _publish(self, event: LearningEvent | VocabularyChanged) -> None:
        for listener in self._listeners:
            listener(event)

    # -- the level ---------------------------------------------------------------

    @property
    def line(self) -> KnownLine | None:
        """The learner's known line, or None until they set one (Learning's
        or Words' Change your level; the first run doesn't ask - 293):
        words are estimated at a middle level meanwhile."""
        return self._line

    @property
    def estimating(self) -> KnownLine:
        """The line words' statuses are estimated on now: the learner's,
        or until they set one a middle level (`KnownLine.starting`) - the
        first run doesn't ask (polyglotic-hq 293)."""
        return self.knowledge.estimating

    @property
    def scheme(self) -> str:
        """The level scheme words' levels are read in for this learner:
        the one their line is kept in, or - for a line said in words, or
        none yet - the language's own."""
        if self._line is not None and self._line.by_level:
            return self._line.scale
        return self._default_scheme

    @property
    def learning_window(self) -> LearningWindow:
        """The learning window past the learner's line: the words captions
        point out, and our curriculum's (polyglotic-hq 496)."""
        return self.estimating.window()

    def _known_words(self) -> int:
        """About how many words the learner knows (0 if their line says
        no number)."""
        return self.knowledge.known_words or 0

    def set_level(self, level: Level) -> None:
        """The level picker's choice: words at or below `level` count as
        known from now on, unless the learner set them otherwise."""
        self._set_line(KnownLine.picked(level), LineSource.PICKED)

    def set_known_words(
        self, known: int, source: LineSource = LineSource.WORDS
    ) -> None:
        """ "I know about the `known` most common words": they count as
        known from now on, unless the learner set them otherwise.
        `source`: how, for the line's history."""
        self._set_line(KnownLine.words(known), source)

    def restore_line(self, line: KnownLine | None) -> None:
        """The line as it was before a quick mark (`first_known`: Undo or
        Reset): `line`, or None - none set, words estimated at the
        starting level again. Statuses set by hand are kept, as always."""
        self._set_line(line, LineSource.RESTORED)

    def _set_line(self, line: KnownLine | None, source: LineSource) -> None:
        scheme = self.scheme
        self._line = line
        self.words_index.line_moved(facts_changed=self.scheme != scheme)
        now = self._clock()
        if line is None:
            self._store.clear_level()
        else:
            self._store.save_level(StoredLevel(line.scale, line.midpoint))
        self._store.add_line_change(
            StoredLineChange(
                line.scale if line else None,
                line.midpoint if line else None,
                source.value,
                now,
            )
        )
        if self._chosen is not None and self.curriculum.line_moved(now):
            self._curriculum_changed()
        self._publish(VocabularyChanged(Changed.LEVEL))

    # -- statuses -------------------------------------------------------------------

    def status(self, facts: EntryFacts) -> StatusRecord:
        """A word's status as a record: the one kept, or what `knowledge`
        estimates now."""
        own = self._statuses.get(facts.entry_id)
        if own is not None:
            return own
        return StatusRecord(self.knowledge.status(facts), StatusSource.ESTIMATED)

    def needs_no_link(self, facts: EntryFacts, links_from: int | None = None) -> bool:
        """`knowledge.needs_no_link`: word links "past what I know" (323)."""
        return self.knowledge.needs_no_link(facts, links_from)

    def status_of_entry(self, entry_id: EntryId) -> StatusRecord:
        """A word's status by its entry ID alone; an entry the dictionary no
        longer has keeps its explicit status, or counts as new."""
        facts = self._facts_of(entry_id)
        if facts is None:
            return self._statuses.get(
                entry_id, StatusRecord(WordStatus.NEW, StatusSource.ESTIMATED)
            )
        return self.status(facts)

    def set_status(
        self,
        entry_id: EntryId,
        status: WordStatus,
        source: StatusSource = StatusSource.LEARNER,
    ) -> None:
        """Sets a word's status explicitly - one click in a caption or the
        lookup, or a correction in the vocabulary list. A word going into
        the deck starts counting its exposures in the deck from zero."""
        self.set_statuses((entry_id,), status, source)

    def set_statuses(
        self,
        entry_ids: Iterable[EntryId],
        status: WordStatus,
        source: StatusSource = StatusSource.LEARNER,
    ) -> None:
        """Sets several words' status at once - words picked together in a
        list (polyglotic-hq 342): each as `set_status` would, each sent to
        the server as its own, but views hear of it once."""
        at = self._clock()
        gone = False
        history: list[StoredStatusChange] = []
        for entry_id in dict.fromkeys(entry_ids):
            history.append(self._set_one(entry_id, status, source, at))
            if self._chosen is not None:
                gone = self.curriculum.status_set(entry_id, _leaves(status)) or gone
        self._store.add_status_changes(history)
        self._publish(VocabularyChanged(Changed.STATUSES))
        if gone:
            self._curriculum_changed()

    def _set_one(
        self, entry_id: EntryId, status: WordStatus, source: StatusSource, at: datetime
    ) -> StoredStatusChange:
        if status is WordStatus.LEARNING:
            status = WordStatus.NEW
        before = self.status_of_entry(entry_id).status
        self._statuses[entry_id] = StatusRecord(status, source, at)
        self._store.save_status(StoredStatus(entry_id, status.value, source.value, at))
        looked = self._lookups.get(entry_id)
        if source is StatusSource.LEARNER and looked and looked.pinned_since_known:
            self._keep_lookups(entry_id, looked.said())  # the check starts again
        if source is not StatusSource.ESTIMATED:
            self._publish(WordStatusChanged(entry_id, status, at))
        return StoredStatusChange(
            entry_id, before.value, status.value, source.value, at
        )

    # -- the quiet view's chosen words, our curriculum (polyglotic-hq 477) -----------

    def set_chosen(
        self, chosen: frozenset[ChosenWords], curriculum_size: int, fill: bool = True
    ) -> None:
        """Which words the quiet view shows in blue - our curriculum's set,
        saved words - and the set's size. Our curriculum is kept up only
        while it is chosen. `fill` False: a set turned on
        here fills at `fill_curriculum`. The 0.1.x app waited until its
        window was up (polyglotic-hq 509)."""
        size = curriculum_size if ChosenWords.CURRICULUM in chosen else None
        moved = self.curriculum.set_size(size, self._clock(), fill)
        if chosen == self._chosen and not moved:
            return
        self._chosen = chosen
        self._curriculum_changed()

    def fill_curriculum(self) -> None:
        """Our curriculum's set brought up to its size now, if it's on: the
        words heard most first, then by their places (`Curriculum.fill`).
        It looks through every word heard - 30,000 met took 31 ms on the
        main PC at the start (polyglotic-hq 509). The 0.1.x app waited
        until its window was up."""
        if self.curriculum.fill(self._clock()):
            self._curriculum_changed()

    def chosen(self, word: EntryFacts) -> bool:
        """Whether the word is among the quiet view's chosen words: in what's
        chosen of our curriculum's set, saved words and words at
        your edge (saved words are found in a line by `saved_spans`, by
        their forms too). A caption shows them as `lit` says."""
        if not self._chosen:
            return False
        return self._chosen_set(word) or (
            ChosenWords.EDGE in self._chosen and self.at_edge(word)
        )

    def lit(
        self, words: Sequence[EntryFacts], capitalised: Collection[int] = ()
    ) -> set[int]:
        """Which of a caption's words (in order) the quiet view shows in
        blue, by their places in `words`: every word of our curriculum's
        set and saved words that's chosen; and words at your edge
        while the caption has fewer than `EDGE_PER_CAPTION` blue words, the
        commonest first (polyglotic-hq 496). `capitalised`: the places of
        words written with a capital inside their sentence - in a language
        whose capitals there mark only names (`names_capitalised`: "Agency"
        of the Central Intelligence Agency) such a word is part of a name,
        never lit as at your edge. A word said as a name here (`is_name`:
        万里 of 黄万里) is never blue, whatever set holds the word."""
        if not self._chosen:
            return set()
        blue = {
            n
            for n, word in enumerate(words)
            if not word.is_name and self._chosen_set(word)
        }
        if ChosenWords.EDGE not in self._chosen:
            return blue
        edge = sorted(
            (
                n
                for n, word in enumerate(words)
                if n not in blue
                and not (n in capitalised and word.names_capitalised)
                and self.at_edge(word)
            ),
            key=lambda n: (place(words[n]) is None, place(words[n]) or 0, n),
        )
        for n in edge:
            if len(blue) >= EDGE_PER_CAPTION:
                break
            blue.add(n)
        return blue

    def _chosen_set(self, word: EntryFacts) -> bool:
        """In what's chosen of the two sets: our curriculum's and saved
        words."""
        chosen = self._chosen
        assert chosen is not None
        entry_id = word.entry_id
        return (
            ChosenWords.CURRICULUM in chosen and self.curriculum.active(entry_id)
        ) or (ChosenWords.SAVED in chosen and entry_id in self._saved)

    def at_edge(self, word: EntryFacts) -> bool:
        """Whether the word is at the learner's edge (polyglotic-hq 496):
        in their learning window (`learning_window` reaches it) and new or
        in the deck - never a name, a number (in numerals or spelled out),
        everyday talk or a filler (`theme.everyday`), or a word heard so
        often they know it (`theme.known_by_speech`): 491's filters."""
        if word.is_name or word.is_number or word.spells_a_number:
            return False
        if everyday(word) or known_by_speech(word, self._known_words()):
            return False
        return self.learning_window.reaches(word) and self.could_learn(word)

    def _knows(self, word: EntryFacts) -> bool:
        """Whether the learner knows the word now: its chance is green
        (polyglotic-hq 489, 0.85 or more)."""
        return self.knowledge.known(word).ink is Ink.MASTERED

    def _curriculum_changed(self) -> None:
        if self._chosen is not None:
            self._publish(VocabularyChanged(Changed.CURRICULUM))
            self._keep_chosen()

    def _chosen_now(
        self, chosen: frozenset[ChosenWords]
    ) -> dict[EntryId, tuple[str, ...]]:
        """The chosen words now, each with where it came from."""
        found: dict[EntryId, list[str]] = {}
        if ChosenWords.CURRICULUM in chosen and self.curriculum.on:
            for word in self.curriculum.members():
                found.setdefault(word.entry_id, []).append(ChosenWords.CURRICULUM)
        if ChosenWords.SAVED in chosen:
            for entry_id in self._saved:
                found.setdefault(entry_id, []).append(ChosenWords.SAVED)
        return {e: tuple(sources) for e, sources in found.items()}

    def _keep_chosen(self) -> None:
        """The named word set `QUIET_SET` brought into step with the chosen
        words: only what changed is written."""
        if self._chosen is None:
            return
        now_ = self._chosen_now(self._chosen)
        kept = self._quiet_set
        gone = [e for e in kept if e not in now_]
        at = self._clock()
        changed = [
            StoredSetWord(QUIET_SET, e, sources, kept[e].added_at if e in kept else at)
            for e, sources in now_.items()
            if e not in kept or kept[e].sources != sources
        ]
        for entry_id in gone:
            del kept[entry_id]
        for word in changed:
            kept[EntryId(word.entry_id)] = word
        if gone:
            self._store.delete_set_words(QUIET_SET, gone)
        if changed:
            self._store.save_set_words(changed)

    def could_learn(self, facts: EntryFacts) -> bool:
        """Whether a word may be one being learned: not a name, and new or
        in the deck - not known (by the line or by hand), not ignored."""
        if facts.is_name:
            return False
        return self.status(facts).status in (WordStatus.NEW, WordStatus.LEARNING)

    def learn(self, entry_id: EntryId, text: EntryText, context: LookupContext) -> None:
        """Merged into Save (2909): saves the word, writes nothing to deck_words."""
        alone = context.sentence.strip() in {text.headword, text.traditional}
        ctx = LookupContext(
            "" if alone else context.sentence, "" if alone else context.translation
        )
        self.save(
            entry_id, text.headword, text.traditional, text.reading, text.meaning, ctx
        )

    def deck_word(self, entry_id: EntryId) -> DeckWord | None:
        return self._deck.get(entry_id)

    # -- lookups ----------------------------------------------------------------------

    def looked_up(self, facts: EntryFacts, pinned: bool) -> None:
        """A lookup was shown: counted, with its time, on this PC
        (`lookups`; polyglotic-hq 373). Pinned lookups (clicks) are
        evidence the learner doesn't know the word, from the
        `TURNS_NEW_AFTER`th: one only estimated known turns back to new
        then. One click alone isn't - it selects a word, opens its card to
        hear it, or misses (polyglotic-hq 397: "the", "that" and "you",
        clicked once each, were dotted as new) - and no number of clicks
        is, for a word deep within the line (`_deep_within`): "the" for
        someone who knows 2,000 words. The learner's own choices are never
        changed: a word they said they know, looked up pinned again, is
        offered in a check instead (`to_check`)."""
        at = self._clock()
        self._publish(WordLookedUp(facts.entry_id, at))
        current = self.status(facts)
        said_known = current.source is StatusSource.LEARNER and (
            current.status is WordStatus.KNOWN
        )
        before = self._lookups.get(facts.entry_id, LookupCount())
        after = before.looked_up(pinned, at, said_known)
        self._keep_lookups(facts.entry_id, after)
        if not pinned or after.pinned < TURNS_NEW_AFTER or self._deep_within(facts):
            return
        if not current.is_learners_own and current.status is WordStatus.KNOWN:
            self.set_status(facts.entry_id, WordStatus.NEW, StatusSource.ESTIMATED)

    def _deep_within(self, facts: EntryFacts) -> bool:
        """Whether the word is placed in the first `DEEP_WITHIN` of the
        learner's line (the starting line's until they set one): clicks
        don't make it new (397). A line that says no number of words
        (HSK 3.0's 2021 standard) has no such part."""
        known, at = self.knowledge.known_words, place(facts)
        return known is not None and at is not None and at <= known * DEEP_WITHIN

    def _one_click(self, entry_id: EntryId, own: StatusRecord) -> bool:
        """A status "new" kept from fewer pinned lookups than
        `TURNS_NEW_AFTER`: what one click did before 397 (and every such
        status from before lookups were counted, which the learning file's
        version 8 counted as one each). Not read as evidence - the word is
        as the line says - and left in the file as it is."""
        return (
            own.source is StatusSource.ESTIMATED
            and own.status is WordStatus.NEW
            and self._lookups.get(entry_id, LookupCount()).pinned < TURNS_NEW_AFTER
        )

    def lookups(self, entry_id: EntryId) -> LookupCount:
        """How often the word was looked up on this PC, and when last."""
        return self._lookups.get(entry_id, LookupCount())

    def to_check(self) -> list[EntryId]:
        """Words the learner said they know and has since looked up, pinned,
        `lookups.CHECK_AFTER` times: offered in a check ("Still know
        it?"), most recently looked up first. Their status stays known
        until the learner says otherwise (DECISIONS #176 (d))."""
        found = [
            (count.last, entry_id)
            for entry_id, count in self._lookups.items()
            if count.to_check
            and (own := self._statuses.get(entry_id)) is not None
            and own.source is StatusSource.LEARNER
            and own.status is WordStatus.KNOWN
        ]
        return [entry_id for _, entry_id in sorted(found, key=_latest_first)]

    def _keep_lookups(self, entry_id: EntryId, count: LookupCount) -> None:
        self._lookups[entry_id] = count
        if count.last is not None:
            self._store.save_lookups(
                StoredLookups(
                    entry_id,
                    count.pinned,
                    count.hovered,
                    count.last,
                    count.pinned_since_known,
                )
            )

    # -- saved words -------------------------------------------------------------------

    @property
    def has_saved_words(self) -> bool:
        return bool(self._saved)

    @property
    def saved_word_count(self) -> int:
        return len(self._saved)

    @property
    def saved_words(self) -> list[SavedWord]:
        """Newest first."""
        return sorted(self._saved.values(), key=lambda w: w.saved_at, reverse=True)

    def saved_word(self, entry_id: EntryId) -> SavedWord | None:
        return self._saved.get(entry_id)

    def save(
        self,
        entry_id: EntryId,
        headword: str,
        traditional: str,
        reading: str,
        meaning: str,
        context: LookupContext,
    ) -> None:
        """Save a word once, keeping its first source and date."""
        if entry_id in self._saved:
            return
        word = SavedWord(
            entry_id,
            headword,
            traditional,
            reading,
            meaning,
            context.sentence,
            context.translation,
            self._clock(),
        )
        self._keep_saved_word(word)
        if self.session_marks is not None:
            self.session_marks.word_saved(
                str(entry_id),
                headword,
                context.sentence,
                session_id=context.session_id,
                line_number=context.line_number,
            )
        self._matcher = SavedWordMatcher(self._saved.values())
        self._publish(WordSaved(entry_id, word.saved_at))
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))

    def _keep_saved_word(self, word: SavedWord) -> None:
        self._store.save_word(_stored_word(word))
        self._saved[word.entry_id] = word

    def edit_saved_word_note(self, entry_id: EntryId, note: str) -> SavedWord | None:
        """Keep the learner's note apart from the dictionary meaning."""
        old = self._saved.get(entry_id)
        if old is None:
            return None
        note = note.strip()
        if note == old.note:
            return old
        word = replace(old, note=note, note_edited_at=self._clock())
        self._keep_saved_word(word)
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))
        return word

    def unsave(self, entry_id: EntryId) -> None:
        if self._saved.pop(entry_id, None) is None:
            return
        self._store.delete_word(entry_id)
        if self.session_marks is not None:
            self.session_marks.remove_mark("word", str(entry_id))
        self._matcher = SavedWordMatcher(self._saved.values())
        self._publish(WordUnsaved(entry_id, self._clock()))
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))

    def restore_word(self, word: SavedWord) -> None:
        """Restore an unsaved word unchanged (same id, time and note) for Undo."""
        self._keep_saved_word(word)
        if self.session_marks is not None:
            self.session_marks.word_saved(
                str(word.entry_id), word.headword, word.source_sentence
            )
        self._matcher = SavedWordMatcher(self._saved.values())
        self._publish(WordSaved(word.entry_id, self._clock()))
        self._publish(VocabularyChanged(Changed.SAVED_WORDS))

    # -- saved sentences (polyglotic-hq 459) -------------------------------------------

    def _sentences(self) -> SentenceSearch:
        """The saved sentences, read from the store the first time they're
        wanted - never at the start (`LearningStore.saved_sentences`)."""
        if self._saved_sentences is None:
            self._saved_sentences = SentenceSearch(
                _sentence(s) for s in self._store.saved_sentences()
            )
        return self._saved_sentences

    @property
    def sentences(self) -> list[SavedSentence]:
        """Newest first."""
        return self._sentences().sentences()

    @property
    def saved_sentence_count(self) -> int:
        return len(self._sentences())

    def has_saved_sentence_links(self) -> bool:
        return self._sentences().has_line_refs()

    def has_spoken_languages(self) -> bool:
        return self._sentences().has_spoken_languages()

    def sentence(self, sentence_id: SentenceId) -> SavedSentence | None:
        return self._sentences().get(sentence_id)

    def save_sentence(
        self,
        parts: Sequence[SentencePart],
        original: str,
        translation: str,
        translation_language: str = "",
        session_id: str | None = None,
        line_number: int | None = None,
        spoken_language: str = "",
        *,
        start_line_id: str | None = None,
        start_word_index: int | None = None,
        end_line_id: str | None = None,
        end_word_index: int | None = None,
        clip_start_ms: int | None = None,
        clip_end_ms: int | None = None,
        edited_text: str | None = None,
        captions: CaptionRefs = (),
    ) -> SavedSentence:
        """Saves what the learner selected - `parts`, each a clause, and the
        text of each side joined. Kept on this PC only:
        nothing is published to the server."""
        if not original.strip() and not translation.strip():
            raise ValueError("an empty sentence")
        saved_at = self._clock()
        newest = self._sentences().newest_saved_at()
        if newest is not None and saved_at <= newest:
            saved_at = newest + timedelta(microseconds=1)
        sentence = SavedSentence(
            uuid.uuid4().hex,
            original,
            translation,
            tuple(parts),
            saved_at,
            translation_language,
            session_id,
            line_number,
            spoken_language=spoken_language.strip(),
            start_line_id=start_line_id,
            start_word_index=start_word_index,
            end_line_id=end_line_id,
            end_word_index=end_word_index,
            clip_start_ms=clip_start_ms,
            clip_end_ms=clip_end_ms,
            edited_text=edited_text,
        )
        self._keep_sentence(sentence)
        self._mark_sentence(sentence)
        if self.sentence_clips is not None and (
            captions or (session_id is not None and line_number is not None)
        ):
            self.sentence_clips.save_sentence(sentence.id, captions)
        return sentence

    def adjust_sentence(
        self,
        sentence_id: SentenceId,
        parts: Sequence[SentencePart],
        original: str,
        translation: str,
        *,
        translation_language: str | None = None,
        session_id: str | None = None,
        line_number: int | None = None,
        spoken_language: str | None = None,
        start_line_id: str | None = None,
        start_word_index: int | None = None,
        end_line_id: str | None = None,
        end_word_index: int | None = None,
        clip_start_ms: int | None = None,
        clip_end_ms: int | None = None,
        edited_text: str | None = None,
        captions: CaptionRefs = (),
    ) -> SavedSentence:
        """Update an existing saved sentence in place from the Save Strip (3055)."""
        old = self._sentences().get(sentence_id)
        if old is None:
            raise ValueError(f"no sentence {sentence_id!r}")
        if not original.strip() and not translation.strip():
            raise ValueError("an empty sentence")
        updated = replace(
            old,
            original=original,
            translation=translation,
            parts=tuple(parts),
            translation_language=(
                old.translation_language
                if translation_language is None
                else translation_language
            ),
            session_id=old.session_id if session_id is None else session_id,
            line_number=old.line_number if line_number is None else line_number,
            spoken_language=(
                old.spoken_language
                if spoken_language is None
                else spoken_language.strip()
            ),
            start_line_id=start_line_id,
            start_word_index=start_word_index,
            end_line_id=end_line_id,
            end_word_index=end_word_index,
            clip_start_ms=(
                old.clip_start_ms
                if clip_start_ms is None and clip_end_ms is None
                else clip_start_ms
            ),
            clip_end_ms=(
                old.clip_end_ms
                if clip_start_ms is None and clip_end_ms is None
                else clip_end_ms
            ),
            edited_text=edited_text,
        )
        kept = self._keep_sentence(updated)
        if self.session_marks is not None:
            self.session_marks.remove_mark("sentence", sentence_id)
            self._mark_sentence(kept)
        clip_changed = (
            kept.clip_start_ms != old.clip_start_ms
            or kept.clip_end_ms != old.clip_end_ms
            or kept.line_number != old.line_number
            or bool(captions)
        )
        if (
            self.sentence_clips is not None
            and clip_changed
            and (
                captions
                or (kept.session_id is not None and kept.line_number is not None)
            )
        ):
            replace_clip = getattr(
                self.sentence_clips,
                "replace_sentence",
                self.sentence_clips.save_sentence,
            )
            replace_clip(kept.id, captions)
        return kept

    def set_sentence_spoken_languages(self, languages: Mapping[SentenceId, str]) -> int:
        """One-time backfill of `spoken_language` on older sentences (DECISIONS #348).

        Never overwrites an existing code and never bumps Anki revision state."""
        sentences = self._sentences()
        updated = 0
        for sentence_id, raw in languages.items():
            code = raw.strip()
            if not code:
                continue
            old = sentences.get(sentence_id)
            if old is None or old.spoken_language:
                continue
            filled = replace(old, spoken_language=code)
            self._store.save_sentence(_stored_sentence(filled))
            sentences.add(filled)
            updated += 1
        return updated

    def edit_sentence(
        self, sentence_id: SentenceId, original: str, translation: str
    ) -> SavedSentence:
        """Correct both displayed sides without changing the line as heard."""
        old = self._sentences().get(sentence_id)
        if old is None:
            raise ValueError(f"no sentence {sentence_id!r}")
        original, translation = original.strip(), translation.strip()
        if not original and not translation:
            raise ValueError("an empty sentence")
        if (original, translation) == (old.original, old.translation):
            return old
        edited_text = original if original != old.heard_original else None
        return self._keep_sentence(
            replace(
                old,
                original=original,
                translation=translation,
                edited_text=edited_text,
            )
        )

    def restore_sentence(self, sentence: SavedSentence) -> None:
        """Restore an unsaved sentence unchanged for Undo."""
        if self.sentence_clips is not None:
            self.sentence_clips.restore_sentence_clip(sentence.id)
        self._keep_sentence(sentence)
        self._mark_sentence(sentence)

    def _mark_sentence(self, sentence: SavedSentence) -> None:
        if (
            self.session_marks is not None
            and sentence.session_id is not None
            and sentence.line_number is not None
        ):
            self.session_marks.add_mark(
                SessionMark(
                    sentence.session_id,
                    sentence.line_number,
                    "sentence",
                    sentence.id,
                    0,
                    len(sentence.original),
                )
            )

    def restore_as_heard(self, sentence_id: SentenceId) -> SavedSentence:
        """Restore the displayed text from its immutable saved parts.

        Not `restore_sentence`, which is actions-1's one-step Undo of an
        unsave: the two once shared a name, and the later definition
        silently replaced the Undo."""
        old = self._sentences().get(sentence_id)
        if old is None:
            raise ValueError(f"no sentence {sentence_id!r}")
        restored = replace(
            old,
            original=old.heard_original,
            translation=old.heard_translation,
            edited_text=None,
        )
        return self._keep_sentence(restored)

    def _keep_sentence(self, sentence: SavedSentence) -> SavedSentence:
        sentences = self._sentences()
        old = sentences.get(sentence.id)
        clear_export = None
        if old is not None and (old.original, old.translation) != (
            sentence.original,
            sentence.translation,
        ):
            previous = (old.export_revised_at or old.saved_at).astimezone(UTC)
            # Anki compares whole seconds, even with rapid edits or an adjusted clock.
            next_second = previous.replace(microsecond=0) + timedelta(seconds=1)
            sentence = replace(
                sentence,
                export_revised_at=max(self._clock().astimezone(UTC), next_second),
            )
            key = sentence_key(sentence.id)
            if self.is_exported(key):
                clear_export = key
        self._store.save_sentence(_stored_sentence(sentence), clear_export)
        sentences.add(sentence)
        if clear_export is not None:
            for exports in self._exported.values():
                exports.pop(clear_export, None)
        self._publish(VocabularyChanged(Changed.SENTENCES))
        return sentence

    def unsave_sentence(
        self, sentence_id: SentenceId, *, keep_clip: bool = False
    ) -> None:
        sentences = self._sentences()
        if sentences.get(sentence_id) is None:
            return
        sentences.remove(sentence_id)
        self._store.delete_sentence(sentence_id)
        if self.session_marks is not None:
            self.session_marks.remove_mark("sentence", sentence_id)
        if self.sentence_clips is not None:
            if keep_clip:
                self.sentence_clips.mark_sentence_removed(sentence_id)
            else:
                self.sentence_clips.delete_sentence(sentence_id)
        self._publish(VocabularyChanged(Changed.SENTENCES))

    def delete_sentence_clip(self, sentence_id: SentenceId) -> None:
        """Delete a removed sentence's recording once Undo can no longer reach it."""
        if self._sentences().get(sentence_id) is not None:
            return
        if self.sentence_clips is not None:
            self.sentence_clips.delete_sentence(sentence_id)

    def find_sentences(
        self,
        query: str = "",
        word: EntryId | None = None,
    ) -> list[Found]:
        """The saved sentences `query` finds, best first - with at least half
        of its words (each Chinese character a word) in what was said or
        its translation (`SentenceSearch.search`); optionally only those with the saved `word` in them, if given."""
        saved = self._saved.get(word) if word is not None else None
        if word is not None and saved is None:
            return []
        return self._sentences().search(query, saved)

    # -- dictionary updates -------------------------------------------------------

    def follow_merged_entries(self, merged_ids: Iterable[EntryId]) -> int:
        """Moves what the learner has under an entry ID that a dictionary
        update merged into another entry (decision 0007) to that entry:
        its status and saved word - unless the entry has its own, then the
        later one wins - and its exposure and lookup counts, added together. The
        learner's own statuses and saves are published again under the
        new ID, with their old times, so the server's latest-wins rule
        keeps the right state. Returns how many entries moved. Call it
        once at start, after the listeners subscribe, with the IDs the
        dictionary merged (`merged_ids`): only the learner's among them
        are looked up - every word met's took 0.35 s before the window at
        30,000 words met on CC-CEDICT (polyglotic-hq 220)."""
        met = set(self._statuses) | set(self._saved) | set(self._exposures)
        met |= set(self._lookups)
        moved = 0
        for old_id in sorted(met.intersection(merged_ids)):
            facts = self._facts(old_id, self.scheme)
            if facts is None or facts.entry_id == old_id:
                continue
            self._move(old_id, facts.entry_id)
            moved += 1
        if moved:
            self._matcher = SavedWordMatcher(self._saved.values())
            for what in (Changed.STATUSES, Changed.SAVED_WORDS, Changed.EXPOSURES):
                self._publish(VocabularyChanged(what))
            self._curriculum_changed()
        return moved

    def _move(self, old_id: EntryId, new_id: EntryId) -> None:
        status = self._statuses.pop(old_id, None)
        if status is not None:
            current = self._statuses.get(new_id)
            if current is None or (current.at or _NEVER) < (status.at or _NEVER):
                self._statuses[new_id] = status
                at = status.at or self._clock()
                self._store.save_status(
                    StoredStatus(new_id, status.status.value, status.source.value, at)
                )
                if status.is_learners_own:
                    self._publish(WordStatusChanged(new_id, status.status, at))
        deck = self._deck.pop(old_id, None)
        if deck is not None:
            current_deck = self._deck.get(new_id)
            if current_deck is None or current_deck.learned_at < deck.learned_at:
                self._deck[new_id] = replace(deck, entry_id=new_id)
        for file, exports in self._exported.items():
            exported = exports.pop(old_id, None)
            if exported is not None:
                kept = max(exported, exports.get(new_id, exported))
                exports[new_id] = kept
                self._store.save_anki_exports(
                    [StoredAnkiExport(new_id, kept, file.value)]
                )
        word = self._saved.pop(old_id, None)
        if word is not None:
            current_word = self._saved.get(new_id)
            if current_word is None or current_word.saved_at < word.saved_at:
                moved = replace(word, entry_id=new_id)
                self._saved[new_id] = moved
                self._store.save_word(_stored_word(moved))
                if current_word is None:
                    self._publish(WordSaved(new_id, word.saved_at))
        count = self._exposures.pop(old_id, None)
        if count is not None:
            into = self._exposures.get(new_id, ExposureCount())
            self._save_counts(
                {
                    new_id: ExposureCount(
                        into.heard + count.heard,
                        into.heard_by_you + count.heard_by_you,
                        into.heard_in_deck + count.heard_in_deck,
                        min(
                            (d for d in (into.first_heard, count.first_heard) if d),
                            default=None,
                        ),
                        # the days of each may be the same: the more of the two
                        max(into.days_heard, count.days_heard),
                        max(
                            (d for d in (into.last_heard, count.last_heard) if d),
                            default=None,
                        ),
                    )
                },
                [],
            )
        looked = self._lookups.pop(old_id, None)
        if looked is not None:
            self._keep_lookups(new_id, looked.joined(self.lookups(new_id)))
        self.curriculum.moved(old_id, new_id)
        quiet_word = self._quiet_set.pop(old_id, None)
        if (
            self._chosen is None
            and quiet_word is not None
            and new_id not in self._quiet_set
        ):
            moved_quiet = replace(quiet_word, entry_id=new_id)
            self._quiet_set[new_id] = moved_quiet
            self._store.save_set_words([moved_quiet])
        self._store.forget_entry(old_id)

    # -- learning data from the server, and deleting it --------------------------------

    def apply_from_server(
        self, events: Sequence[LearningEvent], describe: Describe
    ) -> int:
        """Statuses and saved words as the server has them - set on another
        PC, or this one - applied by protocol.md's rule (the latest `at`
        wins) and **not published again**. A status from the server is the
        learner's own, so it also wins over one Learning only estimated. A
        word saved elsewhere is saved here, with
        its text from this PC's dictionary (`describe`) and no source
        sentence (that stays on the PC it was saved on); one this
        dictionary hasn't got is left out. Returns how many entries
        changed."""
        changed: set[Changed] = set()
        unsaved: list[EntryId] = []
        count = 0
        for event in events:
            if isinstance(event, WordStatusChanged):
                applied = self._status_from_server(event)
                what = Changed.STATUSES
                if (
                    applied
                    and event.status is WordStatus.LEARNING
                    and self._saved_from_server(
                        WordSaved(event.entry_id, event.at), describe
                    )
                ):
                    changed.add(Changed.SAVED_WORDS)
            elif isinstance(event, WordSaved):
                applied = self._saved_from_server(event, describe)
                what = Changed.SAVED_WORDS
            elif isinstance(event, WordUnsaved):
                applied = self._unsaved_from_server(event)
                what = Changed.SAVED_WORDS
                if applied:
                    unsaved.append(event.entry_id)
            else:
                continue
            if applied:
                changed.add(what)
                count += 1
                if (
                    self._chosen is not None
                    and isinstance(event, WordStatusChanged)
                    and self.curriculum.status_set(
                        event.entry_id, _leaves(event.status)
                    )
                ):
                    changed.add(Changed.CURRICULUM)
        if Changed.SAVED_WORDS in changed:
            self._matcher = SavedWordMatcher(self._saved.values())
        for what in sorted(changed - {Changed.CURRICULUM}):
            if what is Changed.SAVED_WORDS and unsaved:
                self._publish(VocabularyChanged(what, unsaved=tuple(unsaved)))
            else:
                self._publish(VocabularyChanged(what))
        if Changed.CURRICULUM in changed:
            self._curriculum_changed()
        elif Changed.SAVED_WORDS in changed:
            self._keep_chosen()
        return count

    def _status_from_server(self, event: WordStatusChanged) -> bool:
        local = self._statuses.get(event.entry_id)
        if (
            local is not None
            and local.is_learners_own
            and (local.at or _NEVER) >= event.at
        ):
            return False
        source = StatusSource.LEARNER
        before = self.status_of_entry(event.entry_id).status
        status = WordStatus.NEW if event.status is WordStatus.LEARNING else event.status
        self._store.add_status_changes(
            [
                StoredStatusChange(
                    event.entry_id,
                    before.value,
                    status.value,
                    FROM_SERVER,
                    event.at,
                )
            ]
        )
        self._statuses[event.entry_id] = StatusRecord(status, source, event.at)
        self._store.save_status(
            StoredStatus(event.entry_id, status.value, source.value, event.at)
        )
        return True

    def _saved_from_server(self, event: WordSaved, describe: Describe) -> bool:
        if event.entry_id in self._saved:
            return False
        text = describe(event.entry_id)
        if text is None:
            return False
        word = SavedWord(
            event.entry_id,
            text.headword,
            text.traditional,
            text.reading,
            text.meaning,
            "",
            "",
            event.at,
        )
        self._saved[event.entry_id] = word
        self._store.save_word(_stored_word(word))
        return True

    def _unsaved_from_server(self, event: WordUnsaved) -> bool:
        saved = self._saved.get(event.entry_id)
        if saved is None or saved.saved_at >= event.at:
            return False
        del self._saved[event.entry_id]
        self._store.delete_word(event.entry_id)
        return True

    def learning_state(self) -> list[LearningEvent]:
        """The whole learning state the server keeps, as Learning's events:
        every status the learner set or imported (a word in the deck is
        `learning`) and every saved word, each at the time it was set - for
        sending again after the server's store was restored (polyglotic-hq
        project 166). Statuses Learning only estimated stay out, as when
        they're set. Safe to call from the connection's thread: it takes
        copies of the two maps (one step each under the GIL) and reads
        only those."""
        statuses = dict(self._statuses)
        saved = dict(self._saved)
        events: list[LearningEvent] = [
            WordStatusChanged(entry_id, record.status, record.at)
            for entry_id, record in statuses.items()
            if record.is_learners_own and record.at is not None
        ]
        events += [
            WordSaved(entry_id, word.saved_at) for entry_id, word in saved.items()
        ]
        return events

    def delete_learning_data(self) -> None:
        """Deletes the learner's learning data on this PC - statuses, saved
        words and sentences, exposure counts, lookups, the days' coverage and listening, and any
        copy of it set aside after damage - once they've confirmed; nothing
        is published (the server's copy goes by its own request). The level
        stays."""
        unsaved = tuple(self._saved)
        self._store.delete_learning_data()
        self._statuses.clear()
        self._saved.clear()
        self._deck.clear()
        for exports in self._exported.values():
            exports.clear()
        self._exposures.clear()
        self._lookups.clear()
        self._counter = ExposureCounter()
        self._coverage.clear()
        self._covering = CoverageCounter()
        self._listening.clear()
        self._listening_runs = ListeningCounter()
        self._matcher = SavedWordMatcher(())
        self._saved_sentences = SentenceSearch()
        self._quiet_set.clear()
        self.curriculum.clear(self._clock())  # chosen still: a new set
        for what in (
            Changed.STATUSES,
            Changed.SAVED_WORDS,
            Changed.SENTENCES,
            Changed.EXPOSURES,
        ):
            if what is Changed.SAVED_WORDS and unsaved:
                self._publish(VocabularyChanged(what, unsaved=unsaved))
            else:
                self._publish(VocabularyChanged(what))
        self._curriculum_changed()

    def take_finished_exposure_days(self, today: date) -> dict[date, Mapping[str, int]]:
        """The daily counts of every UTC day before `today` not handed over
        yet, handed over once: the connection shares them if the learner
        opted in, and drops them if not. Here they're kept, marked as handed
        over, until they're `KEEP_DAILY_WEEKS` old, then deleted (decision
        0041)."""
        days = [day for day in self._store.days_to_hand_over() if day < today]
        taken = {day: self._store.daily_exposures(day) for day in days}
        self._store.mark_handed_over(days)
        oldest = today - timedelta(weeks=KEEP_DAILY_WEEKS)
        self._store.forget_daily_exposures(
            [day for day in self._store.exposure_days() if day < oldest]
        )
        return {day: counts for day, counts in taken.items() if counts}

    def export_anki(
        self,
        describe: Describe | None = None,
        only_new: bool = False,
        file: AnkiFormat = AnkiFormat.DECK,
    ) -> AnkiExport:
        """The saved words and the words in the deck as a CSV file's text
        for Anki (`anki`) - only those not in a `file` of that kind yet if
        `only_new` (`AnkiWords.export` says how each note is made)."""
        return self.anki_words(only_new, file).export(describe)

    def anki_words(
        self, only_new: bool = False, file: AnkiFormat = AnkiFormat.DECK
    ) -> AnkiWords:
        """What an Anki export is made from, as it is now - copied, so it
        can be made into the file on another thread while this vocabulary
        changes (polyglotic-hq 273: the deck file took 5.4 s on the
        interface thread). Quick: no dictionary, no store. `only_new`: the
        words not yet written to that kind of `file` (368) - and the
        sentences (459)."""
        leave_out = (
            frozenset(
                entry_id
                for entry_id, written_at in self._exported[file].items()
                if (saved := self._saved.get(entry_id)) is None
                or saved.note_edited_at is None
                or saved.note_edited_at <= written_at
            )
            if only_new
            else frozenset()
        )
        return AnkiWords(
            dict(self._statuses),
            dict(self._saved),
            dict(self._deck),
            leave_out,
            tuple(
                s
                for s in reversed(self._sentences().sentences())
                if sentence_key(s.id) not in leave_out
            ),
        )

    def mark_exported(
        self,
        entry_ids: Iterable[EntryId],
        file: AnkiFormat = AnkiFormat.DECK,
        *,
        snapshot: AnkiWords | None = None,
    ) -> None:
        """Remembers that these words were written to that kind of Anki
        `file`, so its "only words not exported yet" leaves them out next
        time - the other kind's still has them (368). A snapshot marks only
        the revisions actually written."""
        at = self._clock()
        sentences = (
            {sentence_key(sentence.id): sentence for sentence in snapshot.sentences}
            if snapshot is not None
            else {}
        )
        marked = []
        for entry_id in entry_ids:
            if snapshot is not None:
                sentence = sentences.get(entry_id)
                if sentence is not None:
                    if self.sentence(sentence.id) != sentence:
                        continue
                elif (
                    self._saved.get(entry_id) != snapshot.saved.get(entry_id)
                    or self._deck.get(entry_id) != snapshot.deck.get(entry_id)
                    or self._statuses.get(entry_id) != snapshot.statuses.get(entry_id)
                ):
                    continue
            self._exported[file][entry_id] = at
            marked.append(StoredAnkiExport(entry_id, at, file.value))
        if marked:
            self._store.save_anki_exports(marked)

    def is_exported(self, entry_id: EntryId) -> bool:
        """Whether the word was written to an Anki file of either kind."""
        return any(entry_id in exports for exports in self._exported.values())

    # -- finished captions ------------------------------------------------------------

    @property
    def saved_word_matcher(self) -> SavedWordMatcher:
        """The current immutable matcher for this vocabulary's saved words."""
        return self._matcher

    def saved_spans(self, line: str, words: Sequence[WordInLine]) -> list[SavedSpan]:
        """The saved words in any line - a live update's too."""
        return self._matcher.spans(line, words)

    def caption_finished(
        self,
        caption_id: str,
        words: Sequence[WordInLine],
        by_you: bool,
        source: str = "",
        forms: Sequence[str] = (),
        *,
        session_words: set[EntryId] | None = None,
    ) -> None:
        """Counts a finished caption's words as exposures and towards the
        day's coverage (by their statuses now), once per caption (a join
        finishing it again counts only the difference). `by_you`: from the
        user's own mic - no coverage. `source`: the source it came from,
        `forms`: each word as said - for our curriculum's conversation
        words (polyglotic-hq 491)."""
        now = self._clock()
        day = now.date()
        covered = Coverage() if by_you else coverage_of(words, self._status_now)
        self._counted(
            self._covering.finished(caption_id, covered, day),
            self._counter.finished(caption_id, words, by_you, day),
            session_words,
        )
        if (
            not by_you
            and self._chosen is not None
            and self.curriculum.caption_finished(words, now, caption_id, source, forms)
        ):
            self._curriculum_changed()

    def caption_withdrawn(
        self, caption_id: str, *, session_words: set[EntryId] | None = None
    ) -> None:
        if self._chosen is not None:
            self.curriculum.caption_withdrawn(caption_id)
        self._counted(
            self._covering.withdrawn(caption_id),
            self._counter.withdrawn(caption_id),
            session_words,
        )

    def _counted(
        self,
        coverage: Mapping[date, Coverage],
        exposures: Sequence[ExposureChange],
        session_words: set[EntryId] | None,
    ) -> None:
        self._cover(coverage)
        self._count(exposures, session_words)
        if coverage or exposures:
            self._publish(VocabularyChanged(Changed.EXPOSURES))

    def _status_now(self, facts: EntryFacts) -> WordStatus:
        return self.status(facts).status

    def _cover(self, changes: Mapping[date, Coverage]) -> None:
        if not changes:
            return
        for day, change in changes.items():
            self._coverage[day] = self._coverage.get(day, Coverage()) + change
        self._store.add_coverage(
            [StoredCoverage(d, c.known, c.deck, c.new) for d, c in changes.items()]
        )

    def coverage(self, days: int = RECENT_DAYS) -> Coverage:
        """The coverage of the last `days` UTC days, today included."""
        today = self._clock().date()
        first = today - timedelta(days=days - 1)
        total = Coverage()
        for day, coverage in self._coverage.items():
            if first <= day <= today:
                total += coverage
        return total

    def listened(self, category: str) -> None:
        """A finished caption from a source of `category` (`video`, `game`,
        ...) arrived now - not from the user's own mic: the time since the
        one before counts as listening, if it was a short gap
        (`listening_time`)."""
        counted = self._listening_runs.heard(self._clock(), category)
        if counted is None:
            return
        key = (counted.day, counted.category)
        self._listening[key] = self._listening.get(key, 0.0) + counted.seconds
        self._store.add_listening(
            [StoredListening(counted.day, counted.category, counted.seconds)]
        )
        self._publish(VocabularyChanged(Changed.EXPOSURES))

    def listening(self, days: int | None = None) -> float:
        """Seconds of listening with captions on: in all, or in the last
        `days` UTC days, today included."""
        today = self._clock().date()
        first = date.min if days is None else today - timedelta(days=days - 1)
        return sum(s for (day, _), s in self._listening.items() if first <= day)

    def _count(
        self, changes: Sequence[ExposureChange], session_words: set[EntryId] | None
    ) -> None:
        if not changes:
            return
        counts: dict[EntryId, ExposureCount] = {}
        today = self._day_of(self._clock())
        for change in changes:
            self._facts_of(change.entry_id)
            count = counts.get(change.entry_id) or self.exposures(change.entry_id)
            counts[change.entry_id] = exposure_rules.apply(count, change, False, today)
        if session_words is not None:
            for entry_id, updated in counts.items():
                if not updated.heard:
                    session_words.discard(entry_id)
                elif not self.exposures(entry_id).heard:
                    session_words.add(entry_id)
        self._save_counts(counts, [c for c in changes if not c.by_you])

    def _save_counts(
        self, counts: dict[EntryId, ExposureCount], shared: Sequence[ExposureChange]
    ) -> None:
        self._exposures.update(counts)
        daily: dict[date, dict[str, int]] = {}
        for change in shared:
            day = daily.setdefault(change.day, {})
            day[change.entry_id] = day.get(change.entry_id, 0) + change.delta
        self._store.save_exposures(
            [
                StoredExposures(
                    e,
                    c.heard,
                    c.heard_by_you,
                    c.heard_in_deck,
                    c.first_heard,
                    c.days_heard,
                    c.last_heard,
                )
                for e, c in counts.items()
            ],
            daily,
        )

    def _evidence(self, entry_id: EntryId) -> Evidence:
        """What the learner did with a word, for `knowledge`'s chance."""
        heard = self._exposures.get(entry_id)
        looked = self._lookups.get(entry_id)
        saved = self._saved.get(entry_id)
        if heard is None and looked is None and saved is None:
            return NO_EVIDENCE
        return Evidence(
            heard.days_heard if heard else 0,
            heard.last_heard if heard else None,
            looked,
            saved is not None,
        )

    def exposures(self, entry_id: EntryId) -> ExposureCount:
        return self._exposures.get(entry_id, ExposureCount())

    @property
    def keep_hearing_count(self) -> int:
        return self.words_index.keep_hearing_count()

    def keep_hearing(self, limit: int = 50) -> list[tuple[EntryId, ExposureCount]]:
        """Unfamiliar words heard at least `KEEP_HEARING_MIN` times, most heard first."""
        return self.words_index.keep_hearing(limit)

    def _facts_of(self, entry_id: EntryId) -> EntryFacts | None:
        """The entry's facts in the learner's scheme, read once a run."""
        key = (entry_id, self.scheme)
        if key not in self._looked_up:
            self._looked_up[key] = self._facts(entry_id, key[1])
        return self._looked_up[key]

    def facts_to_read(self) -> Callable[[], FactsRead]:
        """The facts Words asks for - every word met's, in the learner's
        scheme, those not read yet - as a read to run on another thread: it
        touches nothing here, only the dictionary (the facts lookup). Hand
        what it returns to `know_facts`, on this one. Read at start, Words'
        first show reads nothing from the dictionary - 50 ms at 10,000
        words met (polyglotic-hq project 212)."""
        scheme, lookup = self.scheme, self._facts
        met = set(self._exposures) | set(self._statuses) | set(self._saved)
        wanted = [e for e in met if (e, scheme) not in self._looked_up]

        def read() -> FactsRead:
            found = {}
            for entry_id in wanted:
                facts = lookup(entry_id, scheme)
                if facts is not None:
                    found[entry_id] = facts
            return FactsRead(scheme, found)

        return read

    def know_facts(self, read: FactsRead) -> None:
        """Facts read ahead (`facts_to_read`). Facts read since are kept; a
        word the read didn't find is asked for again when wanted - the
        dictionary may have been out."""
        for entry_id, facts in read.found.items():
            self._looked_up.setdefault((entry_id, read.scheme), facts)
        if read.scheme == self.scheme:  # Words' first show reads them ready
            self.words_index.warm()

    def new_words(self, days: int = RECENT_DAYS) -> int:
        """How many words were first heard in the last `days` UTC days,
        today included (words heard before the app kept the day aren't)."""
        first = self._clock().date() - timedelta(days=days - 1)
        return sum(
            1
            for count in self._exposures.values()
            if count.first_heard is not None and count.first_heard >= first
        )

    def met_words(self) -> list[MetWord]:
        """Every word met - heard in a finished caption from what the PC
        played; names never are - that the dictionary has, with its status
        now: for the words-met count and the bands (`bands`)."""
        return self.words_index.met_words()

    @property
    def bands(self) -> BandCounts:
        """The bands' counts of the words met (`met_words`), kept by Words'
        read model as they change (polyglotic-hq 1044)."""
        return self.words_index

    def vocabulary_list(self, status: WordStatus | None = None) -> list[VocabularyRow]:
        """Every word the learner has met - heard, saved, or given a status
        - with its status, most heard first; only those with `status` if
        given."""
        return [self.vocabulary_row(e) for e in self.met_entries(status)]

    def met_entries(self, status: WordStatus | None = None) -> list[EntryId]:
        """The words of `vocabulary_list`, in its order, without a row for
        each: Words shows the first few hundred (`vocabulary_row`) - a row
        and a status for each of 10,000 words met took 15 ms
        (polyglotic-hq project 212)."""
        return self.words_index.met_entries(status)

    def most_heard_keys(self) -> Mapping[EntryId, tuple[int, int, EntryId]]:
        """Cached per-word Most heard sort keys from Words' read model."""
        return self.words_index.most_heard_keys()

    def recent_keys(self) -> Mapping[EntryId, tuple[float, int]]:
        """Cached per-word Recent sort keys from Words' read model."""
        return self.words_index.recent_keys()

    def vocabulary_row(self, entry_id: EntryId) -> VocabularyRow:
        """A word met, as `vocabulary_list` has it."""
        return VocabularyRow(
            entry_id,
            self.status_of_entry(entry_id),
            self.exposures(entry_id),
            self._saved.get(entry_id),
        )


def _leaves(status: WordStatus) -> bool:
    """A status that takes a word out of our curriculum's set."""
    return status in (WordStatus.KNOWN, WordStatus.IGNORED)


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
