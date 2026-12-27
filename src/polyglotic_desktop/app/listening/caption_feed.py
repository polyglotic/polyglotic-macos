"""Caption updates into one listening session record."""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypedDict

from polyglotic_desktop.core.learning.saved_words import SavedWordMatcher
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordInLine
from polyglotic_desktop.perf import trace

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.clause_projection import ClauseDelta

UNCOUNTED_MOST = 1000
SOURCE_CAPTIONS_KEPT = 500
SOURCE_OVERFLOW_KEPT = 4096


class _CountOptions(TypedDict, total=False):
    delivery: object


@dataclass(frozen=True, slots=True)
class CaptionWordSplit:
    """Already-split words of one finished caption and its language's immutable
    saved-word matcher, carried to History's worker so matching runs there."""

    clauses: tuple[tuple[str, tuple[WordInLine, ...]], ...]
    matcher: SavedWordMatcher

    def saved_word_ids(self) -> tuple[EntryId, ...]:
        """Saved entry IDs in these clauses, deduplicated. Call on History's worker."""
        if not self.matcher.has_words:
            return ()
        found: dict[EntryId, None] = {}
        for text, words in self.clauses:
            for span in self.matcher.spans(text, words):
                found[span.entry_id] = None
        return tuple(found)


@dataclass(frozen=True, slots=True)
class CaptionDelivery:
    delta: ClauseDelta
    words: CaptionWordSplit | None


class CaptionTools(Protocol):
    """Learning surface used by `CaptionSessionRecord` to count finished captions."""

    vocabulary: Vocabulary

    @property
    def ready(self) -> bool: ...
    @property
    def every(self) -> Sequence[CaptionTools]: ...
    def of(self, language: str | None) -> CaptionTools: ...
    def learns(self, caption_language: str | None) -> bool: ...
    def words_in(
        self, line: str, *, said: Sequence[tuple[int, int, str]] = ()
    ) -> list[WordInLine]: ...


