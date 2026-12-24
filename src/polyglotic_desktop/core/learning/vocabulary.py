"""The learner's vocabulary: their level, word statuses, saved words and
exposures - Learning's rules in one place, kept through the
`LearningStore` port.

Every change is published to listeners: learning data for the server
(`core.shared`'s `LearningEvent`s) and `VocabularyChanged` for views.
Not thread-safe: use it from one thread (the UI's).
"""

from collections.abc import Callable, Iterable
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from polyglotic_desktop.core.learning.coverage import Coverage, CoverageCounter
from polyglotic_desktop.core.learning.deck_words import DeckWord
from polyglotic_desktop.core.learning.exposures import ExposureCount, ExposureCounter
from polyglotic_desktop.core.learning.knowing import WordKnowledge
from polyglotic_desktop.core.learning.levels import KnownLine, LevelWords
from polyglotic_desktop.core.learning.listening_time import ListeningCounter
from polyglotic_desktop.core.learning.lookups import LookupCount
from polyglotic_desktop.core.learning.saved_words import SavedWord, SavedWordMatcher
from polyglotic_desktop.core.learning.sentences import SentenceSearch
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.learning.vocabulary_exposures import ExposureMixin
from polyglotic_desktop.core.learning.vocabulary_sentences import SentenceMixin
from polyglotic_desktop.core.learning.vocabulary_sync import SyncMixin
from polyglotic_desktop.core.learning.vocabulary_types import (
    FROM_SERVER,
    KEEP_DAILY_WEEKS,
    KEEP_HEARING_MIN,
    QUIET_SET,
    AnkiExport,
    AnkiFormat,
    Changed,
    Describe,
    EntryText,
    FactsLookup,
    FactsRead,
    LineSource,
    Listener,
    VocabularyChanged,
    VocabularyRow,
    _admitted,
    _local_day,
    _sentence,
    _stored_sentence,
    _utc_now,
    sentence_key,
    words_and_sentences,
)
from polyglotic_desktop.core.learning.vocabulary_words import AnkiWords, WordsMixin
from polyglotic_desktop.core.learning.words_index import Touched, Watched, WordsIndex
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    LearningEvent,
    Level,
    WordStatus,
    WordStatusChanged,
)
from polyglotic_desktop.ports.clips import SentenceClips
from polyglotic_desktop.ports.history import SessionMarks
from polyglotic_desktop.ports.learning import (
    LearningStore,
    StatusBatch,
    StatusBatchResult,
    StoredCurriculumWord,
    StoredLevel,
    StoredLineChange,
    StoredLookups,
    StoredSetWord,
    StoredStatus,
    StoredStatusChange,
    StoredStatusEdit,
)

if TYPE_CHECKING:
    from polyglotic_desktop.core.learning.status_owner import StatusOwner

__all__ = [
    "FROM_SERVER",
    "KEEP_DAILY_WEEKS",
    "KEEP_HEARING_MIN",
    "QUIET_SET",
    "AnkiExport",
    "AnkiFormat",
    "AnkiWords",
    "Changed",
    "Describe",
    "EntryText",
    "FactsLookup",
    "FactsRead",
    "LineSource",
    "Listener",
    "Vocabulary",
    "VocabularyChanged",
    "VocabularyRow",
    "_sentence",
    "_stored_sentence",
    "sentence_key",
    "words_and_sentences",
]


