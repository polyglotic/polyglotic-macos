"""Caption updates into one listening session record."""

from collections import deque
from collections.abc import Sequence
from typing import Protocol

from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.shared import WordInLine
from polyglotic_desktop.perf import trace

UNCOUNTED_MOST = 1000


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
        self.pending: deque[tuple[CaptionUpdate, bool]] = deque(maxlen=UNCOUNTED_MOST)
        self._draining = False

    def apply(self, update: CaptionUpdate) -> bool:
        version = self.history.version
        applied = self.history.apply(update) is not None
        if update.times is not None:
            trace.tracer().mark(update.times.seq, "applied")
        if (tools := self.tools) is not None:
            if tools.ready and not self._draining:
                self._count(update, applied, tools)
            else:
                self.pending.append((update, applied))
        return self.history.version != version

    def count_waiting(self) -> None:
        if (tools := self.tools) is None:
            return
        waiting, self.pending = self.pending, deque(maxlen=UNCOUNTED_MOST)
        self._draining = True
        try:
            for update, applied in waiting:
                self._count(update, applied, tools)
        finally:
            self._draining = False

    def _count(self, update: CaptionUpdate, applied: bool, tools: CaptionTools) -> None:
        cid = update.caption_id
        if update.kind is CaptionKind.WITHDRAWN:
            for each in tools.every:
                each.vocabulary.caption_withdrawn(cid)
        elif update.kind is CaptionKind.FINISHED and applied:
            ours = tools.of(update.language)
            heard = ours.learns(update.language)
            for each in tools.every:
                for gone in update.replaces:
                    if gone != cid:
                        each.vocabulary.caption_withdrawn(gone)
                if each is not ours or not heard:
                    each.vocabulary.caption_withdrawn(cid)
            if heard:
                words, forms = _words_said(ours, update.clauses)
                by_you = self.history.is_yours(update.source_id)
                ours.vocabulary.caption_finished(
                    cid, words, by_you, update.source_id, forms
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
    """A caption's dictionary words, clause by clause, and each as it was
    said (our curriculum's look-alikes, polyglotic-hq 491). A word its
    translation writes by its sound is a name (496)."""
    words: list[WordInLine] = []
    forms: list[str] = []
    for clause in clauses:
        found = tools.words_in(clause.original, said=_said(clause))
        words += found
        forms += [clause.original[w.start : w.end] for w in found]
    return words, forms
