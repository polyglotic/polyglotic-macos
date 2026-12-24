"""Project accepted parent changes into ordered, immutable clause blocks.

Only parent IDs go back to history. Child keys locate slots in one view,
while handles identify occurrences across views of the same session.
"""

from __future__ import annotations

from collections import OrderedDict, deque
from collections.abc import Iterator
from dataclasses import dataclass, replace
from math import isfinite
from types import MappingProxyType

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.clause_id import (
    CLAUSE_PREFIX,
)
from polyglotic_desktop.core.listening.established import clause_offsets
from polyglotic_desktop.core.listening.history import Caption, CaptionHistory, Change
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId

_RADIX = 1 << 63  # Larger than every possible tuple index on 64-bit Python.
_METADATA_REMEMBERED = 300  # Matches history's bounded tombstone window.


@dataclass(frozen=True, slots=True)
class Occurrence:
    anchor: CaptionId
    generation: int
    members: tuple[CaptionId, ...]
    speech: tuple[float, float] | None

    def handle(self, source: SourceId, ordinal: int) -> CaptionId:
        raw = self.anchor
        if (
            not self.generation
            and not ordinal
            and raw
            and not raw.isdecimal()
            and not raw.startswith(("card:", CLAUSE_PREFIX))
        ):
            return raw
        fields = (source, raw, str(self.generation), str(ordinal))
        return CaptionId(
            CLAUSE_PREFIX + "".join(f"{len(part)}:{part}" for part in fields)
        )


@dataclass(frozen=True, slots=True)
class ClauseBlock:
    parent: Caption
    occurrence: Occurrence
    children: tuple[Caption, ...]
    revision: int
    """History version where this answer originated, shared across its views."""

    def reconcile(self, slots: dict[int, Caption], retired: list[int]) -> ClauseBlock:
        """Keep identical children. Only the leader inherits disappearing keys."""
        if not slots and not retired:
            return self
        own = self.parent.key in self.parent.replaces
        children = []
        for i, child in enumerate(self.children):
            prior = slots.get(child.key)
            replaced: tuple[int, ...] = (child.key,) if own and prior else ()
            if not i:
                replaced += tuple(retired)
            if replaced:
                child = replace(child, replaces=replaced)
            children.append(prior if prior is not None and prior == child else child)
        return replace(self, children=tuple(children))


@dataclass(frozen=True, slots=True)
class ClauseDelta:
    """A missing block never requests a write. Retirements include evictions."""

    block: ClauseBlock | None = None
    retired: tuple[int, ...] = ()
    successors: tuple[int, ...] = ()
    restored: tuple[ClauseBlock, ...] = ()
    reused: bool = False
    applied: bool = False
    """History accepted a parent, even when replay needs no new block."""
    repeat: ClauseBlock | None = None
    """An unchanged finish for views that missed it. It needs no write or count."""


def _valid_words(clause: Clause) -> bool:
    """Untimed punctuation is fine. Never infer a cut for a missing word."""
    end = 0
    last = 0.0
    for word in clause.words:
        a, b = word.original
        if not (
            end <= a < b <= len(clause.original)
            and last <= word.start < word.end
            and isfinite(word.end)
            and not any(c.isalnum() for c in clause.original[end:a])
        ):
            return False
        end, last = b, word.start
    return not any(c.isalnum() for c in clause.original[end:])


def _freeze(settled: tuple[Clause, ...], update: CaptionUpdate) -> tuple[Clause, ...]:
    """Settling can retain an older clause, even one with obsolete timings."""
    clauses = []
    aligned = True
    for i, clause in enumerate(settled):
        raw = update.clauses[i] if i < len(update.clauses) else None
        if raw is None or raw.original != clause.original:
            aligned = False
        clauses.append(
            replace(
                clause,
                words=raw.words
                if aligned and raw and raw.words and _valid_words(raw)
                else (),
                translations=MappingProxyType(dict(clause.translations)),
                links=MappingProxyType(dict(clause.links)),
                written_in=MappingProxyType(dict(clause.written_in)),
            )
        )
    return tuple(clauses)


