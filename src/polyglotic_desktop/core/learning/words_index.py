"""Words' read model (polyglotic-hq 1044, 933 learning-3): every word met in
Words' order, each one's status now, the words met for the count and the
bands, and the words you keep hearing - kept up to date by the changes
themselves, so Words reads them instead of going through every word met on
the interface thread at each show. Before it, at 30,000 words met on
gpubox, Words' first show took 83.9 ms against its 50 and a first search
60.7 against 30 (933's job 12, 2026-11-26).

Learning's three maps - statuses, saved words, exposures - are `Watched`:
each write names its entry in `Touched`, in constant time, whichever code
makes it; a counted caption pays only that. The next read brings each
touched entry up to date: its place in the order (moved by bisection, or
everything sorted again when many moved), its status, and its part in the
bands' counts (`bands.Tally`). A level change estimates the statuses again
and keeps the order; a cleared map, or a level scheme of its own, has it
built again when next read. Nothing is built until it is first read - not
at the start. Words' search reads each word's `search_line`, made as its
text is read ahead.

The facts are Learning's own (`Vocabulary._facts_of`, read once a run), so
the index answers as the scans it replaced did, read ahead or not. Its
words met come in no set order: they're counted, never listed.
"""

from __future__ import annotations

from bisect import bisect_left, insort
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TypeVar, overload

from polyglotic_desktop.core.learning.bands import Band, MetWord, Tally
from polyglotic_desktop.core.learning.exposures import ExposureCount
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.statuses import StatusRecord
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordStatus

Facts = Callable[[EntryId], EntryFacts | None]
OrderKey = tuple[int, int, EntryId]
"""Words' order: most heard (from the PC, then by you) first, then by ID."""
RecentKey = tuple[float, int]
"""Words' recent order: newest activity timestamp first, then most heard."""
OftenKey = tuple[int, EntryId]
"""The words you keep hearing's order: most heard first, then by ID."""

_EPOCH = datetime.min.replace(tzinfo=UTC)
_UNIX_EPOCH_ORDINAL = date(1970, 1, 1).toordinal()

SORT_FROM = 800
"""Touched entries, from which the order is sorted again whole rather than
each moved by bisection. On gpubox at 30,000 words met (2026-11-29) a move
took 11.3 microseconds and a whole sort 1.9 to 10.7 ms, as the entries
come: a sort is the quicker from about 900. Range 1 to 30,000; a speed
choice only - either way gives the same order."""

SEARCH_LINES = "\n"
"""Between a word's texts in its search line (`search_line`)."""

V = TypeVar("V")
T = TypeVar("T")


def search_line(headword: str, other: str, reading: str, meaning: str) -> str:
    """What Words' search looks in for a word: its headword, other form,
    reading and meaning, in lower case, a line each. A query without a
    line break is in it just when it's in one of the four: it can only be
    found within one line, and each line is one of them. Made for each
    word met as its text is read ahead (`LearningTools.prepare`), off the
    interface thread: making them all at a first search took most of its
    60.7 ms at 30,000 words met (polyglotic-hq 1044)."""
    return SEARCH_LINES.join((headword, other, reading, meaning)).lower()


class Touched:
    """What changed in Learning's maps since the index last read them: the
    entries written (`entries`), or `everything` once a map was cleared."""

    __slots__ = ("entries", "everything")

    def __init__(self) -> None:
        self.entries: set[EntryId] = set()
        self.everything = False


