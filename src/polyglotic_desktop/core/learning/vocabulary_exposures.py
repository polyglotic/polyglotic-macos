"""Exposure counting, coverage, listening time, and word-list queries."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from datetime import date, datetime, timedelta
from functools import partial

from polyglotic_desktop.core.learning import exposures as exposure_rules
from polyglotic_desktop.core.learning.bands import BandCounts, MetWord
from polyglotic_desktop.core.learning.coverage import (
    RECENT_DAYS,
    Coverage,
    coverage_of,
)
from polyglotic_desktop.core.learning.exposures import ExposureChange, ExposureCount
from polyglotic_desktop.core.learning.knowing import NO_EVIDENCE, Evidence
from polyglotic_desktop.core.learning.saved_words import SavedSpan, SavedWordMatcher
from polyglotic_desktop.core.learning.vocabulary_types import (
    KEEP_DAILY_WEEKS,
    Changed,
    FactsRead,
    VocabularyChanged,
    VocabularyRow,
    _admitted,
    _VocabularyState,
)
from polyglotic_desktop.core.shared import (
    EntryFacts,
    EntryId,
    WordInLine,
    WordStatus,
)
from polyglotic_desktop.ports.learning import (
    StoredCoverage,
    StoredExposures,
    StoredListening,
)

_LOOKED_UP_KEPT = 32_768


class ExposureMixin(_VocabularyState):
    """Exposure counting, coverage, listening time, and word-list queries."""

    @_admitted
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

    @property
    def saved_word_matcher(self) -> SavedWordMatcher:
        """The current immutable matcher for this vocabulary's saved words."""
        return self._matcher

    def saved_spans(self, line: str, words: Sequence[WordInLine]) -> list[SavedSpan]:
        """The saved words in any line - a live update's too."""
        return self._matcher.spans(line, words)

    @contextmanager
    def caption_delivery(self, delivery: object) -> Iterator[None]:
        """Reserve one passive delivery before touching History."""
        from polyglotic_desktop.core.learning.status_owner import NotAdmitted

        owner = self._status_owner()
        owner.assert_owner_thread()
        if self._delivery is not None:
            raise NotAdmitted
        with owner.passive():
            self._delivery = delivery
            try:
                yield
            finally:
                self._delivery = None

    def _counting(self, delivery: object | None) -> AbstractContextManager[None]:
        if self._owner is None:
            return nullcontext()
        if delivery is None:
            return self._owner.writing()
        self._owner.assert_owner_thread()
        if delivery is not self._delivery:
            from polyglotic_desktop.core.learning.status_owner import NotAdmitted

            raise NotAdmitted
        return nullcontext()

    def caption_finished(
        self,
        caption_id: str,
        words: Sequence[WordInLine],
        by_you: bool,
        source: str = "",
        forms: Sequence[str] = (),
        *,
        session_words: set[EntryId] | None = None,
        delivery: object | None = None,
    ) -> None:
        """Counts a finished caption's words as exposures and towards the
        day's coverage (by their statuses now), once per caption (a join
        finishing it again counts only the difference). `by_you`: from the
        user's own mic - no coverage."""
        with self._counting(delivery):
            day = self._clock().date()
            covered = Coverage() if by_you else coverage_of(words, self._status_now)
            self._counted(
                self._covering.finished(caption_id, covered, day),
                self._counter.finished(caption_id, words, by_you, day),
                session_words,
            )

    def caption_withdrawn(
        self,
        caption_id: str,
        *,
        session_words: set[EntryId] | None = None,
        delivery: object | None = None,
    ) -> None:
        with self._counting(delivery):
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

    def listened(
        self,
        category: str,
        *,
        done: Callable[[bool], None] | None = None,
        delivery: object | None = None,
    ) -> None:
        """A finished caption from a source of `category` (`video`, `game`,
        ...) arrived now - not from the user's own mic: the time since the
        one before counts as listening, if it was a short gap
        (`listening_time`). With done, allow queuing behind a pending mark."""
        if done is not None:
            self._status_owner().offer(
                lambda: partial(self._record_listened, category, self._clock()),
                lambda ok: done(bool(ok)),
            )
        else:
            with self._counting(delivery):
                self._record_listened(category, self._clock())

    def _record_listened(self, category: str, at: datetime) -> bool:
        counted = self._listening_runs.heard(at, category)
        if counted is None:
            return False
        key = (counted.day, counted.category)
        self._listening[key] = self._listening.get(key, 0.0) + counted.seconds
        self._store.add_listening(
            [StoredListening(counted.day, counted.category, counted.seconds)]
        )
        self._publish(VocabularyChanged(Changed.EXPOSURES))
        return True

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
            if len(self._looked_up) >= _LOOKED_UP_KEPT:
                self._looked_up.clear()
            self._looked_up[key] = self._facts(entry_id, key[1])
        return self._looked_up[key]

    def facts_to_read(self) -> Callable[[], FactsRead]:
        """The facts Words asks for - every word met's, in the learner's
        scheme, those not read yet - as a read to run on another thread: it
        touches nothing here, only the dictionary (the facts lookup). Hand
        what it returns to `know_facts`, on this one. Read at start, Words'
        first show reads nothing from the dictionary - 50 ms at 10,000
        words met."""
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

    @_admitted
    def know_facts(self, read: FactsRead) -> None:
        """Facts read ahead (`facts_to_read`). Facts read since are kept; a
        word the read didn't find is asked for again when wanted - the
        dictionary may have been out."""
        for entry_id, facts in read.found.items():
            if len(self._looked_up) >= _LOOKED_UP_KEPT:
                self._looked_up.clear()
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
        read model as they change."""
        return self.words_index

    def vocabulary_list(self, status: WordStatus | None = None) -> list[VocabularyRow]:
        """Every word the learner has met - heard, saved, or given a status
        - with its status, most heard first; only those with `status` if
        given."""
        return [self.vocabulary_row(e) for e in self.met_entries(status)]

    def met_entries(self, status: WordStatus | None = None) -> list[EntryId]:
        """The words of `vocabulary_list`, in its order, without a row for
        each: Words shows the first few hundred (`vocabulary_row`) - a row
        and a status for each of 10,000 words met took 15 ms."""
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