def _children(parent: Caption, occurrence: Occurrence) -> Iterator[Caption]:
    base = 1 + (parent.key - 1) * _RADIX
    offsets = clause_offsets(parent.clauses, parent.established, parent.corrected)
    kept = [
        (i, clause, established, fixed)
        for i, (clause, established, fixed) in enumerate(offsets)
        if clause.original or any(clause.translations.values())
    ]
    last = len(kept) - 1
    for pos, (i, clause, established, fixed) in enumerate(kept):
        yield replace(
            parent,
            key=base + i,
            caption_id=occurrence.handle(parent.source_id, i),
            clauses=(clause,),
            established=established,
            corrected=fixed,
            replaces=(),
            live_tail=pos == last,
        )


def _same_answer(a: Caption, b: Caption | CaptionUpdate) -> bool:
    """Content shared by a finished caption and a cached continuation answer."""
    return (
        a.clauses == b.clauses
        and a.language == b.language
        and a.languages_heard == b.languages_heard
        and a.respoken == b.respoken
    )


class _Visible:
    """Find adjacent visible parent keys across arbitrarily many hidden drafts.

    Each bit names one key in a group of 64. Index nonempty groups the same
    way, so a lookup touches only one group on either side at each level.
    The groups are sparse and vanish with their last visible member.
    """

    def __init__(self) -> None:
        self._bits: dict[int, int] = {}
        self._groups: _Visible | None = None

    def mark(self, key: int, visible: bool) -> None:
        group, offset = divmod(key, 64)
        old = self._bits.get(group, 0)
        bit = 1 << offset
        new = old | bit if visible else old & ~bit
        if new:
            self._bits[group] = new
        else:
            self._bits.pop(group, None)
        if bool(old) == bool(new):
            return
        if group and self._groups is None:
            self._groups = _Visible()
            if 0 in self._bits:
                self._groups.mark(0, True)
        if self._groups:
            self._groups.mark(group, visible)

    def neighbor(self, key: int, previous: bool) -> int | None:
        group, offset = divmod(key, 64)
        mask = self._bits.get(group, 0)
        mask &= (1 << offset) - 1 if previous else ~((1 << (offset + 1)) - 1)
        if not mask:
            other = self._groups.neighbor(group, previous) if self._groups else None
            if other is None:
                return None
            group, mask = other, self._bits[other]
        edge = mask if previous else mask & -mask
        return group * 64 + edge.bit_length() - 1


