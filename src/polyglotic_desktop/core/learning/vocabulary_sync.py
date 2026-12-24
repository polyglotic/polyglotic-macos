"""Merged-entry migration, server replay, and wipe operations for Vocabulary."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import replace
from functools import partial
from typing import overload

from polyglotic_desktop.core.learning.coverage import CoverageCounter
from polyglotic_desktop.core.learning.exposures import ExposureCount, ExposureCounter
from polyglotic_desktop.core.learning.listening_time import ListeningCounter
from polyglotic_desktop.core.learning.saved_words import SavedWord, SavedWordMatcher
from polyglotic_desktop.core.learning.sentences import SentenceSearch
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.learning.vocabulary_types import (
    _NEVER,
    FROM_SERVER,
    Changed,
    Describe,
    VocabularyChanged,
    _admitted,
    _stored_word,
    _VocabularyState,
)
from polyglotic_desktop.core.shared import (
    EntryId,
    LearningEvent,
    WordSaved,
    WordStatus,
    WordStatusChanged,
    WordUnsaved,
)
from polyglotic_desktop.ports.learning import (
    StoredAnkiExport,
    StoredStatus,
    StoredStatusChange,
)


class SyncMixin(_VocabularyState):
    """Merged-entry migration, server replay, and wipe operations for Vocabulary."""

    @_admitted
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
        30,000 words met on CC-CEDICT."""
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
        return moved

    def _move(self, old_id: EntryId, new_id: EntryId) -> None:
        if self._owner:
            self._owner.changed(old_id, status=True)
            self._owner.changed(new_id)
        status = self._statuses.pop(old_id, None)
        if status is not None:
            current = self._statuses.get(new_id)
            if current is None or (current.at or _NEVER) < (status.at or _NEVER):
                if self._owner:
                    self._owner.changed(new_id, status=True)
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
        curriculum_word = self._curriculum_words.pop(old_id, None)
        if curriculum_word is not None and new_id not in self._curriculum_words:
            moved_curriculum = curriculum_word._replace(entry_id=new_id)
            self._curriculum_words[new_id] = moved_curriculum
            self._store.save_curriculum_words([moved_curriculum])
        quiet_word = self._quiet_set.pop(old_id, None)
        if quiet_word is not None and new_id not in self._quiet_set:
            moved_quiet = replace(quiet_word, entry_id=new_id)
            self._quiet_set[new_id] = moved_quiet
            self._store.save_set_words([moved_quiet])
        self._store.forget_entry(old_id)

    # -- learning data from the server, and deleting it --------------------------------

    @overload
    def apply_from_server(
        self, events: Sequence[LearningEvent], describe: Describe
    ) -> int: ...

    @overload
    def apply_from_server(
        self,
        events: Sequence[LearningEvent],
        describe: Describe,
        *,
        done: Callable[[int | None], None],
    ) -> None: ...

    def apply_from_server(
        self,
        events: Sequence[LearningEvent],
        describe: Describe,
        *,
        done: Callable[[int | None], None] | None = None,
    ) -> int | None:
        """Statuses and saved words as the server has them - set on another
        PC, or this one - applied by protocol.md's rule (the latest `at`
        wins) and **not published again**. A status from the server is the
        learner's own, so it also wins over one Learning only estimated. A
        word saved elsewhere is saved here, with
        its text from this PC's dictionary (`describe`) and no source
        sentence (that stays on the PC it was saved on); one this
        dictionary hasn't got is left out. Returns how many entries
        changed. With done, queue the whole arrival behind a pending mark
        and report its count later (None if processing failed)."""
        if done is not None:
            self._status_owner().offer(
                lambda: partial(self._apply_from_server, tuple(events), describe), done
            )
            return None
        if self._owner:
            with self._owner.writing():
                return self._apply_from_server(events, describe)
        return self._apply_from_server(events, describe)

    def _apply_from_server(
        self, events: Sequence[LearningEvent], describe: Describe
    ) -> int:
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
        if Changed.SAVED_WORDS in changed:
            self._matcher = SavedWordMatcher(self._saved.values())
        for what in sorted(changed):
            if what is Changed.SAVED_WORDS and unsaved:
                self._publish(VocabularyChanged(what, unsaved=tuple(unsaved)))
            else:
                self._publish(VocabularyChanged(what))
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
        if self._owner:
            self._owner.changed(event.entry_id, status=True)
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
        sending again after the server's store was restored. Statuses Learning only
        estimated stay out, as when
        they're set. Safe to call from the connection's thread: it takes
        copies of the two maps (one step each under the GIL) and reads
        only those."""
        if self._owner:
            with self._owner.snapshot:
                statuses = dict(self._statuses)
                saved = dict(self._saved)
        else:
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

    @_admitted
    def delete_learning_data(self) -> None:
        """Deletes the learner's learning data on this PC - statuses, saved
        words and sentences, exposure counts, lookups, the days' coverage and listening, and any
        copy of it set aside after damage - once they've confirmed; nothing
        is published (the server's copy goes by its own request). The level
        stays."""
        unsaved = tuple(self._saved)
        self._store.delete_learning_data()
        if self._owner:
            self._owner.cleared()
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
        self._curriculum_words.clear()
        self._quiet_set.clear()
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
