"""Caption lines and scroll state for one caption window or transcript.

Each view keeps its own history so busy sources cannot evict another
window's lines. The microphone can contribute to multiple views.
`core.listening.display` supplies the rows. Changes to text size affect
layout without rebuilding those rows.

Use only on the interface thread. Never log caption text.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.caption_model import (
    CaptionModel,
    caption_model,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionUpdate,
    Language,
)
from polyglotic_desktop.core.listening.delays import CaptionDelay, delay
from polyglotic_desktop.core.listening.display import (
    LIVE_TRAIL,
    CaptionRow,
    DisplayOptions,
    RowKind,
    caption_rows,
)
from polyglotic_desktop.core.listening.history import (
    Caption,
    CaptionHistory,
    Change,
    join_text,
)
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.word_breaks import WordBreaks
from polyglotic_desktop.ui_next.views.cards import CARD
from polyglotic_desktop.ui_next.views.scroll import Anchor, Scroll

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.clause_projection import (
        ClauseBlock,
        ClauseDelta,
        Occurrence,
    )

DELAYS_KEPT = 512
"""Captions whose delay a view remembers (live ones never finished go too)."""

CAPTION_WINDOW_LINES = 150
"""Caption window scrollback limit."""

TRANSCRIPT_LINES = 1_000
"""Lines a transcript lists - laid out, searched and scrolled through; the
surfaces' budgets hold at this many."""

SESSION_LINES = 50_000
"""Keep earlier captions as text for export. Bound memory even when the
learner leaves captioning on for days."""

TEXT_SIZES = (0.7, 2.0)
"""Transcript text scale limits."""
CAPTION_TEXT_SIZES = (0.6, 4.0)
"""A caption window's.
60 %: 12.6 px at the base 21 px - the 12 px the app's smallest text keeps
(the lookup card's floor), Windows' 9 pt. 400 %: the largest at which a
caption of two short lines (a 37-character English sentence and its
12 Chinese characters, label and all) still fits a full-width 1080p window
at its default height, 300 px, with each line on one row."""


_NO_ID = CaptionId("")
_YOU = SourceLabel("You", "#7c9cff")
"""The user's own mic's label unless named: blue, as "You" always was."""


NAMED_AGAIN_SEC = 60.0
"""With `Labels.language_once`: the language is named again on a caption
that starts this long after the one before."""


@dataclass(frozen=True, slots=True)
class Line:
    """A caption as a surface shows it. `key` stays the same through the
    caption's updates and joins (the caption history's), so a surface
    keeps what it laid out until `rows` change. `by_you`: from the user's
    own mic ("You"). `provisional`: Quick preview's line - drawn dim and
    italic until its finished caption. `label`: the small line above it
    (`Labels`), in `label_color` ("#rrggbb"); empty for none. `heard`: the
    languages spoken in it.
    `respoken`: the learner re-spoke it for its source: its label and heading say so.
    """

    key: int
    source: SourceId
    by_you: bool
    rows: tuple[CaptionRow, ...]
    live: bool
    provisional: bool
    started_at: datetime
    caption_id: CaptionId = _NO_ID
    respoken: bool = False
    label: str = ""
    label_color: str = ""
    heard: tuple[Language, ...] = ()
    model: CaptionModel | None = None
    """The caption's model (`CaptionLines.set_models`):
    what the one layout composes."""
    replaces: tuple[int, ...] = ()
    """Stable keys of shown captions consolidated by a join; empty otherwise."""
    revision: int = 0
    group_start: bool = True
    occurrence: Occurrence | None = None