class ClauseProjection:
    """One per parent history. The session supplies identity to local views."""

    def __init__(self, history: CaptionHistory) -> None:
        self.history = history
        self.blocks: OrderedDict[int, ClauseBlock] = OrderedDict()
        self._earlier: deque[tuple[Occurrence, int]] = deque(
            maxlen=history.earlier.maxlen
        )
        self._generations: OrderedDict[CaptionId, int] = OrderedDict()
        self._sources: OrderedDict[CaptionId, SourceId] = OrderedDict()
        self._first: dict[int, ClauseBlock] = {}
        self._visible = _Visible()

    def parent_of(self, key: int) -> Caption | None:
        """Resolve a split child key back to its parent caption, if still active."""
        parent_key = (key - 1) // _RADIX + 1
        block = self.blocks.get(parent_key)
        return block.parent if block is not None else None

    def _prune_caches(self) -> None:
        """Bound inactive source and generation entries without losing active IDs."""
        if (
            len(self._sources) <= _METADATA_REMEMBERED
            and len(self._generations) <= _METADATA_REMEMBERED
        ):
            return
        active_ids: set[CaptionId] = set()
        active_anchors: set[CaptionId] = set()
        for block in (*self.blocks.values(), *self._first.values()):
            active_ids.add(block.parent.caption_id)
            active_anchors.add(block.occurrence.anchor)
            active_ids.add(block.occurrence.anchor)
            active_ids.update(block.occurrence.members)
        for occurrence, _ in self._earlier:
            active_anchors.add(occurrence.anchor)
            active_ids.add(occurrence.anchor)
            active_ids.update(occurrence.members)
        for cache, active in (
            (self._sources, active_ids),
            (self._generations, active_anchors),
        ):
            excess = len(cache) - len(active) - _METADATA_REMEMBERED
            if excess <= 0:
                continue
            for cid in list(cache):
                if excess <= 0:
                    break
                if cid not in active:
                    del cache[cid]
                    excess -= 1

    def visible(self, block: ClauseBlock) -> bool:
        return bool(block.children)

    def neighbor(self, key: int, *, previous: bool = False) -> ClauseBlock | None:
        neighbor = self._visible.neighbor(key, previous)
        return self.blocks[neighbor] if neighbor is not None else None

    def earlier(self) -> Iterator[Caption]:
        for parent, (occurrence, _) in zip(
            self.history.earlier, self._earlier, strict=True
        ):
            yield from _children(parent, occurrence)

    def replacement(self, key: int, delta: ClauseDelta) -> int | None:
        """Nearest ordinal in the survivor, then the next or last visible line."""
        parent, ordinal = divmod(key - 1, _RADIX)
        block = delta.block
        if (
            block
            and self.visible(block)
            and block.parent.key in self.blocks
            and (parent + 1 == block.parent.key or parent + 1 in block.parent.replaces)
        ):
            return min(
                block.children, key=lambda c: abs((c.key - 1) % _RADIX - ordinal)
            ).key
        if following := self.neighbor(parent + 1):
            return following.children[0].key
        last = self.neighbor(parent + 1, previous=True)
        return last.children[-1].key if last else None

    def _insert(self, block: ClauseBlock, *, front: bool = False) -> None:
        key = block.parent.key
        self._visible.mark(key, self.visible(block))
        self.blocks[key] = block
        if front:
            self.blocks.move_to_end(key, last=False)

    def _remove(self, key: int) -> ClauseBlock:
        self._visible.mark(key, False)
        self._first.pop(key, None)
        return self.blocks.pop(key)

    def _occurrence(
        self, parent: Caption, update: CaptionUpdate, old: ClauseBlock | None
    ) -> Occurrence:
        cid = parent.caption_id
        members: dict[CaptionId, None] = {}
        if update.continues is not None:
            members[update.continues] = None
        for key in parent.replaces or (parent.key,):
            if prior := self.blocks.get(key):
                members.update(dict.fromkeys(prior.occurrence.members))
        if not parent.live:
            members.update(dict.fromkeys(update.replaces))
        member = update.display_member
        if member is not None and member not in update.replaces:
            members.pop(member, None)
        members[cid] = None
        times = update.times
        speech = None
        if (
            times
            and 0 <= times.speech_start < times.speech_end
            and isfinite(times.speech_end)
        ):
            speech = times.speech_start, times.speech_end
        anchor = old.occurrence.anchor if old else cid
        generation = (
            old.occurrence.generation if old else self._generations.get(anchor, -1) + 1
        )
        return Occurrence(anchor, generation, tuple(members), speech)

    def _block(
        self,
        parent: Caption,
        update: CaptionUpdate,
        canonical: ClauseBlock | None,
        revision: int,
    ) -> ClauseBlock | None:
        key = parent.key
        old = self.blocks.get(key)
        occurrence = (
            canonical.occurrence if canonical else self._occurrence(parent, update, old)
        )
        if old and occurrence == old.occurrence:
            if (
                not parent.live
                and not old.parent.live
                and parent.by_you == old.parent.by_you
                and _same_answer(parent, old.parent)
            ):
                return None
            occurrence = old.occurrence
        if not canonical and old and not old.parent.live:
            occurrence = replace(
                occurrence, generation=self._generations[occurrence.anchor] + 1
            )
        self._generations[occurrence.anchor] = max(
            occurrence.generation, self._generations.get(occurrence.anchor, -1)
        )
        self._generations.move_to_end(occurrence.anchor)
        if canonical and not parent.live:
            # Only placement and wall times are local. Never settle or split again.
            shift = (key - canonical.parent.key) * _RADIX
            children = tuple(
                replace(
                    c,
                    key=c.key + shift,
                    started_at=parent.started_at,
                    updated_at=parent.updated_at,
                    by_you=parent.by_you,
                    replaces=(),
                )
                for c in canonical.children
            )
        else:
            children = tuple(_children(parent, occurrence))
        return ClauseBlock(parent, occurrence, children, revision)

    def apply(
        self, update: CaptionUpdate, accepted: ClauseDelta | None = None
    ) -> ClauseDelta:
        cid, member = update.caption_id, update.display_member
        withdrawal = update.kind is CaptionKind.WITHDRAWN
        canonical = (accepted.block or accepted.repeat) if accepted else None
        if accepted and not canonical and not withdrawal:
            return ClauseDelta()
        if canonical and (
            canonical.parent.caption_id != cid
            or canonical.parent.source_id != update.source_id
            or canonical.parent.live != (update.kind is CaptionKind.LIVE)
            or withdrawal
        ):
            return ClauseDelta()
        replaced = update.replaces if update.kind is CaptionKind.FINISHED else ()
        source = update.source_id
        ids = tuple(
            i for i in (cid, member, update.continues, *replaced) if i is not None
        )
        if any(self._sources.get(i, source) != source for i in ids):
            return ClauseDelta()
        repeat = accepted.repeat if accepted else None
        current = self.history.caption(cid) if member is not None or repeat else None
        if repeat and current and self.blocks[current.key].revision >= repeat.revision:
            # This view already has the answer or received a newer one reentrantly.
            return ClauseDelta()
        first = self._first.get(current.key) if current else None
        if (
            not canonical
            and first
            and member not in update.replaces
            and update.times is None
            and _same_answer(first.parent, update)
        ):
            canonical = first
        finish = canonical.parent if canonical and not canonical.parent.live else None
        change = self.history.apply_change(update, finished=finish, freeze=_freeze)
        if not (parent := change.caption):
            return self._change(change)
        for raw in ids:
            self._sources[raw] = source
            self._sources.move_to_end(raw)
        if member is not None:
            # A draft of the later audio can occupy the earliest slot. Cache
            # the first answer by its raw ID before either block is removed.
            if (
                member in replaced
                and current
                and (prior := self.blocks.get(current.key))
            ):
                self._first[parent.key] = first or prior
            else:
                self._first.pop(parent.key, None)
        revision = (
            canonical.revision if accepted and canonical else self.history.version
        )
        block = self._block(parent, update, canonical, revision)
        return self._change(
            change,
            block,
            reused=accepted.reused
            if accepted
            else canonical is not None and canonical is first,
        )

    def set_limits(self, keep: int) -> ClauseDelta:
        return self._change(self.history.set_limits(keep))

    def drop_drafts(self, source: SourceId) -> ClauseDelta:
        return self._change(self.history.drop_drafts(source))

    def _change(
        self, change: Change, block: ClauseBlock | None = None, *, reused: bool = False
    ) -> ClauseDelta:
        # Capture the unchanged answer before this change can evict it.
        placed = change.caption
        repeat = self.blocks[placed.key] if placed and block is None else None
        retired: list[int] = []
        relabel_after: set[int] = set()
        restored = []
        if change.restored:
            relabel_after.add(change.restored[0].key)
        for parent in change.restored:
            identity, revision = self._earlier.pop()
            children = tuple(_children(parent, identity))
            taken = ClauseBlock(parent, identity, children, revision)
            self._insert(taken, front=True)
            restored.append(taken)
        slots: dict[int, Caption] = {}
        if block:
            key = block.parent.key
            old = self.blocks.get(key)
            if old and self.visible(old):
                slots = {c.key: c for c in old.children}
                kept = {c.key for c in block.children}
                retired.extend(k for k in slots if k not in kept)
            if self.visible(block) or slots:
                relabel_after.add(key)
        for removed in change.removed:
            gone = self._remove(removed)
            if self.visible(gone):
                relabel_after.add(removed)
                retired.extend(c.key for c in gone.children)
        if block:
            block = block.reconcile(slots, retired)
            self._insert(block)
        for _ in range(change.dropped_front):
            gone = self._remove(next(iter(self.blocks)))
            if not gone.parent.live:
                self._earlier.append((gone.occurrence, gone.revision))
            if self.visible(gone):
                retired.extend(c.key for c in gone.children)
                relabel_after.add(0)
        following = dict.fromkeys(
            n.parent.key for key in relabel_after if (n := self.neighbor(key))
        )
        if block:
            following.pop(block.parent.key, None)
        self._prune_caches()
        return ClauseDelta(
            block,
            tuple(retired),
            tuple(following),
            tuple(restored),
            reused,
            applied=placed is not None,
            repeat=repeat,
        )