class Watched(dict[EntryId, V]):
    """One of Learning's maps, naming each entry written in `Touched` -
    every way a dict can be written, so no writer is missed."""

    __slots__ = ("_touched",)

    def __init__(self, touched: Touched, items: Mapping[EntryId, V]) -> None:
        super().__init__(items)
        self._touched = touched

    def __setitem__(self, key: EntryId, value: V) -> None:
        super().__setitem__(key, value)
        self._touched.entries.add(key)

    def __delitem__(self, key: EntryId) -> None:
        super().__delitem__(key)
        self._touched.entries.add(key)

    @overload
    def pop(self, key: EntryId, /) -> V: ...
    @overload
    def pop(self, key: EntryId, default: V, /) -> V: ...
    @overload
    def pop(self, key: EntryId, default: T, /) -> V | T: ...
    def pop(self, key: EntryId, /, *default: object) -> object:
        self._touched.entries.add(key)
        return super().pop(key, *default)

    def popitem(self) -> tuple[EntryId, V]:
        key, value = super().popitem()
        self._touched.entries.add(key)
        return key, value

    def setdefault(self, key: EntryId, default: V, /) -> V:
        if key not in self:
            self[key] = default
        return self[key]

    def update(  # type: ignore[override]
        self, other: Mapping[EntryId, V] | Iterable[tuple[EntryId, V]], /
    ) -> None:
        if isinstance(other, Mapping):  # a caption's counts: no loop here
            super().update(other)
            self._touched.entries.update(other.keys())
            return
        for key, value in other:
            self[key] = value

    def __ior__(  # type: ignore[override,misc]
        self, other: Mapping[EntryId, V] | Iterable[tuple[EntryId, V]], /
    ) -> Watched[V]:
        self.update(other)
        return self

    def clear(self) -> None:
        super().clear()
        self._touched.everything = True


@dataclass(frozen=True)
class WordsSnapshot:
    """What the index answers, to compare with a fresh build: the words met
    as a mapping, since they come in no set order."""

    met_entries: tuple[EntryId, ...]
    entries_by_status: Mapping[WordStatus, tuple[EntryId, ...]]
    met_words: Mapping[EntryId, MetWord]
    keep_hearing: tuple[tuple[EntryId, ExposureCount], ...]


