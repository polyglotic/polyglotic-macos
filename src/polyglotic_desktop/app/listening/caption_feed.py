"""Caption updates into one listening session record."""

from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol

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

UNCOUNTED_MOST = 1000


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


class CaptionTools(Protocol):
    """Learning surface used by `CaptionSessionRecord` to count finished captions."""

    vocabulary: Vocabulary

    @property
    def ready(self) -> bool: ...
    @property
    def every(self) -> Sequence["CaptionTools"]: ...
    def of(self, language: str | None) -> "CaptionTools": ...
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

    def __init__(self, history: CaptionHistory, tools: CaptionTools | None) -> None:
        self.history, self.tools = history, tools
        self._session_words: dict[Vocabulary, set[EntryId]] = {}
        self._source_captions: dict[
            SourceId, dict[CaptionId, tuple[Vocabulary, tuple[EntryFacts, ...]]]
        ] = {}
        self.pending: deque[tuple[CaptionUpdate, bool, bool]] = deque(
            maxlen=UNCOUNTED_MOST
        )
        self._draining = False
        self._last_split: tuple[CaptionUpdate, CaptionWordSplit] | None = None
        self.on_delayed_words: (
            Callable[[CaptionUpdate, CaptionWordSplit], None] | None
        ) = None

    def words_for(self, update: CaptionUpdate) -> CaptionWordSplit | None:
        """The already-split words for the caption update just applied, if any."""
        if self._last_split is not None and self._last_split[0] is update:
            return self._last_split[1]
        return None

    def clear_last_split(self) -> None:
        self._last_split = None

    def apply(self, update: CaptionUpdate) -> bool:
        self._last_split = None
        version = self.history.version
        applied = self.history.apply(update) is not None
        if update.times is not None:
            trace.tracer().mark(update.times.seq, "applied")
        if (tools := self.tools) is not None:
            if tools.ready and not self._draining:
                if self.pending:
                    self.count_waiting()
                self._count(update, applied, tools, current=True)
            else:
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
        return count

    def clear_source_words(self, source_id: SourceId) -> None:
        """Drop per-source encountered words when that source stops captioning."""
        self._source_captions.pop(source_id, None)

    def unfamiliar_word_count(self, source_id: SourceId) -> int:
        """Distinct unfamiliar dictionary words heard on `source_id` in this session."""
        by_caption = self._source_captions.get(source_id)
        if not by_caption:
            return 0
        by_vocab: dict[Vocabulary, dict[EntryId, EntryFacts]] = {}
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
        if (tools := self.tools) is None:
            return
        waiting, self.pending = self.pending, deque(maxlen=UNCOUNTED_MOST)
        self._draining = True
        try:
            for update, applied, current in waiting:
                self._count(update, applied, tools, current=current)
        finally:
            self._draining = False

    def _count(
        self,
        update: CaptionUpdate,
        applied: bool,
        tools: CaptionTools,
        *,
        current: bool,
    ) -> None:
        session = self._session_words
        cid = update.caption_id
        if update.kind is CaptionKind.WITHDRAWN:
            if current and (by_caption := self._source_captions.get(update.source_id)):
                by_caption.pop(cid, None)
            for each in tools.every:
                each.vocabulary.caption_withdrawn(
                    cid, session_words=session.get(each.vocabulary) if current else None
                )
        elif update.kind is CaptionKind.FINISHED and applied:
            ours = tools.of(update.language)
            heard = ours.learns(update.language)
            if current and (by_caption := self._source_captions.get(update.source_id)):
                for gone in update.replaces:
                    if gone != cid:
                        by_caption.pop(gone, None)
            for each in tools.every:
                vocabulary = each.vocabulary
                session_words = session.get(vocabulary) if current else None
                for gone in update.replaces:
                    if gone != cid:
                        vocabulary.caption_withdrawn(gone, session_words=session_words)
                if each is not ours or not heard:
                    vocabulary.caption_withdrawn(cid, session_words=session_words)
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
                        self._source_captions.setdefault(update.source_id, {})[cid] = (
                            ours.vocabulary,
                            entries,
                        )
                    elif by_caption := self._source_captions.get(update.source_id):
                        by_caption.pop(cid, None)
                ours.vocabulary.caption_finished(
                    cid,
                    words,
                    by_you,
                    update.source_id,
                    forms,
                    session_words=session.setdefault(ours.vocabulary, set())
                    if current
                    else None,
                )
            elif current and (
                by_caption := self._source_captions.get(update.source_id)
            ):
                by_caption.pop(cid, None)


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
    by its sound is a name (496). Explicit curriculum replay also keeps
    the spoken forms to recognise look-alikes (491)."""
    words: list[WordInLine] = []
    forms: list[str] = []
    replay_curriculum = tools.vocabulary.curriculum.on
    for clause in clauses:
        found = tools.words_in(clause.original, said=_said(clause))
        words += found
        if replay_curriculum:
            forms.extend(clause.original[w.start : w.end] for w in found)
    return words, forms
