"""The caption window's viewport, without Qt: which captions are on the
page, where they rest, how a run-on carries the stack, and how long a
translation awaited keeps its room.

The canvas measures (it owns the text layouts) and paints; this decides.
A page entry is `(line, laid, y)`: the caption, its measured layout and
its top in the canvas. Layouts are read through `Laid` and `LaidRowLike`,
so the canvas's Qt layouts pass through unchanged."""

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.ui_next.views.arrivals import (
    FRAME_MS,
    GLIDE_SETTLE_SEC,
    ease_out,
)
from polyglotic_desktop.ui_next.views.captions import CAPTION_WINDOW_LINES, Line
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    Block,
    Layout,
    PlacedBlock,
    RenderScene,
    Row,
    RowKey,
    SceneOrchestrator,
    row_tokens,
    run_on_stack,
)

SLOTS_KEPT = 4 * CAPTION_WINDOW_LINES
"""Translation slots kept at most (captions; 4 x the window's most lines):
the oldest goes first. More than a full window can show."""


class LaidRowLike(Protocol):
    @property
    def row(self) -> CaptionRow: ...
    @property
    def top(self) -> float: ...
    @property
    def start(self) -> int: ...
    @property
    def visual_line(self) -> int: ...
    @property
    def opacity(self) -> float: ...


class Laid(Protocol):
    @property
    def height(self) -> float: ...
    @property
    def rows(self) -> Sequence[Any]: ...


type Page = list[tuple[Line, Any, float]]


@dataclass
class HeldFrame:
    """The visible row layouts, their block clips and the travel at acquisition."""

    page: Page
    blocks: dict[int, PlacedBlock]
    offset: float
    stale: bool = False


def row_key(line: Line, row: LaidRowLike) -> RowKey:
    """A drawn row by caption, clause, side and visual line."""
    side = 2 * row.row.clause + int(row.row.kind is RowKind.TRANSLATION)
    return line.key, (side, row.visual_line)


def translation_space_left(
    until: float | None, now: float, reduced_motion: bool
) -> float:
    """The share of a slot's room still kept: all of it until `until`, then
    eased away over a glide (at once with reduced motion)."""
    if until is None or now <= until:
        return 1.0
    if reduced_motion:
        return 0.0
    return 1.0 - ease_out((now - until) / GLIDE_SETTLE_SEC)


@dataclass
class TranslationSlot:
    rows: tuple[str, ...]
    until: float | None
    live: bool = False
    spaces: dict[int, float] = field(default_factory=dict)
    bare: float = 0.0
    room: float = 0.0
    filled_at: int | None = None


@dataclass(frozen=True, slots=True)
class Reserved:
    """What a caption keeps for its translation: a whole `height` for a
    poured caption, or `spaces` below each clause for separate rows."""

    height: float | None = None
    spaces: dict[int, float] = field(default_factory=dict)
    deadline: bool = False
    """A new slot with a deadline: the expiry timer is due."""


