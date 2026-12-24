"""Caption history: the session's captions in order, kept up to date as
caption updates arrive.

From the proof of concept's `captions.py` (`CaptionBoard`), typed, on
protocol.md's caption updates:
- a **live update** replaces its caption in place, or adds it at the end;
- a **finished caption** replaces it for good - and a **joined caption**
  (a finished update with `replaces`) also takes the place of the captions
  it replaces, in the earliest one's place;
- a **withdrawn caption** goes.

Every caption keeps a `key` for as long as it's shown - through its live
updates, its finishing and joins - so a view updates what it drew rather
than drawing it afresh. A history keeps the newest `max_captions`
captions (`MAX_HISTORY` by default). With `keep_earlier`, older finished
captions stay available as text for Copy all and Save.

**Never blank:** a translation stays until a new one arrives. If a live
update comes without a clause's translation that the previous version had
(the translation still on its way, or live translation turned off
mid-caption), the clause keeps the previous one. A finished caption keeps
it only for a clause whose original didn't change (the translation failed
this time) - otherwise what was finished is what's shown.

**Settled text** (decision 0088): what a caption has
shown for a few seconds doesn't change. An update - a live update, the
finished caption, a join - is the same speech heard again; `apply` keeps
the words the caption (and, for a join, the captions it replaces) has
shown unchanged for 3s (or the shorter time chosen: `set_settle_after`),
and its clauses above the last two, and takes
only what comes after them from the update (`core.listening.settling`).

An update that comes too late is ignored: a live update for a caption
already finished, or any update for one that was withdrawn or replaced.

**A caption whose finished caption won't come ends with what it shows**: its
finished speech failed on the server,
was given up, or was never sent. It stayed live - provisional - for good,
and never reached the transcript or Copy all. `ended` gives the finished
update that ends it, its words and translations as shown; applied like
any other, it ends it everywhere the updates go.

**Established text** (decision 0228;
`core.listening.established`): a live caption keeps how much of its start
the server says is established - the update's count, carried over to the
text as shown (its settled words kept) - and an update that changes words
shown as established says which words took their place (`corrected`), for
a quiet correction.

Holds caption text: never log it. Not thread-safe - one thread (the UI's).
"""