def format_caption_time(
    at: datetime,
    *,
    mode: str = "local",
    origin: datetime | None = None,
    show_seconds: bool = False,
    already_local: bool = False,
) -> str:
    """Format a caption timestamp as local clock, elapsed offset, or both."""
    local_dt = at if already_local else at.astimezone()
    local_str = local_dt.strftime("%H:%M:%S" if show_seconds else "%H:%M")
    if mode in ("elapsed", "both") and origin is not None:
        secs = max(0, int((at - origin).total_seconds()))
        hrs, rem = divmod(secs, 3600)
        mins, s = divmod(rem, 60)
        elapsed_str = f"{hrs}:{mins:02d}:{s:02d}" if hrs else f"{mins:02d}:{s:02d}"
        if mode == "elapsed":
            return elapsed_str
        return f"{local_str} · {elapsed_str}"
    return local_str


def line_time(
    line: Line,
    *,
    mode: str = "local",
    origin: datetime | None = None,
) -> str:
    """A line's timestamp (shown on hover on captions)."""
    return format_caption_time(
        line.started_at, mode=mode, origin=origin, show_seconds=False
    )


def original_utterance(line: Line) -> tuple[str, str] | None:
    """A caption's original rows as one naturally-paused spoken utterance.

    The live marker belongs only to the currently growing, final original
    row.  An identical marker in an earlier row is content and is preserved.
    """
    originals = [row for row in line.rows if row.kind is RowKind.ORIGINAL]
    if not originals:
        return None
    parts = [row.text for row in originals]
    parts[-1] = parts[-1].removesuffix(LIVE_TRAIL)
    # A deck card deliberately keeps each server caption as a clipboard row.
    # Ordinary captions can also have several clauses, but those are one
    # utterance and must not acquire visual line breaks when copied or spoken.
    text = "\n".join(parts) if line.caption_id.startswith(CARD) else join_text(parts)
    return text, str(originals[0].language or "")


@dataclass(frozen=True)
class Labels:
    """What the small line above each caption says: its source's name, in
    its colour (`sources`; on this PC only) - always for the user's own
    ("You", `you`), for the others with `show_source` - and the language
    spoken, with `show_language` (`spoken` names it: "Mandarin",
    "Mandarin + English"); and, with `delay`, how long the caption took to
    show (`delay` says it: off unless the learner asks).
    `language_once`: the language is named when it changes - on the first
    caption, when a caption's languages differ from the one before, and
    after `NAMED_AGAIN_SEC` of nothing - not over every caption.
    `respoken`: the word a
    re-spoken caption is marked with ("re-spoken") - its
    source then named whatever `show_source` says, so whose it is shows."""

    sources: Mapping[SourceId, SourceLabel] = field(default_factory=dict)
    show_source: bool = False
    show_language: bool = False
    you: SourceLabel = _YOU
    spoken: Callable[[Sequence[Language]], str] | None = None
    delay: Callable[[CaptionDelay], str] | None = None
    language_once: bool = True
    source_once: bool = False
    """With `language_once`: the source too is named when it changes or
    after `NAMED_AGAIN_SEC`, not over every caption (Steady's cards, each a
    line: decision 0260)."""
    respoken: str = ""
    show_time: bool = False
    """Caption panels use a local time and announce a source only on change."""
    timestamp_mode: str = "local"
    session_started_at: datetime | None = None
    own_source: SourceId | None = None
    """The window's own source: left out of caption headers (the title bar names it)."""

    @property
    def keeps_heading(self) -> bool:
        """A card keeps its heading while the text changes or the row above
        leaves."""
        return self.language_once and self.source_once and not self.show_time

    def of(
        self,
        caption: Caption,
        took: CaptionDelay | None = None,
        before: Caption | None = None,
    ) -> tuple[str, str]:
        """The label's text and colour for `caption`; `took`: its delay, if
        known; `before`: the caption above it, if any."""
        parts = []
        color = ""
        source = self.sources.get(caption.source_id)
        if source is None and caption.by_you:
            source = self.you
        again = True
        if before is not None:
            if self.show_time:
                again = before.source_id != caption.source_id
            elif self.language_once and self.source_once:
                gap = (caption.started_at - before.started_at).total_seconds()
                again = before.source_id != caption.source_id or gap > NAMED_AGAIN_SEC
        marked = caption.respoken and bool(self.respoken)
        own = (
            self.own_source is not None
            and caption.source_id == self.own_source
            and not caption.by_you
        )
        if source is not None and (self.show_source or caption.by_you or marked):
            if not own and (again or (marked and not self.show_time)):
                parts.append(source.name)
            if not own or marked:
                color = source.color
        if marked:
            parts.append(self.respoken)
        heard = caption.languages_heard or (
            (caption.language,) if caption.language else ()
        )
        named = self.show_language and heard and self.spoken is not None
        # with the time on every header too (a caption window's): it was
        # named over every caption there
        if named and self.language_once and before is not None:
            was = before.languages_heard or (
                (before.language,) if before.language else ()
            )
            gap = (caption.started_at - before.started_at).total_seconds()
            named = heard != was or gap > NAMED_AGAIN_SEC
        if named and self.spoken is not None:
            parts.append(self.spoken(heard))
        if self.show_time:
            parts.append(
                format_caption_time(
                    caption.started_at,
                    mode=self.timestamp_mode,
                    origin=self.session_started_at,
                    show_seconds=False,
                )
            )
        if self.delay is not None and took is not None:
            parts.append(self.delay(took))
        if self.show_time:
            return " · ".join(parts), ""
        return "  ".join(parts), color