class TranslationSlots:
    """Room kept under a caption whose translation hasn't come, by caption key."""

    def __init__(self) -> None:
        self.slots: dict[int, TranslationSlot] = {}
        self._for: tuple[object, ...] = ()
        self._room: float | None = None

    def style(self, key: tuple[object, ...]) -> None:
        """At another size or look, the slots and the room measured go."""
        if key != self._for:
            self.slots.clear()
            self._for, self._room = key, None

    def room(self, measure: Callable[[], float]) -> float:
        """A translation row's room, measured once per style."""
        if self._room is None:
            self._room = measure()
        return self._room

    def reserve(
        self,
        key: int,
        missing: Sequence[tuple[int, str]],
        *,
        live: bool,
        translated: bool,
        newest: int,
        now: float,
        wait: float,
        shared: bool,
        height: float,
        room: Callable[[], float],
        reduced_motion: bool,
    ) -> Reserved | None:
        """Keep room until the translation fills the slot or the wait ends.

        `missing` are the (clause, text) of source rows still untranslated;
        `room` is asked only for a new slot."""
        slots = self.slots
        slot = slots.get(key)
        if slot is not None and slot.filled_at is not None and slot.filled_at != newest:
            # A short translation may leave part of its estimate unused. The
            # next caption takes it back in the same scroll as its arrival.
            del slots[key]
            slot = None
        deadline = False
        if missing:
            original = tuple(text for _, text in missing)
            if (
                not slot
                or slot.rows != original
                or slot.live != live
                or slot.filled_at is not None
            ):
                until = None if live else now + wait
                slot = slots[key] = TranslationSlot(original, until, live)
                if len(slots) > SLOTS_KEPT:
                    del slots[next(iter(slots))]
                deadline = until is not None
                kept = room()
                if shared:
                    slot.bare = height
                    slot.room = 0.0 if translated else kept
                else:
                    slot.spaces[missing[0][0]] = kept
        if slot is None:
            return None
        share = translation_space_left(slot.until, now, reduced_motion)
        if not missing:
            if slot.filled_at is None:
                slot.spaces = {
                    clause: gap * share for clause, gap in slot.spaces.items()
                }
                slot.room *= share
                slot.until = None
                slot.filled_at = newest
            share = 1.0
        if shared:
            return Reserved(slot.bare + slot.room * share, deadline=deadline)
        if slot.spaces and share > 0.0:
            spaces = {clause: gap * share for clause, gap in slot.spaces.items()}
            return Reserved(spaces=spaces, deadline=deadline)
        return Reserved(deadline=deadline)

    def next_expiry(self, now: float, reduced_motion: bool) -> int | None:
        """Milliseconds to the next wake: a frame while a collapse runs,
        else the next deadline; None with none ahead."""
        deadlines = [s.until - now for s in self.slots.values() if s.until is not None]
        if not reduced_motion and any(
            -GLIDE_SETTLE_SEC < when <= 0.0 for when in deadlines
        ):
            return FRAME_MS
        soon = min((when for when in deadlines if when > 0), default=None)
        if soon is None:
            return None
        return max(1, math.ceil(soon * 1000))


@dataclass(frozen=True, slots=True)
class Frame:
    """The canvas's measures for one page preparation."""

    following: Callable[[], bool]
    sliding: bool
    height: float
    gap: float
    entry_gap: float
    paired: bool