class Vocabulary(SentenceMixin, SyncMixin, ExposureMixin, WordsMixin):
    def __init__(
        self,
        store: LearningStore,
        facts: FactsLookup,
        default_scheme: str,
        clock: Callable[[], datetime] = _utc_now,
        day_of: Callable[[datetime], date] = _local_day,
        level_words: LevelWords | None = None,
        starting: KnownLine | None = None,
        describe: Describe | None = None,
        *,
        status_post: Callable[[Callable[[], None]], None] | None = None,
    ) -> None:
        """`default_scheme`: fallback level scheme (`hsk-2025`, `en-frequency`).
        `day_of`: local day for daily meetings; `level_words`: words per level;
        `starting`: initial estimate when no level is set. Supply `status_post`
        only for an exclusive, consistent local store drained on this thread."""
        self.sentence_clips: SentenceClips | None = None
        self.session_marks: SessionMarks | None = None
        self._store = store
        self._owner: StatusOwner | None = None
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
        data = store.load()
        self._line = (
            KnownLine.stored(data.level.scheme, data.level.midpoint)
            if data.level
            else None
        )
        self._touched = Touched()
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
        if not any(w.name == "deck_merged" for w in data.set_words) and (
            self._deck or had_learning
        ):
            self._migrate_deck_merged(had_learning, describe)
        self._exported: dict[AnkiFormat, dict[EntryId, datetime]] = {
            file: {} for file in AnkiFormat
        }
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
        self.knowledge = WordKnowledge(
            self._statuses.get,
            lambda: self._line,
            self._starting,
            level_words,
            self._evidence,
            clock,
            day_of,
        )
        self._lookups = {
            EntryId(k.entry_id): LookupCount(
                k.pinned, k.hovered, k.last_at, k.pinned_since_known
            )
            for k in data.lookups
        }
        for entry_id in [
            e for e, own in self._statuses.items() if self._one_click(e, own)
        ]:
            del self._statuses[entry_id]  # kept in the file; not evidence
        self._delivery: object | None = None
        if status_post is not None:
            from polyglotic_desktop.core.learning.status_owner import (
                StatusOwner as Owner,
            )

            self._owner = Owner(
                store, status_post, self._statuses, self._lookups, set(had_learning)
            )
        self._curriculum_words: dict[EntryId, StoredCurriculumWord] = {
            EntryId(w.entry_id): w for w in data.curriculum_words
        }
        """Legacy curriculum rows kept passive on disk for rollback/merge."""
        self._quiet_set: dict[EntryId, StoredSetWord] = {
            EntryId(w.entry_id): w for w in data.set_words if w.name == QUIET_SET
        }
        """Legacy quiet-set rows kept passive on disk for rollback/merge."""
        self.words_index = WordsIndex(
            self._statuses,
            self._saved,
            self._exposures,
            self._touched,
            self._facts_of,
            self.knowledge.status,
            KEEP_HEARING_MIN,
        )

    def _migrate_deck_merged(
        self, had_learning: dict[EntryId, datetime], describe: Describe | None
    ) -> None:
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
            if eid in self._saved:
                continue
            if describe is None:
                self._keep_saved_word(SavedWord(eid, "", "", "", "", "", "", at))
            elif (text := describe(eid)) is not None and text.headword:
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
        self._store.save_set_words(
            [StoredSetWord("deck_merged", "*", (), self._clock())]
        )

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def unsubscribe(self, listener: Listener) -> None:
        """Stop a view that has closed from receiving vocabulary changes."""
        if listener in self._listeners:
            self._listeners.remove(listener)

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
        if self._owner is not None:
            for listener in tuple(self._listeners):
                self._owner.notify(listener, event)
            return
        for listener in self._listeners:
            listener(event)

    # -- the level ---------------------------------------------------------------

    @property
    def line(self) -> KnownLine | None:
        """The learner's known line, or None until they set one (Learning's
        or Words' Change your level; the first run doesn't ask):
        words are estimated at a middle level meanwhile."""
        return self._line

    @property
    def estimating(self) -> KnownLine:
        """The line words' statuses are estimated on now: the learner's,
        or until they set one a middle level (`KnownLine.starting`) - the
        first run doesn't ask."""
        return self.knowledge.estimating

    @property
    def scheme(self) -> str:
        """The level scheme words' levels are read in for this learner:
        the one their line is kept in, or - for a line said in words, or
        none yet - the language's own."""
        if self._line is not None and self._line.by_level:
            return self._line.scale
        return self._default_scheme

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

    @_admitted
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
        """`knowledge.needs_no_link`: word links "past what I know"."""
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

    @_admitted
    def set_statuses(
        self,
        entry_ids: Iterable[EntryId],
        status: WordStatus,
        source: StatusSource = StatusSource.LEARNER,
    ) -> None:
        """Sets several words' status at once - words picked together in a
        list: each as `set_status` would, each sent to
        the server as its own, but views hear of it once."""
        self._set_statuses(entry_ids, status, source, self._clock())

    def _status_edit(
        self,
        entry_id: EntryId,
        status: WordStatus,
        source: StatusSource,
        at: datetime,
        before: WordStatus,
    ) -> StoredStatusEdit:
        if status is WordStatus.LEARNING:
            status = WordStatus.NEW
        if source is not StatusSource.ESTIMATED:
            prior = self._statuses.get(entry_id)
            if prior is not None and prior.at is not None:
                prev_ms = prior.at.replace(
                    microsecond=(prior.at.microsecond // 1000) * 1000
                )
                at_ms = at.replace(microsecond=(at.microsecond // 1000) * 1000)
                if at_ms <= prev_ms:
                    at = prev_ms + timedelta(milliseconds=1)
        reset = None
        looked = self._lookups.get(entry_id)
        if source is StatusSource.LEARNER and looked and looked.pinned_since_known:
            assert looked.last is not None
            reset = StoredLookups(entry_id, looked.pinned, looked.hovered, looked.last)
        return StoredStatusEdit(
            StoredStatus(entry_id, status.value, source.value, at),
            reset,
            StoredStatusChange(entry_id, before.value, status.value, source.value, at),
        )

    def _set_statuses(
        self,
        entry_ids: Iterable[EntryId],
        status: WordStatus,
        source: StatusSource,
        at: datetime,
    ) -> None:
        history = []
        for key in dict.fromkeys(entry_ids):
            edit = self._status_edit(
                key, status, source, at, self.status_of_entry(key).status
            )
            if self._owner:
                self._owner.changed(key, status=True)
            current = WordStatus(edit.status.status)
            write_at = edit.status.at
            self._statuses[key] = StatusRecord(current, source, write_at)
            self._store.save_status(edit.status)
            if edit.reset is not None:
                self._lookups[key] = self._lookups[key].said()
                self._store.save_lookups(edit.reset)
            if source is not StatusSource.ESTIMATED:
                self._publish(WordStatusChanged(key, current, write_at))
            history.append(edit.history)
        self._store.add_status_changes(history)
        self._publish(VocabularyChanged(Changed.STATUSES))

    @property
    def has_status_owner(self) -> bool:
        """Whether this vocabulary has an active background StatusOwner."""
        return self._owner is not None

    @property
    def status_owner_open(self) -> bool:
        """Whether this vocabulary's StatusOwner can still admit future offers."""
        return self._owner is not None and not self._owner.sealed

    @property
    def learning_failed(self) -> bool:
        """Whether a terminal fault sealed this vocabulary's status owner."""
        return self._owner is not None and self._owner.failed

    def adopt_status_owner_thread(self) -> None:
        """Transfer status ownership to the current thread after background loading."""
        if self._owner is not None:
            self._owner.adopt_thread()

    def run_admitted(self, action: Callable[[], None]) -> bool:
        """Run a direct write now, defer behind a pending batch, or False if sealed."""
        if self._owner is None:
            action()
            return True
        from polyglotic_desktop.core.learning.status_owner import NotAdmitted

        try:
            action()
        except NotAdmitted:
            if self.status_owner_open:
                self._owner.when_idle(action)
                return True
            return False
        return True

    def _status_owner(self) -> "StatusOwner":
        if self._owner is None:
            raise RuntimeError("Status commands require an owner dispatcher")
        return self._owner

    def mark_statuses(
        self,
        entry_ids: Iterable[EntryId],
        status: WordStatus,
        done: Callable[[StatusBatchResult], None],
    ) -> bool:
        """Mark resolved entries. False means an empty change, with no callback."""
        owner = self._status_owner()

        def plan() -> StatusBatch:
            if status is not WordStatus.KNOWN and status is not WordStatus.NEW:
                raise ValueError("Expected Known or New")
            at = self._clock()
            edits = []
            for key in dict.fromkeys(entry_ids):
                facts = self._facts(key, self.scheme)
                if facts is None or facts.entry_id != key:
                    raise ValueError("Unresolved or merged entry")
                if owner.already_marked(key, status):
                    continue
                edits.append(
                    self._status_edit(
                        key, status, StatusSource.LEARNER, at, self.status(facts).status
                    )
                )
            return tuple(edits)

        def publish(edits: StatusBatch) -> None:
            for edit in edits:
                row = edit.status
                self._publish(WordStatusChanged(EntryId(row.entry_id), status, row.at))
            self._publish(VocabularyChanged(Changed.STATUSES))

        return owner.submit(plan, publish, done)

    @property
    def undo_token(self) -> object | None:
        """Opaque identity of the last locally reversible mark, if any."""
        return self._owner.token if self._owner else None

    def undo_statuses(
        self, token: object, done: Callable[[StatusBatchResult], None]
    ) -> bool:
        """False for a stale token. Publishes fresh status events for sync."""
        owner = self._status_owner()

        def publish(edits: StatusBatch) -> None:
            for edit in edits:
                row = edit.status
                self._publish(
                    WordStatusChanged(
                        EntryId(row.entry_id), WordStatus(row.status), row.at
                    )
                )
            self._publish(VocabularyChanged(Changed.STATUSES))

        return owner.submit(
            lambda: owner.inverse(token, self._clock()),
            publish,
            done,
            undo=True,
        )

    def drain_statuses(self, drained: Callable[[], None]) -> None:
        """Seal admission. Dispose the store only after accepted callbacks finish."""
        self._status_owner().drain(drained)

    @property
    def status_error(self) -> type[Exception] | None:
        """Last callback or queued edit error, without its content."""
        return self._owner.last_error if self._owner else None