import itertools
from collections import OrderedDict, deque
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    WordLink,
)
from polyglotic_desktop.core.listening.clause_id import parent_caption_id
from polyglotic_desktop.core.listening.established import (
    Span,
    corrected,
    kept_established,
)
from polyglotic_desktop.core.listening.settling import (
    SETTLE_AFTER_SEC,
    SETTLE_RANGE,
    Stable,
    joint,
    settle,
    shown_text,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId

MAX_HISTORY = 300
"""Captions kept; older ones drop off the front (the proof of concept's)."""

_GONE_REMEMBERED = 300
"""Withdrawn and replaced caption ids remembered, to ignore late updates."""


@dataclass(frozen=True, slots=True)
class Caption:
    """A caption as the history holds it: its latest version.

    `key` is stable for as long as the caption is shown, through its
    updates and any join; views use it to keep what they drew. `by_you`:
    from the user's own mic. `live`: still being spoken - a live update,
    replaced later. `started_at` is when it first appeared (a join keeps
    the earlier caption's); `updated_at` when this version arrived.
    `established` counts the initial established characters across a live
    caption's original clauses. It is zero once the whole caption is final.
    `corrected` marks the words that replaced previously established text
    using the same count (`core.listening.established`). `respoken` marks
    speech the learner repeated for the source. `replaces` lists the stable
    keys of shown captions consolidated by a join (empty for non-joins)."""

    key: int
    caption_id: CaptionId
    source_id: SourceId
    by_you: bool
    live: bool
    clauses: tuple[Clause, ...]
    language: Language | None
    languages_heard: tuple[Language, ...]
    started_at: datetime
    updated_at: datetime
    established: int = 0
    corrected: tuple[Span, ...] = ()
    respoken: bool = False
    replaces: tuple[int, ...] = ()
    live_tail: bool = True
    """A singleton display copy may precede the live parent's growing end."""

    @property
    def original(self) -> str:
        """What was said: the clauses' originals joined."""
        return join_text(c.original for c in self.clauses)

    def translation(self, language: Language) -> str:
        """The caption translated into `language`, clause by clause - a
        clause with no translation into it shows its original."""
        return join_text(c.translations.get(language, c.original) for c in self.clauses)


@dataclass(frozen=True, slots=True)
class Change:
    """The small part of a history changed by one operation.

    ``caption`` is the caption placed (if any), ``removed`` are stable line
    keys removed elsewhere, and ``dropped_front`` is the number removed from
    the oldest end by the history limits.
    """

    caption: Caption | None = None
    removed: tuple[int, ...] = ()
    dropped_front: int = 0
    restored: tuple[Caption, ...] = ()


def join_text(pieces: Iterable[str]) -> str:
    """Joins text with a space - or without one next to a Chinese or
    Japanese character, which aren't space-separated (the proof of
    concept's `join_text`)."""
    out = ""
    for raw in pieces:
        piece = raw.strip()
        if not piece:
            continue
        if out and not (is_cjk(out[-1]) or is_cjk(piece[0])):
            out += " "
        out += piece
    return out


def is_cjk(char: str) -> bool:
    """A Chinese or Japanese character or punctuation mark, full-width
    forms included: no space goes beside it (`join_text`, and dictation's
    text)."""
    return (
        "\u2e80" <= char <= "\u9fff"
        or "\uf900" <= char <= "\ufaff"
        or "\uff00" <= char <= "\uffef"
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


def newest_finished(captions: Sequence[Caption]) -> Caption | None:
    """The newest finished caption - the one the "Copy the newest caption"
    hotkey copies - or None."""
    return next((c for c in reversed(captions) if not c.live), None)


def copied_text(caption: Caption) -> str:
    """A caption as it's copied: what was said, then its translation into
    each language it has one in, a line each."""
    languages = dict.fromkeys(lang for c in caption.clauses for lang in c.translations)
    lines = [caption.original, *(caption.translation(x) for x in languages)]
    return "\n".join(lines)


class CaptionHistory:
    """The session's captions in order, oldest first. `apply` takes each
    caption update; views read `captions` and `version` (bumped on every
    change, so they know when to redraw)."""

    def __init__(
        self,
        your_sources: Collection[SourceId] = (),
        clock: Callable[[], datetime] | None = None,
        max_captions: int = MAX_HISTORY,
        keep_earlier: int = 0,
    ) -> None:
        """`your_sources`: the sources that are the user's own mic - their
        captions are "by you". `max_captions`: at most this many kept;
        `keep_earlier`: how many older finished captions to keep as text
        (the oldest of those go first)."""
        self._yours = frozenset(your_sources)
        self._clock = clock if clock is not None else _utc_now
        self._max = max_captions
        self.earlier: deque[Caption] = deque(maxlen=keep_earlier)
        """Finished captions dropped off the front, oldest first, as text:
        no word links, no first version - what writing them out needs.
        Never updated again: a join, withdrawal or check this far back
        doesn't reach them - unless a raised limit takes them back
        (`set_limits`), still as text."""
        self._captions: deque[Caption] = deque()
        self._by_id: dict[CaptionId, Caption] = {}
        self._positions: dict[CaptionId, int] = {}
        self._position_offset = 0
        self._captions_cache: tuple[Caption, ...] = ()
        self._captions_changed = False
        self._keys = itertools.count(1)
        self._gone: OrderedDict[CaptionId, None] = OrderedDict()
        # how long each shown caption's words have stood, and how much
        # speech its latest version heard (seconds; None: not known)
        self._stable: dict[CaptionId, Stable] = {}
        self._heard: dict[CaptionId, float | None] = {}
        self._settle_after = SETTLE_AFTER_SEC
        self.started_at = self._clock()
        self.version = 0

    @property
    def captions(self) -> tuple[Caption, ...]:
        if self._captions_changed:
            self._captions_cache = tuple(self._captions)
            self._captions_changed = False
        return self._captions_cache

    def caption(self, caption_id: CaptionId) -> Caption | None:
        found = self._by_id.get(caption_id)
        if found is not None:
            return found
        parent = parent_caption_id(caption_id)
        return self._by_id.get(parent) if parent != caption_id else None

    def dismissed(self, caption_id: CaptionId) -> bool:
        """Whether a withdrawal or permanent audio join already retired this ID."""
        if caption_id in self._gone:
            return True
        parent = parent_caption_id(caption_id)
        return parent != caption_id and parent in self._gone

    def ended(self, caption_id: CaptionId) -> CaptionUpdate | None:
        """The update that ends `caption_id` when its finished caption won't
        come (dropped): finished, with what it shows - its words, their
        translations, its language. None if it isn't shown live: finished
        already, gone, or never shown (nothing provisional to end)."""
        caption = self.caption(caption_id)
        if caption is None or not caption.live:
            return None
        return CaptionUpdate(
            caption_id=caption.caption_id,
            source_id=caption.source_id,
            kind=CaptionKind.FINISHED,
            clauses=caption.clauses,
            language=caption.language,
            languages_heard=caption.languages_heard,
        )

    @property
    def settle_after(self) -> float:
        """How long shown words may still change, in seconds
        (`SETTLE_RANGE`; 0: settled as soon as shown)."""
        return self._settle_after

    def set_settle_after(self, seconds: float) -> None:
        """The learner's choice, kept within `SETTLE_RANGE`. It applies
        from the next update on: what an earlier update changed stays."""
        low, high = SETTLE_RANGE
        self._settle_after = min(high, max(low, seconds))

    def set_limits(self, max_captions: int) -> Change:
        """Resize the history, restoring the newest text from `earlier`
        when the new limit leaves room. The change lists restored captions
        newest first."""
        if max_captions == self._max:
            return Change()
        self._max = max_captions
        restore = min(len(self.earlier), max_captions - len(self._captions))
        if restore > 0:
            taken = tuple(self.earlier.pop() for _ in range(restore))
            # Prepending the newest first restores the original key order.
            self._captions.extendleft(taken)
            self._position_offset -= restore
            self._reindex()
            self.version += 1
            return Change(restored=taken)
        dropped = self._drop_off_the_front()
        if dropped:
            self.version += 1
        return Change(dropped_front=dropped)

    def is_yours(self, source_id: SourceId) -> bool:
        return source_id in self._yours

    def apply(self, update: CaptionUpdate) -> Caption | None:
        """Applies a caption update. Returns the caption as it now stands,
        or None if it went (withdrawn) or the update came too late."""
        return self.apply_change(update).caption

    def apply_change(
        self,
        update: CaptionUpdate,
        *,
        finished: Caption | None = None,
        freeze: Callable[[tuple[Clause, ...], CaptionUpdate], tuple[Clause, ...]]
        | None = None,
    ) -> Change:
        """Apply once. A view can take the session's already settled finish."""
        if update.caption_id in self._gone:
            return Change()
        if update.kind is CaptionKind.WITHDRAWN:
            return self._remove([update.caption_id])
        current = self.caption(update.caption_id)
        if update.kind is CaptionKind.LIVE and current is not None and not current.live:
            return Change()  # a late live update never undoes a finished caption
        live = update.kind is CaptionKind.LIVE
        now = self._clock()
        replaced = () if live else update.replaces
        positions = sorted(
            position - self._position_offset
            for caption_id in (update.caption_id, *replaced)
            if (position := self._positions.get(caption_id)) is not None
        )
        shown = [self._captions[position] for position in positions]
        heard = _speech_heard(update)
        if finished is None:
            clauses, stable = self._settled(update, shown, heard, now.timestamp())
            if current is not None:
                clauses = keep_translations(current.clauses, clauses, live)
            if freeze:
                clauses = freeze(clauses, update)
            fixed = (
                corrected(current.clauses, current.established, clauses)
                if current is not None and current.live
                else ()
            )
            respoken = update.respoken or (current is not None and current.respoken)
        else:
            clauses = finished.clauses
            fixed = finished.corrected
            respoken = finished.respoken
            stable = Stable().after("", shown_text(clauses), now.timestamp())
        established = (
            kept_established(update.clauses, update.established, clauses) if live else 0
        )
        caption = Caption(
            key=0,  # set by _place
            caption_id=update.caption_id,
            source_id=update.source_id,
            by_you=update.source_id in self._yours,
            live=live,
            clauses=clauses,
            language=update.language,
            languages_heard=update.languages_heard,
            started_at=now,
            updated_at=now,
            established=established,
            corrected=fixed,
            respoken=respoken,
            replaces=tuple(dict.fromkeys(c.key for c in shown)) if replaced else (),
        )
        if len(positions) > 1:
            # A prior caption can be named twice, but its position moves once.
            positions = list(dict.fromkeys(positions))
        placed = self._place(caption, positions)
        for caption_id in replaced:
            if caption_id != update.caption_id:
                self._forget(caption_id, permanent=caption_id != update.display_member)
        self._stable[update.caption_id] = stable
        self._heard[update.caption_id] = heard
        dropped = self._drop_off_the_front()
        self.version += 1
        # _place keeps the first of the distinct keys in display order.
        return Change(placed, placed.replaces[1:], dropped)

    def _settled(
        self,
        update: CaptionUpdate,
        shown: Sequence[Caption],
        hears: float | None,
        at: float,
    ) -> tuple[tuple[Clause, ...], Stable]:
        """`update`'s clauses with what's settled of the captions it takes
        the place of kept as shown (its own, and for a join the ones it
        replaces, in the order shown), and how long the result's words
        have stood."""
        if not shown or update.display_member is not None:
            return update.clauses, Stable().after("", shown_text(update.clauses), at)
        before: list[Clause] = []
        text = ""
        stable = Stable()
        for caption in shown:  # one caption's text after another's
            own = self._stable.get(caption.caption_id, Stable())
            spoken = shown_text(caption.clauses)
            space = joint(text, spoken)
            stable = stable.then(len(text), len(text) + len(space), own)
            text += space + spoken
            before.extend(caption.clauses)
        heard = self._heard.get(update.caption_id)
        grew = (
            hears / heard
            if len(shown) == 1 and heard and hears and hears >= heard
            else None
        )
        clauses = settle(
            before,
            update.clauses,
            stable.stood(at, self._settle_after),
            grew,
            shown_live=shown[-1].live,
        )
        return clauses, stable.after(text, shown_text(clauses), at)

    def _place(self, caption: Caption, positions: list[int]) -> Caption:
        """Puts `caption` in the earliest position it replaces, keeping
        its key and when it first appeared, or at the end if none are shown."""
        if not positions:
            placed = replace(caption, key=next(self._keys))
            self._captions.append(placed)
            self._by_id[placed.caption_id] = placed
            self._positions[placed.caption_id] = (
                self._position_offset + len(self._captions) - 1
            )
            self._captions_changed = True
            return placed
        first = self._captions[positions[0]]
        placed = replace(caption, key=first.key, started_at=first.started_at)
        if len(positions) == 1 and first.caption_id == caption.caption_id:
            self._captions[positions[0]] = placed
            self._by_id[caption.caption_id] = placed
            self._captions_changed = True
            return placed
        for i in reversed(positions[1:]):
            del self._captions[i]
        self._captions[positions[0]] = placed
        self._reindex()
        return placed

    def _drop_off_the_front(self) -> int:
        """Drop the excess captions, keeping finished ones in `earlier`."""
        cut = max(0, len(self._captions) - self._max)
        if not cut:
            return 0
        dropped = [self._captions.popleft() for _ in range(cut)]
        for caption in dropped:
            self._by_id.pop(caption.caption_id, None)
            self._positions.pop(caption.caption_id, None)
            self._stable.pop(caption.caption_id, None)
            self._heard.pop(caption.caption_id, None)
        if self.earlier.maxlen:
            self.earlier.extend(_as_text(c) for c in dropped if not c.live)
        self._position_offset += cut
        self._captions_changed = True
        return cut

    def drop_drafts(self, source: SourceId) -> Change:
        """Hide provisional speech without rejecting later updates for it."""
        ids = [c.caption_id for c in self._captions if c.live and c.source_id == source]
        return self._remove(ids, permanent=False)

    def _remove(self, ids: list[CaptionId], *, permanent: bool = True) -> Change:
        kept = [c for c in self._captions if c.caption_id not in ids]
        removed = tuple(c.key for c in self._captions if c.caption_id in ids)
        for caption_id in ids:
            self._forget(caption_id, permanent=permanent)
        if len(kept) != len(self._captions):
            self._captions = deque(kept)
            self._reindex()
            self.version += 1
        return Change(removed=removed)

    def _reindex(self) -> None:
        """Refresh indexes after a structural change (ordinary updates do not)."""
        self._by_id = {caption.caption_id: caption for caption in self._captions}
        self._positions = {
            caption.caption_id: self._position_offset + position
            for position, caption in enumerate(self._captions)
        }
        self._captions_changed = True

    def _forget(self, caption_id: CaptionId, *, permanent: bool = True) -> None:
        """Remembers that a caption went, so a late update can't bring it back."""
        if permanent:
            self._gone[caption_id] = None
        self._stable.pop(caption_id, None)
        self._heard.pop(caption_id, None)
        while len(self._gone) > _GONE_REMEMBERED:
            self._gone.popitem(last=False)


def _speech_heard(update: CaptionUpdate) -> float | None:
    """How many seconds of speech `update` heard, if its times are known."""
    times = update.times
    return None if times is None else times.speech_end - times.speech_start


def _as_text(caption: Caption) -> Caption:
    """Keep the caption text without its display-only word links."""
    clauses = tuple(replace(c, links={}) for c in caption.clauses)
    return replace(caption, clauses=clauses)


def keep_translations(
    before: tuple[Clause, ...], after: tuple[Clause, ...], live: bool
) -> tuple[Clause, ...]:
    """`after`'s clauses, each keeping the translations the clause at the
    same place had in `before` and hasn't now (never blank): always for a
    live update; for a finished one only where the clause's original is
    unchanged. A kept translation keeps its word links only if the
    original is unchanged (their spans would be wrong otherwise)."""
    kept = []
    for n, clause in enumerate(after):
        old = before[n] if n < len(before) else None
        if old is None:
            kept.append(clause)
            continue
        same = old.original == clause.original
        missing = [
            lang for lang in old.translations if not clause.translations.get(lang)
        ]
        if not missing or not (live or same):
            kept.append(clause)
            continue
        translations: dict[Language, str] = dict(clause.translations)
        links: dict[Language, tuple[WordLink, ...]] = dict(clause.links)
        written: dict[Language, Language] = dict(clause.written_in)
        for lang in missing:
            translations[lang] = old.translations[lang]
            if same and lang in old.links:
                links[lang] = old.links[lang]
            else:
                links.pop(lang, None)
            if lang in old.written_in:  # the kept line's own language
                written[lang] = old.written_in[lang]
            else:
                written.pop(lang, None)
        kept.append(
            replace(clause, translations=translations, links=links, written_in=written)
        )
    return tuple(kept)
