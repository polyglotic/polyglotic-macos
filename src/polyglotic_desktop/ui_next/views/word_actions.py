"""Resolve spoken words for one learning session. The vocabulary owns every write."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from polyglotic_desktop.core.learning.languages import learned_code
from polyglotic_desktop.core.learning.statuses import StatusRecord
from polyglotic_desktop.core.lexicon.dictionary import Dictionary
from polyglotic_desktop.core.lexicon.english import inside_sentence, names_first
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.core.shared import EntryFacts, EntryId, WordInLine, WordStatus
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner

type Said = tuple[tuple[int, int, str], ...]
type Receipt = Callable[[str], None]


@runtime_checkable
class _Commands(Protocol):
    @property
    def undo_token(self) -> object | None: ...

    def mark_statuses(
        self, entry_ids: tuple[EntryId, ...], status: WordStatus, done: Receipt
    ) -> bool: ...

    def undo_statuses(self, token: object, done: Receipt) -> bool: ...


@dataclass(frozen=True)
class WordRange:
    """Full source offsets and the same spoken context used for learning marks."""

    line: Line
    row: int
    start: int
    end: int
    said: Said = ()


def _original(line: Line, index: int) -> CaptionRow | None:
    """Return a settled, verbatim original or translation row eligible for marking."""
    model = line.model
    if (
        line.live
        or line.provisional
        or model is None
        or model.live
        or model.source != line.source
        or model.caption_id != line.caption_id
        or not 0 <= index < len(line.rows)
    ):
        return None
    row = line.rows[index]
    if (
        row.established is not None
        or not row.language
        or not 0 <= row.clause < len(model.clauses)
    ):
        return None
    clause = model.clauses[row.clause]
    if not clause.settled:
        return None
    if row.kind is RowKind.ORIGINAL:
        return (
            row
            if row.language == model.language and row.text == clause.original
            else None
        )
    if row.kind is RowKind.TRANSLATION:
        return (
            row
            if clause.language is not None
            and row.language == clause.language
            and row.text == (clause.translation or "")
            else None
        )
    return None


@dataclass(frozen=True)
class _Owner:
    language: str
    tools: Learner
    commands: _Commands
    dictionary: Dictionary
    generation: int

    def matches(self, other: "_Owner | None") -> bool:
        return (
            other is not None
            and self.language == other.language
            and self.tools is other.tools
            and self.commands is other.commands
            and self.dictionary is other.dictionary
            and self.generation == other.generation
        )


@dataclass(frozen=True)
class Selection:
    ranges: tuple[WordRange, ...]
    owner: _Owner
    facts: tuple[EntryFacts, ...]
    versions: tuple[StatusRecord, ...]

    @property
    def count(self) -> int:
        return len(self.facts)


class WordActions:
    """Share one instance across the session's explicitly enabled viewers.

    The injector must attest to an open, exclusive background status owner,
    UI-thread receipts and memory-only splits, lookups and facts. Withdraw
    readiness before drain and discard the session on account change.
    """

    def __init__(
        self, learner: Learner, *, prepared: Callable[[Learner], bool]
    ) -> None:
        self.learner = learner
        self._prepared = prepared
        self._pending = False
        self._blocked = False
        self._last: tuple[_Owner, object] | None = None

    def _owner(self, language: str | None) -> _Owner | None:
        if not language or self._pending or self._blocked:
            return None
        tools = self.learner.of(language)
        code = learned_code(language)
        if (
            not self._prepared(tools)
            or not self.learner.ready
            or not tools.ready
            or not tools.dictionary.ready
            or not tools.learns(language)
            or self.learner.is_basic(language)
            or not tools.has_dictionary(language)
            or tools.dictionary_problem is not None
            or learned_code(tools.dictionary.language) != code
            or self.learner.knowledge_of(language) is not tools.vocabulary.knowledge
            or not isinstance(tools.vocabulary, _Commands)
        ):
            return None
        return _Owner(
            code, tools, tools.vocabulary, tools.dictionary, tools.dictionary.generation
        )

    def _agrees(
        self, owner: _Owner, row: CaptionRow, word: WordInLine, fallbacks: Sequence[str]
    ) -> bool:
        text, language = row.text, row.language
        if self.learner.word_at(text, word.start, language) != (word.start, word.end):
            return False
        surface = text[word.start : word.end]
        found = self.learner.found_in(surface, language, fallbacks)
        chosen = (
            found
            if found is not None
            else self.learner.word_language(surface, language)
        )
        if (
            not chosen
            or learned_code(chosen) != owner.language
            or self.learner.of(chosen) is not owner.tools
        ):
            return False
        entries = owner.tools.lookup(surface)
        if inside_sentence(text, word.start):
            entries = names_first(entries, surface)
        return bool(entries and entries[0].entry_id == word.entry.entry_id)

    def selection(
        self, ranges: tuple[WordRange, ...], fallbacks: Sequence[str] = ()
    ) -> Selection | None:
        owner = None
        facts: dict[EntryId, EntryFacts] = {}
        for part in ranges:
            row = _original(part.line, part.row)
            if row is None or not 0 <= part.start < part.end <= len(row.text):
                return None
            current = self._owner(row.language)
            if current is None or (owner is not None and not owner.matches(current)):
                return None
            owner = current
            cursor = part.start
            for word in owner.tools.words_in(row.text, said=part.said):
                if word.end <= part.start or word.start >= part.end:
                    continue
                if (
                    not cursor <= word.start < word.end <= part.end
                    or row.text[cursor : word.start].strip()
                    or not self._agrees(owner, row, word, fallbacks)
                ):
                    return None
                facts[word.entry.entry_id] = word.entry
                cursor = word.end
            if row.text[cursor : part.end].strip():
                return None
        if owner is None or not facts:
            return None
        versions = tuple(owner.tools.vocabulary.status(f) for f in facts.values())
        return Selection(ranges, owner, tuple(facts.values()), versions)

    def mark(
        self,
        target: Selection,
        ranges: tuple[WordRange, ...],
        status: WordStatus,
        fallbacks: Sequence[str] = (),
    ) -> bool:
        """Revalidate a delayed choice even if the same lemma still resolves."""
        if target.ranges != ranges:
            return False
        current = self.selection(ranges, fallbacks)
        if (
            current is None
            or not target.owner.matches(current.owner)
            or target.facts != current.facts
            or target.versions != current.versions
        ):
            return False
        return self._mark(current, status)

    def toggle(
        self,
        line: Line,
        row: int,
        index: int,
        said: Said = (),
        fallbacks: Sequence[str] = (),
    ) -> bool:
        original = _original(line, row)
        if original is None or self._owner(original.language) is None:
            return False
        if not 0 <= index < len(original.text) or original.text[index].isspace():
            return False
        span = self.learner.word_at(original.text, index, original.language)
        if span is None or not span[0] <= index < span[1]:
            return False
        target = self.selection((WordRange(line, row, *span, said),), fallbacks)
        if target is None or target.count != 1:
            return False
        if target.versions[0].status is WordStatus.IGNORED:
            return False
        known = target.owner.tools.vocabulary.knowledge.known(target.facts[0]).known
        return self._mark(target, WordStatus.NEW if known else WordStatus.KNOWN)

    def _mark(self, target: Selection, status: WordStatus) -> bool:
        if status not in (WordStatus.KNOWN, WordStatus.NEW):
            return False
        owner = target.owner
        ids = tuple(f.entry_id for f in target.facts)
        return self._submit(
            owner, lambda done: owner.commands.mark_statuses(ids, status, done)
        )

    def undo(self) -> bool:
        if self._last is None or self._pending:
            return False
        owner, token = self._last
        if (
            not owner.matches(self._owner(owner.language))
            or owner.commands.undo_token is not token
        ):
            self._last = None
            return False
        return self._submit(
            owner, lambda done: owner.commands.undo_statuses(token, done)
        )

    def _submit(self, owner: _Owner, submit: Callable[[Receipt], bool]) -> bool:
        def received(result: str) -> None:
            self._pending = False
            if result == "committed":
                token = owner.commands.undo_token
                self._last = (owner, token) if token is not None else None
            elif result != "failed":
                # Only a confirmed rollback leaves this session safe to retry.
                self._blocked = True
                self._last = None

        self._pending = True
        try:
            if submit(received):
                return True
        except (RuntimeError, ValueError):
            # The owner can seal admission or reject a changed dictionary.
            pass
        self._pending = False
        return False