class CaptionSessionRecord:
    """The captions and learning effects owned by one listening session.

    History is the single caption truth. Finished captions count only in their
    learned language because dictionaries recognise other languages too; joins
    and withdrawals undo effects, while ``your_sources`` identifies mic/by-you.
    At most :data:`UNCOUNTED_MOST` updates wait (minutes from two sources), with
    oldest dropped to bound a failed read. A ready drain detaches its batch first,
    so updates from exposure callbacks belong to the next batch.
    """

    def __init__(
        self,
        history: CaptionHistory,
        tools: CaptionTools | None,
        *,
        split_clauses: bool = False,
    ) -> None:
        self.history, self.tools = history, tools
        self._projection = None
        if split_clauses:
            from polyglotic_desktop.core.listening import clause_projection

            self._projection = clause_projection.ClauseProjection(history)
        self._deliveries: list[tuple[CaptionUpdate, CaptionDelivery]] = []
        self._session_words: dict[Vocabulary, set[EntryId]] = {}
        self._source_captions: dict[
            SourceId, OrderedDict[CaptionId, tuple[Vocabulary, tuple[EntryFacts, ...]]]
        ] = {}
        self._source_overflow: dict[
            SourceId, dict[Vocabulary, dict[EntryId, EntryFacts]]
        ] = {}
        self.pending: deque[tuple[CaptionUpdate, bool, bool]] = deque(
            maxlen=UNCOUNTED_MOST
        )
        self._draining = False
        self.learning_lost = False
        self.listening_category: Callable[[SourceId], str | None] | None = None
        self._last_split: tuple[CaptionUpdate, CaptionWordSplit] | None = None
        self.on_delayed_words: (
            Callable[[CaptionUpdate, CaptionWordSplit], None] | None
        ) = None

    def words_for(self, update: CaptionUpdate) -> CaptionWordSplit | None:
        """The already-split words for the caption update just applied, if any."""
        if self._projection:
            delivery = self.delivery_for(update)
            return delivery.words if delivery else None
        if self._last_split is not None and self._last_split[0] is update:
            return self._last_split[1]
        return None

    def delivery_for(self, update: CaptionUpdate) -> CaptionDelivery | None:
        """Only available during this update's synchronous feed emission."""
        return next((d for u, d in reversed(self._deliveries) if u is update), None)

    def clear_last_split(self) -> None:
        if self._deliveries:
            self._deliveries.pop()
        self._last_split = None

    def apply(self, update: CaptionUpdate) -> bool:
        if not (owners := self.owners):
            return self._apply(update, delivery=None)
        with self._reserve(owners) as token:
            return self._apply(update, delivery=token)

    @property
    def owners(self) -> tuple[Vocabulary, ...]:
        if self.tools is None:
            return ()
        return tuple(
            each.vocabulary
            for each in self.tools.every
            if each.vocabulary.has_status_owner is True
        )

    @contextmanager
    def _reserve(self, owners: tuple[Vocabulary, ...]) -> Iterator[object | None]:
        if not owners:
            yield None
            return
        token = object()
        stack = ExitStack()
        try:
            for vocabulary in owners:
                stack.enter_context(vocabulary.caption_delivery(token))
        except BaseException:
            # Nothing has run yet. A later refusal must not seal earlier
            # languages as though they had partially written this caption.
            stack.close()
            raise
        with stack:
            yield token

    def listened(
        self, update: CaptionUpdate, *, delivery: object | None = None
    ) -> None:
        if (
            update.kind is CaptionKind.FINISHED
            and self.listening_category is not None
            and self.tools is not None
            and (ours := self.tools.of(update.language)).learns(update.language)
            and not self.history.is_yours(update.source_id)
        ):
            category = self.listening_category(update.source_id)
            if category is not None:
                if delivery is None:
                    ours.vocabulary.listened(category)
                else:
                    ours.vocabulary.listened(category, delivery=delivery)

    @contextmanager
    def delivery(
        self, received: CaptionUpdate | None = None
    ) -> Iterator[Callable[[CaptionUpdate], bool]]:
        """One raw listening interval and all its projected captions."""
        owners = self.owners
        # A terminal fault still owes the views an answer and fails drain.
        learn = not any(v.learning_failed for v in owners)
        if not learn:
            self.learning_lost = True
        with self._reserve(owners if learn else ()) as token:
            if learn and received is not None:
                self.listened(received, delivery=token)
            active = True

            def apply(update: CaptionUpdate) -> bool:
                if not active:
                    from polyglotic_desktop.core.learning.status_owner import (
                        NotAdmitted,
                    )

                    raise NotAdmitted
                return self._apply(update, delivery=token, learn=learn)

            try:
                yield apply
            finally:
                active = False

    def _apply(
        self, update: CaptionUpdate, *, delivery: object | None, learn: bool = True
    ) -> bool:
        self._last_split = None
        version = self.history.version
        delta = self._projection.apply(update) if self._projection else None
        if delta:
            self._deliveries.append((update, CaptionDelivery(delta, None)))
            applied = delta.applied
        else:
            applied = self.history.apply(update) is not None
        if update.times is not None:
            trace.tracer().mark(update.times.seq, "applied")
        if learn and (tools := self.tools) is not None:
            ready = tools.ready and not self._draining
            if ready and self.pending:
                self._count_waiting(tools, delivery)
            if delta is None or delta.repeat is None:
                if ready:
                    self._count(update, applied, tools, delivery, current=True)
                else:
                    if len(self.pending) == UNCOUNTED_MOST:
                        self.learning_lost = True
                    self.pending.append((update, applied, True))
        return self.history.version != version

    def take_new_word_count(self) -> int:
        """Close this session's count while preserving queued learning updates."""
        if self.tools is not None and self.tools.ready:
            self.count_waiting()
        self.pending = deque(
            ((update, applied, False) for update, applied, _ in self.pending),
            maxlen=UNCOUNTED_MOST,
        )
        count = sum(map(len, self._session_words.values()))
        self._session_words.clear()
        self._source_captions.clear()
        self._source_overflow.clear()
        return count

    def clear_source_words(self, source_id: SourceId) -> None:
        """Drop per-source encountered words when that source stops captioning."""
        self._source_captions.pop(source_id, None)
        self._source_overflow.pop(source_id, None)

    def unfamiliar_word_count(self, source_id: SourceId) -> int:
        """Distinct unfamiliar dictionary words heard on `source_id` in this session."""
        by_caption = self._source_captions.get(source_id)
        overflow = self._source_overflow.get(source_id)
        if not by_caption and not overflow:
            return 0
        by_vocab: dict[Vocabulary, dict[EntryId, EntryFacts]] = {}
        if overflow:
            for vocabulary, entries_map in overflow.items():
                by_vocab.setdefault(vocabulary, {}).update(entries_map)
        if by_caption:
            for vocabulary, entries in by_caption.values():
                bucket = by_vocab.setdefault(vocabulary, {})
                for entry in entries:
                    bucket.setdefault(entry.entry_id, entry)
        total = 0
        for vocabulary, unique in by_vocab.items():
            if unique:
                total += sum(
                    not state.known
                    for state in vocabulary.knowledge.each(tuple(unique.values()))
                )
        return total

    def count_waiting(self) -> None:
        if (tools := self.tools) is None or not self.pending:
            return
        with self._reserve(self.owners) as token:
            self._count_waiting(tools, token)

    def _count_waiting(self, tools: CaptionTools, delivery: object | None) -> None:
        waiting, self.pending = self.pending, deque(maxlen=UNCOUNTED_MOST)
        self._draining = True
        try:
            for update, applied, current in waiting:
                self._count(update, applied, tools, delivery, current=current)
        finally:
            self._draining = False

    def _count(
        self,
        update: CaptionUpdate,
        applied: bool,
        tools: CaptionTools,
        delivery: object | None,
        *,
        current: bool,
    ) -> None:
        session = self._session_words
        cid = update.caption_id
        options: _CountOptions = {} if delivery is None else {"delivery": delivery}
        if current and (
            update.kind is CaptionKind.WITHDRAWN
            or (update.kind is CaptionKind.FINISHED and applied)
        ):
            # Corrections can cross sources. Touch just the affected IDs in
            # each source bucket, including the replacement's previous source.
            for by_caption in self._source_captions.values():
                by_caption.pop(cid, None)
                if update.kind is CaptionKind.FINISHED:
                    for gone in update.replaces:
                        by_caption.pop(gone, None)
        if update.kind is CaptionKind.WITHDRAWN:
            for each in tools.every:
                each.vocabulary.caption_withdrawn(
                    cid,
                    session_words=session.get(each.vocabulary) if current else None,
                    **options,
                )
        elif update.kind is CaptionKind.FINISHED and applied:
            ours = tools.of(update.language)
            heard = ours.learns(update.language)
            for each in tools.every:
                vocabulary = each.vocabulary
                session_words = session.get(vocabulary) if current else None
                for gone in update.replaces:
                    if gone != cid:
                        vocabulary.caption_withdrawn(
                            gone, session_words=session_words, **options
                        )
                if each is not ours or not heard:
                    vocabulary.caption_withdrawn(
                        cid, session_words=session_words, **options
                    )
            if heard:
                if len(update.clauses) == 1:
                    words, forms = _words_said(ours, update.clauses)
                    by_clause: tuple[tuple[str, tuple[WordInLine, ...]], ...] = (
                        (update.clauses[0].original, tuple(words)),
                    )
                else:
                    words, forms = [], []
                    clauses_out: list[tuple[str, tuple[WordInLine, ...]]] = []
                    for clause in update.clauses:
                        clause_words, clause_forms = _words_said(ours, (clause,))
                        words.extend(clause_words)
                        forms.extend(clause_forms)
                        clauses_out.append((clause.original, tuple(clause_words)))
                    by_clause = tuple(clauses_out)
                split = CaptionWordSplit(by_clause, ours.vocabulary.saved_word_matcher)
                if self._draining:
                    if self.on_delayed_words is not None:
                        self.on_delayed_words(update, split)
                elif self._projection:
                    _, projected = self._deliveries[-1]
                    self._deliveries[-1] = (
                        update,
                        CaptionDelivery(projected.delta, split),
                    )
                else:
                    self._last_split = (update, split)
                by_you = self.history.is_yours(update.source_id)
                if current:
                    entries = (
                        ()
                        if by_you
                        else tuple(
                            word.entry for word in words if not word.entry.is_name
                        )
                    )
                    if entries:
                        bucket = self._source_captions.setdefault(
                            update.source_id, OrderedDict()
                        )
                        bucket.pop(cid, None)
                        bucket[cid] = (ours.vocabulary, entries)
                        while len(bucket) > SOURCE_CAPTIONS_KEPT:
                            _, (old_vocab, old_entries) = bucket.popitem(last=False)
                            overflow = self._source_overflow.setdefault(
                                update.source_id, {}
                            )
                            seen = overflow.setdefault(old_vocab, {})
                            if len(seen) < SOURCE_OVERFLOW_KEPT:
                                for entry in old_entries:
                                    if len(seen) >= SOURCE_OVERFLOW_KEPT:
                                        break
                                    seen.setdefault(entry.entry_id, entry)
                ours.vocabulary.caption_finished(
                    cid,
                    words,
                    by_you,
                    update.source_id,
                    forms,
                    session_words=session.setdefault(ours.vocabulary, set())
                    if current
                    else None,
                    **options,
                )


def _said(clause: Clause) -> list[tuple[int, int, str]]:
    """What the clause's translations say for its linked words: each
    linked word's span and the words it is linked to."""
    return [
        (*link.original, meant[link.translation[0] : link.translation[1]])
        for target, links in clause.links.items()
        if (meant := clause.translations.get(target))
        for link in links
    ]


def _words_said(
    tools: CaptionTools, clauses: Sequence[Clause]
) -> tuple[list[WordInLine], list[str]]:
    """The dictionary words in each clause. A word its translation writes
    by its sound is a name."""
    words: list[WordInLine] = []
    for clause in clauses:
        words += tools.words_in(clause.original, said=_said(clause))
    return words, []