class WordsIndex:
    """Words' read model over Learning's maps (read, never written here)."""

    def __init__(
        self,
        statuses: Mapping[EntryId, StatusRecord],
        saved: Mapping[EntryId, SavedWord],
        exposures: Mapping[EntryId, ExposureCount],
        touched: Touched,
        facts: Facts,
        estimated: Callable[[EntryFacts], WordStatus],
        keep_hearing_min: int,
    ) -> None:
        self._statuses = statuses
        self._saved = saved
        self._exposures = exposures
        self._touched = touched
        self._facts = facts
        self._estimated = estimated
        """A word's status by what the learner knows (`WordKnowledge.status`)."""
        assert keep_hearing_min >= 1, "a word you keep hearing was heard"
        self._keep_hearing_min = keep_hearing_min
        # the order: counts and IDs only, no facts (`prepare` reads it first)
        self._ordered = False
        self._key: dict[EntryId, OrderKey] = {}
        self._keys: list[OrderKey] = []
        self._ids: list[EntryId] = []
        """The entries of `_keys`, in step with them."""
        self._often: list[OftenKey] = []
        # the statuses: each word's facts read
        self._statused = False
        self._fact: dict[EntryId, EntryFacts | None] = {}
        self._status: dict[EntryId, WordStatus] = {}
        self._met: dict[EntryId, MetWord] = {}
        self._tally = Tally()
        """The bands' counts of `_met`, kept with it."""
        self._aliases: dict[EntryId, set[EntryId]] = {}
        """Entries whose facts name another entry (one merged into it),
        under that one's ID: its status is theirs."""
        # what's worked out from both, until the next change
        self._by_status: dict[WordStatus, list[EntryId]] = {}
        self._keep_hearing_count: int | None = None
        self._recent_built = False
        self._recent: dict[EntryId, RecentKey] = {}

    # -- reads -------------------------------------------------------------------

    def met_entries(self, status: WordStatus | None = None) -> list[EntryId]:
        """Every word met - heard, saved or given a status - in Words'
        order; only those with `status` if given."""
        self._catch_up()
        if status is None:
            return list(self._order())
        found = self._by_status.get(status)
        if found is None:
            of = self._statuses_now()
            found = self._by_status[status] = [
                e for e in self._order() if of[e] is status
            ]
        return list(found)

    def met_words(self) -> list[MetWord]:
        """Every word heard from the PC that the dictionary has, names left
        out, with its status now - in no set order."""
        self._catch_up()
        self._statuses_now()
        return list(self._met.values())

    def keep_hearing_count(self) -> int:
        """Exact count of unknown words heard at least `keep_hearing_min` times,
        excluding names (uncapped for Words' badge)."""
        self._catch_up()
        if self._keep_hearing_count is None:
            self._ensure_order()
            status = self._statuses_now()
            fact = self._fact
            self._keep_hearing_count = sum(
                1
                for _, entry_id in self._often
                if (facts := fact[entry_id]) is not None
                and not facts.is_name
                and status[entry_id] is WordStatus.NEW
            )
        return self._keep_hearing_count

    def keep_hearing(self, limit: int) -> list[tuple[EntryId, ExposureCount]]:
        """Up to `limit` new words heard at least `keep_hearing_min` times,
        most heard first; names never."""
        self._catch_up()
        self._ensure_order()
        status = self._statuses_now()
        fact, exposures = self._fact, self._exposures
        found: list[tuple[EntryId, ExposureCount]] = []
        for _, entry_id in self._often:
            if len(found) >= limit:
                break
            facts = fact[entry_id]
            if facts is None or facts.is_name:
                continue
            if status[entry_id] is WordStatus.NEW:
                found.append((entry_id, exposures[entry_id]))
        return found

    def by_frequency(self, sizes: Sequence[int]) -> tuple[list[Band], Band]:
        """The words met by frequency band (`bands.by_frequency`), kept."""
        self._catch_up()
        self._statuses_now()
        return self._tally.by_frequency(sizes)

    def by_level(self, sizes: Mapping[int, int]) -> dict[int, Band]:
        """The words met by level (`bands.by_level`), kept."""
        self._catch_up()
        self._statuses_now()
        return self._tally.by_level(sizes)

    @property
    def snapshot(self) -> WordsSnapshot:
        """Everything the index answers now."""
        self.warm()
        return WordsSnapshot(
            tuple(self.met_entries()),
            {status: tuple(self.met_entries(status)) for status in WordStatus},
            dict(self._met),
            tuple(self.keep_hearing(len(self._exposures))),
        )

    # -- keeping up ------------------------------------------------------------------

    def most_heard_keys(self) -> Mapping[EntryId, OrderKey]:
        """Per-entry Most heard sort keys (`(-heard, -heard_by_you, entry_id)`)."""
        self._catch_up()
        self._ensure_order()
        return self._key

    def recent_keys(self) -> Mapping[EntryId, RecentKey]:
        """Per-entry Recent sort keys (`(-recency_timestamp, -heard)`)."""
        self._catch_up()
        self._ensure_recent()
        return self._recent

    def warm(self) -> None:
        """Build what isn't built and catch up now - when the facts are
        read ahead, so Words' first show reads them ready."""
        self._catch_up()
        self._ensure_order()
        self._statuses_now()
        self._ensure_recent()

    def line_moved(self, facts_changed: bool) -> None:
        """The learner's level line moved: the statuses it estimates
        estimated again, the order kept - or, if `facts_changed` (a level
        scheme of its own), everything about the statuses read again when
        next wanted. A word with a status of its own, or without facts,
        keeps the one it has; only a word whose status changed is counted
        again in the bands."""
        self._catch_up()
        self._clear_worked_out()
        if not self._statused:
            return
        if facts_changed:
            self._statused = False
            self._recent_built = False
            self._recent.clear()
            return
        estimated, statuses = self._estimated, self._statuses
        status, met, tally = self._status, self._met, self._tally
        for entry_id, facts in self._fact.items():
            if facts is None or facts.entry_id in statuses:
                continue  # not the line's to say
            now = estimated(facts)
            if now is status[entry_id]:
                continue
            status[entry_id] = now
            word = met.get(entry_id)
            if word is not None:
                tally.remove(word)
                met[entry_id] = word = (facts, now)
                tally.add(word)

    def _catch_up(self) -> None:
        touched = self._touched
        if touched.everything:
            touched.everything = False
            touched.entries.clear()
            self._ordered = self._statused = self._recent_built = False
            self._recent.clear()
            self._clear_worked_out()
            return
        if not touched.entries:
            return
        entries = touched.entries
        touched.entries = set()
        self._clear_worked_out()
        if self._ordered:
            self._reorder(entries)
        if self._statused:
            for entry_id in list(entries):
                entries.update(self._aliases.get(entry_id, ()))
            self._restatus(entries)
        if self._recent_built:
            self._update_recent(entries)

    def _clear_worked_out(self) -> None:
        self._by_status = {}
        self._keep_hearing_count = None

    # -- the order --------------------------------------------------------------------

    def _member(self, entry_id: EntryId) -> bool:
        return (
            entry_id in self._exposures
            or entry_id in self._statuses
            or entry_id in self._saved
        )

    def _order_key(self, entry_id: EntryId) -> OrderKey | None:
        count = self._exposures.get(entry_id)
        if count is not None:
            return (-count.heard, -count.heard_by_you, entry_id)
        if entry_id in self._statuses or entry_id in self._saved:
            return (0, 0, entry_id)  # never heard: no exposures
        return None

    def _often_key(self, key: OrderKey | None) -> OftenKey | None:
        """Its place among the words you keep hearing, if heard enough."""
        if key is None or -key[0] < self._keep_hearing_min:
            return None
        return (key[0], key[2])

    def _ensure_order(self) -> None:
        if self._ordered:
            return
        key = {e: (-c.heard, -c.heard_by_you, e) for e, c in self._exposures.items()}
        for entry_id in (*self._statuses, *self._saved):
            if entry_id not in key:
                key[entry_id] = (0, 0, entry_id)  # never heard: no exposures
        self._key = key
        self._sort()
        self._ordered = True

    def _sort(self) -> None:
        self._keys = sorted(self._key.values())  # most heard first, then by ID
        self._ids = [entry_id for _, _, entry_id in self._keys]
        # most heard first: the counts never compare (IDs differ)
        often = (self._often_key(key) for key in self._key.values())
        self._often = sorted(key for key in often if key is not None)

    def _reorder(self, entries: set[EntryId]) -> None:
        key, keys, ids, often = self._key, self._keys, self._ids, self._often
        whole = len(entries) >= SORT_FROM
        for entry_id in entries:
            old, new = key.get(entry_id), self._order_key(entry_id)
            if old == new:
                continue
            if new is None:
                del key[entry_id]
            else:
                key[entry_id] = new
            if whole:
                continue
            if old is not None:
                at = bisect_left(keys, old)
                del keys[at], ids[at]
            if new is not None:
                at = bisect_left(keys, new)
                keys.insert(at, new)
                ids.insert(at, entry_id)
            was, now = self._often_key(old), self._often_key(new)
            if was != now:
                if was is not None:
                    del often[bisect_left(often, was)]
                if now is not None:
                    insort(often, now)
        if whole:
            self._sort()

    def _order(self) -> list[EntryId]:
        self._ensure_order()
        return self._ids

    # -- recency sort keys ------------------------------------------------------------

    def _recent_key(self, entry_id: EntryId) -> RecentKey:
        saved = self._saved.get(entry_id)
        exp = self._exposures.get(entry_id)
        facts = self._fact.get(entry_id)
        own = self._statuses.get(facts.entry_id if facts is not None else entry_id)
        best = 0.0
        if saved is not None and saved.saved_at > _EPOCH:
            best = saved.saved_at.timestamp()
        if exp is not None and exp.last_heard is not None:
            heard_ts = (exp.last_heard.toordinal() - _UNIX_EPOCH_ORDINAL) * 86400.0
            best = max(best, heard_ts)
        if (
            own is not None
            and own.is_learners_own
            and own.at is not None
            and own.at > _EPOCH
        ):
            best = max(best, own.at.timestamp())
        return (-best, -(exp.heard if exp is not None else 0))

    def _ensure_recent(self) -> None:
        if self._recent_built:
            return
        self._statuses_now()
        recent: dict[EntryId, RecentKey] = {}
        saved_map = self._saved
        exp_map = self._exposures
        statuses_map = self._statuses
        fact_map = self._fact
        unix_ord = _UNIX_EPOCH_ORDINAL
        epoch = _EPOCH
        for entry_id in self._status:
            best = 0.0
            saved = saved_map.get(entry_id)
            if saved is not None and saved.saved_at > epoch:
                best = saved.saved_at.timestamp()
            exp = exp_map.get(entry_id)
            if exp is not None and exp.last_heard is not None:
                heard_ts = (exp.last_heard.toordinal() - unix_ord) * 86400.0
                best = max(best, heard_ts)
            facts = fact_map.get(entry_id)
            own = statuses_map.get(facts.entry_id if facts is not None else entry_id)
            if (
                own is not None
                and own.is_learners_own
                and own.at is not None
                and own.at > epoch
            ):
                best = max(best, own.at.timestamp())
            recent[entry_id] = (-best, -(exp.heard if exp is not None else 0))
        self._recent = recent
        self._recent_built = True

    def _update_recent(self, entries: Iterable[EntryId]) -> None:
        recent = self._recent
        for entry_id in entries:
            if self._member(entry_id):
                recent[entry_id] = self._recent_key(entry_id)
            else:
                recent.pop(entry_id, None)

    # -- the statuses -----------------------------------------------------------------

    def _status_from(
        self,
        entry_id: EntryId,
        facts: EntryFacts | None,
        statuses: Mapping[EntryId, StatusRecord],
    ) -> WordStatus:
        """`Vocabulary.status_of_entry(entry_id).status`, without a record."""
        own = statuses.get(facts.entry_id if facts else entry_id)
        if own is not None:
            return own.status
        return self._estimated(facts) if facts else WordStatus.NEW

    def _statuses_now(self) -> Mapping[EntryId, WordStatus]:
        if not self._statused:
            self._fact, self._status, self._met, self._aliases = {}, {}, {}, {}
            self._tally = Tally()
            members = dict.fromkeys(self._exposures)  # heard first: as counted
            members.update(dict.fromkeys(self._statuses))
            members.update(dict.fromkeys(self._saved))
            self._statused = True
            self._restatus(members)
        return self._status

    def _restatus(self, entries: Iterable[EntryId]) -> None:
        facts_of, statuses = self._facts, self._statuses
        fact, status, met, aliases = self._fact, self._status, self._met, self._aliases
        tally = self._tally
        for entry_id in entries:
            if not self._member(entry_id):
                gone = fact.pop(entry_id, None)
                if gone is not None and gone.entry_id != entry_id:
                    aliases.get(gone.entry_id, set()).discard(entry_id)
                status.pop(entry_id, None)
                if (left := met.pop(entry_id, None)) is not None:
                    tally.remove(left)
                continue
            if entry_id in fact:
                facts = fact[entry_id]
            else:
                facts = fact[entry_id] = facts_of(entry_id)
                if facts is not None and facts.entry_id != entry_id:
                    aliases.setdefault(facts.entry_id, set()).add(entry_id)
            # `status`, without a record each
            now = status[entry_id] = self._status_from(entry_id, facts, statuses)
            count = self._exposures.get(entry_id)
            if (
                count is not None
                and count.heard > 0
                and facts is not None
                and not facts.is_name
            ):
                word: MetWord | None = (facts, now)
            else:
                word = None
            if (was := met.pop(entry_id, None)) is not None:
                tally.remove(was)
            if word is not None:
                met[entry_id] = word
                tally.add(word)