class CaptionViewport:
    """The page's state machine: what rests where, and the scene that
    glides between rests. The canvas gives it how to lay out a page
    (`layout_page(offset)`, run-on rows `offset` px above), its viewport
    key and drawing signature, and each row's baseline."""

    def __init__(
        self,
        *,
        layout_page: Callable[[float], Page],
        viewport_key: Callable[[], tuple[object, ...]],
        signature: Callable[[], tuple[object, ...]],
        baseline: Callable[[Any], float],
    ) -> None:
        self.scene = SceneOrchestrator()
        self._layout_page = layout_page
        self._viewport_key = viewport_key
        self._signature = signature
        self._baseline = baseline
        self.known: set[int] | None = None
        self.buffer_keys: set[int] = set()
        self.glide_page: Page = []
        self.glide_page_key: tuple[object, ...] | None = None
        self.key: tuple[object, ...] = ()
        self.rest_page: Page = []
        self.held: HeldFrame | None = None

    def arrived(self, lines: Iterable[Line]) -> set[int] | None:
        """Note the keys in view now; the keys known before."""
        known = self.known
        if self.held:
            current = {line.key: line for line in lines}
            self.held.stale = any(
                current.get(line.key) != line for line, _, _ in self.held.page
            )
            self.known = set(current)
        else:
            self.known = {line.key for line in lines}
        return known

    def hold(self) -> None:
        """Take the viewport as it is, without preparing a page."""
        self.key = self._viewport_key()

    def hold_frame(self, held: HeldFrame, foot: float, gap: float) -> bool:
        """Keep the painted row offsets and reveals, including any gaps.

        Finish an entering caption at the foot and complete any active arrival
        fade/clip so a held frame never stays partially invisible. Only lift
        predecessors where the remaining entry space can't accommodate it.
        """
        from math import nextafter

        self.hold()
        self.scene.stop()
        rest = {ln.key: laid for ln, laid, _ in self.rest_page}
        page = held.page
        blocks = dict(held.blocks)
        changed = False
        for index, (line, laid, y) in enumerate(page):
            full = rest.get(line.key)
            if full is not None and (
                len(laid.rows) != len(full.rows)
                or any(row.opacity < 1.0 for row in laid.rows)
            ):
                page[index] = line, full, y
                changed = True
        for index in reversed(range(len(page))):
            line, laid, y = page[index]
            if y + laid.height <= foot:
                break
            y = foot - laid.height
            page[index] = line, laid, y
            foot = y - gap
            changed = True
        next_tops = {page[i][0].key: page[i + 1][2] for i in range(len(page) - 1)}
        top_by_key = {ln.key: y for ln, _, y in page}
        for key, block in list(blocks.items()):
            full = rest.get(key)
            target = full.height if full is not None else block.height
            if (next_y := next_tops.get(key)) is not None and (
                top_y := top_by_key.get(key)
            ) is not None:
                room = max(block.height, next_y - top_y)
                if top_y + room > next_y:
                    room = nextafter(room, 0.0)
                target = min(target, room)
            if block.opacity < 1.0 or block.height < target:
                blocks[key] = replace(block, opacity=1.0, height=target)
                changed = True
        self.held = HeldFrame(page, blocks, held.offset, held.stale)
        return changed

    def forget_glide_page(self) -> None:
        self.held = None
        self.glide_page_key = None
        self.glide_page = []

    def prepare(
        self, now: float, frame: Frame, *, initial: bool, known: set[int] | None = None
    ) -> Page:
        """Lay the page at rest and hand it to the scene to glide to; the
        page the scene keeps."""
        viewport = self._viewport_key()
        changed = self.key != viewport
        revising = False
        if self.held:
            if not initial and not changed and not frame.following():
                if not self.held.stale:
                    return self.held.page
                revising = True
            if not initial and frame.following():
                # Reconcile pending arrivals as seen. Keep the scene's protected
                # baselines when measuring expired translation slots again.
                changed = False
                frame = replace(frame, sliding=False)
            self.forget_glide_page()
        self.key = viewport
        page = self._layout_page(0)
        if not frame.following():
            held = not initial and not changed and self._viewport_key() == viewport
            if held and self.glide_page and page:
                page = self.glide_page
            initial = not revising
        self.buffer_keys = {ln.key for ln, _, _ in page}
        if not initial and not changed and frame.sliding:
            page = self._run_on(page, now, frame.gap)
        blocks = tuple(self._block(line, laid) for line, laid, _ in page)
        bottom = page[-1][2] + page[-1][1].height if page else 0.0
        layout = Layout(
            blocks,
            frame.height,
            bottom,
            frame.gap,
            frame.entry_gap,
            frame.sliding,
            frame.paired,
            initial or changed,
        )
        scene = self.scene
        returning = changed and not initial and frame.sliding
        if returning and known and blocks and blocks[-1].key not in known:
            # Only captions arriving after the return to live get an entry gap.
            kept = tuple(b for b in blocks if b.key in known)
            if kept:
                foot = next(
                    y + laid.height for ln, laid, y in reversed(page) if ln.key in known
                )
                scene.apply(replace(layout, blocks=kept, bottom=foot), now)
                layout = replace(layout, initial=False)
        scene.apply(layout, now)
        measured = {ln.key: (ln, laid) for ln, laid, _ in page}
        self.glide_page = [(*measured[b.key], scene.tops[b.key]) for b in scene.blocks]
        self.glide_page_key = self._signature()
        if revising and self.glide_page:
            self.hold()
            self.held = HeldFrame(self.glide_page, {}, 0.0)
        return self.glide_page

    def _run_on(self, page: Page, now: float, gap: float) -> Page:
        """The page laid far enough up for the departing stack to stay on
        it, trimmed to start at the stack's top."""
        tops = self.scene.tops
        px = self.scene.motion(now).px
        offset = run_on_stack({ln.key: at for ln, _, at in page}, tops, px)
        if page and self.glide_page and not any(ln.key in tops for ln, _, _ in page):
            # A single tall caption can span the entire resting page.
            offset = px + sum(laid.height + gap for _, laid, _ in page)
        if offset > 0:
            page = self._layout_page(offset)
        if self.scene.blocks:
            # Run-on can fetch older history above the departing stack.
            # A join shown under an older caption's key isn't older history.
            for index, (ln, _, _) in enumerate(page):
                if ln.key in tops or any(key in tops for key in ln.replaces):
                    return page[index:]
        return page

    def _block(self, line: Line, laid: Laid) -> Block:
        return Block(
            line.key,
            laid.height,
            tuple(
                Row(
                    row_key(line, row)[1],
                    row.top,
                    self._baseline(row),
                    len(row.row.text),
                    row.start,
                    tokens=row_tokens(row.row.text),
                )
                for row in laid.rows
            ),
            line.replaces,
            provisional=line.provisional,
        )

    def positions(
        self, scene: RenderScene, *, travel: float, sliding: bool, edge: float
    ) -> tuple[Page, Page, float]:
        """This paint's page at rest, where each caption is drawn and how
        far the page is moving. `travel`: what's left of a return to live;
        `edge`: a caption at rest wholly above it is let go, unless buffered."""
        if self.held:
            if self.key == self._viewport_key():
                self.rest_page = self.held.page
                return self.held.page, self.held.page, 0.0
            self.forget_glide_page()
        offset = scene.camera_y if sliding else 0.0
        if travel or self._signature() != self.glide_page_key:
            page = self._layout_page(travel + offset)
            drawn = [(ln, laid, y + offset + travel) for ln, laid, y in page]
        else:
            page = self.glide_page
            if not offset and not scene.next_frame_at:
                page = [
                    (ln, laid, y)
                    for ln, laid, y in page
                    if y + laid.height > edge or ln.key in self.buffer_keys
                ]
            blocks = {b.key: b for b in scene.blocks}
            drawn = []
            for line, laid, y in page:
                block = blocks[line.key]
                if offset and block.rows:
                    laid = _with_row_tops(laid, block)
                drawn.append((line, laid, block.top if offset else y))
        self.rest_page = page
        return page, drawn, offset or travel

    @staticmethod
    def reveal(page: Page, scene: RenderScene) -> Page:
        """Project the scheduled reveals onto the shared local line layouts."""
        reveals = {
            (b.key, r.id): r.opacity
            for b in scene.blocks
            for r in b.rows
            if r.opacity < 1
        }
        if not reveals:
            return page
        result = []
        for line, laid, y in page:
            rows = []
            for row in laid.rows:
                reveal = reveals.get(row_key(line, row))
                if reveal is not None:
                    if not reveal:
                        continue
                    row = replace(row, opacity=reveal)
                rows.append(row)
            if len(rows) != len(laid.rows) or any(row.opacity < 1 for row in rows):
                laid = replace(laid, rows=tuple(rows), link_paint=None)
            result.append((line, laid, y))
        return result


def _with_row_tops(laid: Any, block: PlacedBlock) -> Any:
    """`laid` with each row at the scene's top for it this frame."""
    rows = tuple(
        replace(row, top=placed.top) if abs(row.top - placed.top) > 1e-8 else row
        for row, placed in zip(laid.rows, block.rows, strict=True)
    )
    if any(a is not b for a, b in zip(rows, laid.rows, strict=True)):
        return replace(laid, rows=rows, link_paint=None)
    return laid