@dataclass(frozen=True)
class LineDisplay:
    """The choices that determine the lines built from a caption history."""

    target: Language | None
    second: Language | None
    options: DisplayOptions
    labels: Labels
    models: bool


class CaptionLines:
    """Some sources' captions - an app's, and the user's own if shown - as
    lines in one translation language, or none."""

    def __init__(
        self,
        sources: Collection[SourceId],
        target: Language | None,
        *,
        keep: int,
        keep_earlier: int = 0,
        second: Language | None = None,
        options: DisplayOptions | None = None,
        yours: Collection[SourceId] = (),
        text_size: float = 1.0,
        labels: Labels | None = None,
        clock: Callable[[], datetime] | None = None,
        sizes: tuple[float, float] = TEXT_SIZES,
        split_clauses: bool = False,
    ) -> None:
        """`sources`: whose captions show. `target`: the one translation
        shown, None for captions only. `keep`: parents kept, oldest dropped
        first (`CAPTION_WINDOW_LINES`, `TRANSCRIPT_LINES`); `keep_earlier`:
        finished captions dropped from those kept as text in `earlier`
        (`SESSION_LINES`, a transcript's). `second`: the
        language shown for a clause already in `target`. `yours`: the
        sources that are the user's own mic. `clock`: when captions arrive -
        by default now (the lab's made-up times are the same every run).
        `sizes`: the text size's range (a caption window's is CAPTION_TEXT_SIZES)."""
        self.sources = frozenset(sources)
        self.sizes = sizes
        self.keep = keep
        """Maximum retained parents. One parent may show several lines."""
        self._modelled: tuple[Language | None, Language | None] = (None, None)
        self.scroll = Scroll()
        self.revision = 0
        self._history = CaptionHistory(yours, clock, keep, keep_earlier)
        self._projection = None
        if split_clauses:
            from polyglotic_desktop.core.listening import clause_projection

            self._projection = clause_projection.ClauseProjection(self._history)
        self.retired: tuple[int, ...] = ()
        self.retired_targets: dict[int, int] = {}
        self._display = LineDisplay(
            target,
            second,
            options or DisplayOptions(),
            labels or Labels(),
            models=False,
        )
        self._text_size = _clamped(text_size, sizes)
        self._lines: list[Line] = []
        self._shown: tuple[Line, ...] | None = ()
        """`lines` as handed out: the same tuple until a line changes
        (callers compare it by identity), None once `_lines` moved."""
        self._line_positions: dict[int, int] = {}
        self._built: dict[int, tuple[Caption, Line, SourceId | None]] = {}
        """Caption, projected line and the source immediately above it."""
        self._corrected_keys: set[int] = set()
        self._delays: dict[CaptionId, CaptionDelay] = {}
        self.word_breaks: WordBreaks | None = None
        """How long each caption's latest update took to show - its own
        speech's only (`CaptionUpdate.times`); the newest `DELAYS_KEPT`."""
        self._history_version = self._history.version

    # -- what shows -----------------------------------------------------------------

    @property
    def has_corrected(self) -> bool:
        """Whether any retained line carries a quiet correction."""
        return bool(self._corrected_keys)

    @property
    def lines(self) -> tuple[Line, ...]:
        """The lines, oldest first (in key order)."""
        if self._shown is None:
            if self._projection:
                self._shown = tuple(
                    self._built[c.key][1]
                    for block in self._projection.blocks.values()
                    if self._projection.visible(block)
                    for c in block.children
                )
            else:
                self._shown = tuple(self._lines)
        return self._shown

    def caption(self, key: int) -> Caption | None:
        """The caption a line shows, by the line's key: its clauses in every
        language, for a lookup's context line."""
        found = self._built.get(key)
        return found[0] if found else None

    @property
    def target(self) -> Language | None:
        """The one translation shown; None: captions only."""
        return self._display.target

    @property
    def fallbacks(self) -> tuple[Language, ...]:
        """The translation target and the second language - in that order,
        those set: the dictionaries a lookup tries after its row's.
        """
        return tuple(
            x for x in (self._display.target, self._display.second) if x is not None
        )

    @property
    def text_size(self) -> float:
        return self._text_size

    @property
    def started_at(self) -> datetime:
        """When these lines began to be kept: the listening session's start,
        as far as they're concerned (an SRT's cues are timed from it)."""
        return self._history.started_at

    @property
    def earlier(self) -> Sequence[Caption]:
        """The finished captions kept from before the lines, oldest first
        (with `keep_earlier`): in Copy all and Save, not in the list."""
        return (
            tuple(self._projection.earlier())
            if self._projection
            else self._history.earlier
        )

    @property
    def earlier_parents(self) -> Sequence[Caption]:
        """The finished parent captions kept from before the lines, oldest first."""
        return self._history.earlier

    def captions_of(self, lines: Sequence[Line]) -> list[Caption]:
        """The captions `lines` show, in their order (for copying and saving
        them: every language they hold)."""
        return [
            found[0]
            for line in lines
            if (found := self._built.get(line.key))
            and found[1].revision == line.revision
        ]

    def parent_captions_of(self, lines: Sequence[Line]) -> list[Caption]:
        """The deduplicated parent captions behind `lines`, in display order.

        In split mode, maps each current child row back to its parent caption
        so Copy and Save never persist transient clause handles or child keys.
        """
        seen: dict[int, Caption] = {}
        for line in lines:
            found = self._built.get(line.key)
            if found is None or found[1].revision != line.revision:
                continue
            parent = (
                self._projection.parent_of(line.key) if self._projection else found[0]
            )
            if parent is not None:
                seen.setdefault(parent.key, parent)
        return list(seen.values())

    # -- from the session ----------------------------------------------------------

    def apply(
        self, update: CaptionUpdate, *, accepted: ClauseDelta | None = None
    ) -> bool:
        """A caption update; True if what shows changed. Other sources'
        updates are ignored."""
        if update.source_id not in self.sources:
            return False
        took = delay(update, time.perf_counter())
        delta = self._projection.apply(update, accepted) if self._projection else None
        if delta and not delta.block and not delta.retired:
            return False
        if took is not None:  # before the line is built: its label says it
            self._delays[update.caption_id] = took
            while len(self._delays) > DELAYS_KEPT:
                del self._delays[next(iter(self._delays))]
        if delta:
            return self._publish(delta)
        return self._history_changed(self._history.apply_change(update))

    # -- the learner's choices -----------------------------------------------------

    @property
    def settle_after(self) -> float:
        """How long shown text may still change, in seconds."""
        return self._history.settle_after

    def set_settle_after(self, seconds: float) -> None:
        """Set how long the history accepts changes to displayed text.

        Changing this interval leaves the current display intact."""
        self._history.set_settle_after(seconds)

    def set_display(self, display: LineDisplay) -> None:
        """Project the history once with all the window's current choices."""
        if display != self._display:
            self._display = display
            if self._projection:
                self._publish()
            else:
                self._rebuild(everything=True)

    def set_language(
        self, target: Language | None, second: Language | None = None
    ) -> None:
        """The one translation shown (None: captions only), and the second
        language."""
        self.set_display(replace(self._display, target=target, second=second))

    def set_options(self, options: DisplayOptions) -> None:
        self.set_display(replace(self._display, options=options))

    def set_models(self, on: bool) -> None:
        """Whether each line carries its caption's model, for a surface
        laid out by the one layout."""
        self.set_display(replace(self._display, models=on))

    def set_labels(self, labels: Labels) -> None:
        """What the line above each caption says."""
        self.set_display(replace(self._display, labels=labels))

    def set_limits(self, keep: int) -> None:
        """Resize the list, restoring finished captions from `earlier` if available."""
        self.keep = keep
        if self._projection:
            self._publish(self._projection.set_limits(keep))
            return
        self._history.set_limits(keep)
        self._history_changed(None)

    def drop_drafts(self, source: SourceId) -> None:
        if self._projection:
            self._publish(self._projection.drop_drafts(source))
            return
        self._history_changed(self._history.drop_drafts(source))

    def show_sources(self, sources: Collection[SourceId]) -> None:
        """Whose captions show from now on (the user's own mic shown or
        not). Lines already kept stay."""
        self.sources = frozenset(sources)

    def set_text_size(self, size: float) -> None:
        """The text size, as a scale of the base size, kept in `sizes`.
        No line changes; the widget lays out what shows again."""
        size = _clamped(size, self.sizes)
        if size != self._text_size:
            self._text_size = size
            self.revision += 1

    # -- keeping the lines in step ---------------------------------------------------

    def transition_target(self, key: int) -> int | None:
        """The survivor key aligned with the scroll anchor for a retired line."""
        return self.retired_targets.get(key)

    def _publish(self, delta: ClauseDelta | None = None) -> bool:
        """Apply a block change, or refresh all labels and rows for new display options."""
        projection = self._projection
        assert projection is not None
        retired = tuple(k for k in delta.retired if k in self._built) if delta else ()
        for key in retired:
            del self._built[key]
            self._corrected_keys.discard(key)
        if delta:
            changed = bool(retired)
            blocks = (delta.block,) if delta.block else delta.restored
            for block in blocks:
                if block.parent.key in projection.blocks and projection.visible(block):
                    changed |= self._show_block(block)
            for key in delta.successors:
                changed |= self._show_block(projection.blocks[key], heading=True)
            if not changed:
                return False
            targets = {
                key: target
                for key in retired
                if (target := projection.replacement(key, delta)) is not None
            }
            anchor = self.scroll.anchor
            if anchor and anchor.key in retired:
                target = targets.get(anchor.key)
                self.scroll.anchor = Anchor(target, anchor.offset) if target else None
        else:
            targets = {}
            for block in projection.blocks.values():
                if projection.visible(block):
                    self._show_block(block, everything=True)
        self.retired = retired
        self.retired_targets = targets
        self._modelled = (self._display.target, self._display.second)
        self._shown = None
        self.revision += 1
        return True

    def _update_corrected(self, key: int, rows: Sequence[CaptionRow]) -> None:
        if any(row.corrected for row in rows):
            self._corrected_keys.add(key)
        else:
            self._corrected_keys.discard(key)

    def _show_block(
        self, block: ClauseBlock, *, everything: bool = False, heading: bool = False
    ) -> bool:
        assert self._projection is not None
        before = self._projection.neighbor(block.parent.key, previous=True)
        above = before.parent if before else None
        above_source = above.source_id if above else None
        first = block.children[0]
        previous = None if everything else self._built.get(first.key)
        if previous and not previous[1].group_start:
            previous = None
        label, color = self._label(block.parent, above, previous)
        changed = False
        for child in (first,) if heading else block.children:
            found = None if everything else self._built.get(child.key)
            text = label if child is first else ""
            if found and (
                found[0] is child
                or replace(
                    found[0], updated_at=child.updated_at, replaces=child.replaces
                )
                == child
            ):
                line = found[1]
                if (
                    line.occurrence is not block.occurrence
                    or line.label != text
                    or line.label_color != color
                    or line.replaces != child.replaces
                    or line.group_start != (child is first)
                ):
                    line = replace(
                        line,
                        label=text,
                        label_color=color,
                        replaces=child.replaces,
                        group_start=child is first,
                        occurrence=block.occurrence,
                        revision=self.revision + 1,
                    )
            else:
                line = self._line(child, text, color, block)
                self._update_corrected(child.key, line.rows)
            changed |= found is None or line is not found[1]
            self._built[child.key] = child, line, above_source
        return changed

    def _history_changed(self, change: Change | None) -> bool:
        if self._history.version == self._history_version:
            return False
        if change is not None:
            return self._apply_change(change)
        return self._rebuild(everything=False)

    def _apply_change(self, change: Change) -> bool:
        """Project an ordinary history change without walking the history."""
        # Rebuild after removals to keep card headings and reconsider which
        # languages to name when the preceding line changes.
        if (change.removed or change.dropped_front) and (
            self._display.labels.language_once or self._display.labels.source_once
        ):
            return self._rebuild(everything=False)
        lines = self._lines
        self._shown = None  # edited in place below
        changed = False
        removed = set(change.removed)
        if change.dropped_front:
            removed.update(line.key for line in lines[: change.dropped_front])
        removed_positions = sorted(
            self._line_positions[key] for key in removed if key in self._line_positions
        )
        relabel_positions = {
            position - removed_before
            for removed_before, position in enumerate(removed_positions)
        }
        if removed:
            lines[:] = [line for line in lines if line.key not in removed]
            self._line_positions = {line.key: n for n, line in enumerate(lines)}
            changed = True

        caption = change.caption
        if caption is not None:
            # Joins reuse the earliest replaced key. Only new captions append.
            position = self._line_positions.get(caption.key, len(lines))
            before = self._built.get(lines[position - 1].key) if position else None
            label = self._label(
                caption,
                before[0] if before is not None else None,
                self._built.get(caption.key),
            )
            line = self._line(caption, *label)
            if position == len(lines):
                lines.append(line)
                self._line_positions[line.key] = position
                changed = True
            else:
                changed = changed or lines[position] != line
                lines[position] = line
            self._built[caption.key] = (
                caption,
                lines[position],
                before[0].source_id if before is not None else None,
            )
            self._update_corrected(caption.key, lines[position].rows)
            relabel_positions.add(position + 1)

        for key in removed:
            self._built.pop(key, None)
            self._corrected_keys.discard(key)
        # A label may depend on the caption immediately above it.
        if not self._display.labels.keeps_heading:
            for next_position in sorted(relabel_positions):
                if next_position < len(lines):
                    relabelled = self._relabel(lines, next_position)
                    changed = changed or relabelled

        self._history_version = self._history.version
        if not changed:
            return False
        self.revision += 1
        return True

    def _relabel(self, lines: list[Line], position: int) -> bool:
        """Refresh a line's label after its neighbour changed."""
        found = self._built[lines[position].key]
        above = self._built[lines[position - 1].key][0] if position else None
        label = self._label(found[0], above)
        line = found[1]
        if (line.label, line.label_color) != label:
            line = replace(line, label=label[0], label_color=label[1])
        lines[position] = line
        self._built[line.key] = (
            found[0],
            line,
            above.source_id if above is not None else None,
        )
        return found[1] != line

    def _rebuild(self, everything: bool) -> bool:
        """The lines from the history's captions: a caption's line is
        reused while the caption is the same version (and, unless
        `everything`, the language and options are unchanged). False if no
        line changed."""
        built: dict[int, tuple[Caption, Line, SourceId | None]] = {}
        lines = []
        above: Caption | None = None
        labels = self._display.labels
        for caption in self._history.captions:
            found = None if everything else self._built.get(caption.key)
            above_source = above.source_id if above is not None else None
            line = found[1] if found is not None and found[0] is caption else None
            if (
                line is not None
                and found is not None
                and labels.show_time
                and labels.delay is None
                and found[2] == above_source
            ):
                built[caption.key] = found
                lines.append(line)
                above = caption
                continue
            if line is None or labels.language_once or labels.show_time:
                label = self._label(caption, above, found)
                if line is None:
                    line = self._line(caption, *label)
                elif (line.label, line.label_color) != label:
                    line = replace(line, label=label[0], label_color=label[1])
            above = caption
            built[caption.key] = (caption, line, above_source)
            lines.append(line)
        self._modelled = (self._display.target, self._display.second)
        self._history_version = self._history.version
        if not everything and _same(lines, self._lines):
            return False
        self._built = built
        self._lines = lines
        self._corrected_keys = {
            line.key for line in lines if any(row.corrected for row in line.rows)
        }
        self._shown = None
        self._line_positions = {line.key: n for n, line in enumerate(lines)}
        self.revision += 1
        return True

    def _label(
        self,
        caption: Caption,
        above: Caption | None,
        previous: tuple[Caption, Line, SourceId | None] | None = None,
    ) -> tuple[str, str]:
        labels = self._display.labels
        if previous is not None and labels.keeps_heading:
            return previous[1].label, previous[1].label_color
        return labels.of(caption, self._delays.get(caption.caption_id), above)

    def _line(
        self, caption: Caption, label: str, color: str, block: ClauseBlock | None = None
    ) -> Line:
        display = self._display
        rows = caption_rows(caption, display.target, display.second, display.options)
        model = None
        if display.models:
            before = self._built.get(caption.key)
            same_languages = self._modelled == (display.target, display.second)
            old = before[1].model if before is not None and same_languages else None
            if before is not None and before[0] == caption and old is not None:
                model = old  # the same caption: a label or an option changed
            else:
                model = caption_model(
                    caption,
                    display.target,
                    display.second,
                    old,
                    self.word_breaks,
                )
        return Line(
            key=caption.key,
            source=caption.source_id,
            by_you=caption.by_you,
            respoken=caption.respoken,
            rows=tuple(rows),
            live=caption.live,
            provisional=caption.live and display.options.preview,
            started_at=caption.started_at,
            caption_id=caption.caption_id,
            label=label,
            label_color=color,
            heard=caption.languages_heard
            or ((caption.language,) if caption.language else ()),
            model=model,
            replaces=caption.replaces,
            group_start=block is None or caption is block.children[0],
            occurrence=block.occurrence if block else None,
            revision=self.revision + 1 if block else 0,
        )


def _same(a: Sequence[Line], b: Sequence[Line]) -> bool:
    """The same lines, each the very same object (none rebuilt)."""
    return len(a) == len(b) and all(x is y for x, y in zip(a, b, strict=True))


def _clamped(size: float, sizes: tuple[float, float]) -> float:
    low, high = sizes
    return round(min(high, max(low, size)), 2)
