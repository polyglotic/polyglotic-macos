"""Layout, translation slot reservation, scrolling, and hit-area owner for caption Canvas."""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from copy import copy
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QTextLine

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.render.caption_layout import (
    LINK_MARK,
    LaidLine,
    LaidRow,
    painted_row,
    reserve_translation_space,
)
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.render.stream_canvas import placed_keeping_hold
from polyglotic_desktop.ui_next.views import scroll as _scroll
from polyglotic_desktop.ui_next.views.caption_viewport import Frame, TranslationSlots
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CaptionLines,
    Line,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    TOP_BUFFER_CAPTIONS,
    TRANSLATION_WAIT_SEC,
)
from polyglotic_desktop.ui_next.views.scene_orchestrator import RenderScene
from polyglotic_desktop.ui_next.views.scroll import Placed
from polyglotic_desktop.ui_next.views.stream_frame import Block, StreamFrame

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF, QRect

    from polyglotic_desktop.core.listening.display import DisplayOptions
    from polyglotic_desktop.ui_next.caption.canvas import Canvas, Page

MIN_PANEL_HEIGHT = 120


class LayoutController:
    """Owns translation-slot state, expiry timer, layout timing, and hit areas."""

    def __init__(self, canvas: Canvas) -> None:
        self.canvas = canvas
        self.slots = TranslationSlots()
        self.layout_time: float | None = None
        self.translation_expiry = QTimer(canvas, singleShot=True)
        self.translation_expiry.setTimerType(Qt.TimerType.PreciseTimer)
        self.translation_expiry.timeout.connect(self.close_translation_gaps)

    def place_lines(
        self,
        lines: Sequence[Line],
        height: Callable[[Line], float] | None = None,
    ) -> list[Placed[Line]]:
        """Place the view's lines using this canvas's height and caption spacing."""
        c = self.canvas
        return placed_keeping_hold(
            c.view.scroll,
            c.owner._hover_hold,
            lines,
            c._height if height is None else height,
            c._view_height(),
            c._gap(),
        )

    def scroll_bar_metrics(self) -> tuple[int, int, int]:
        """Return (maximum, value, page) for the vertical scroll bar in all modes."""
        c = self.canvas
        lines = c.lines_in_view()
        if not lines:
            return 0, 0, 1
        # Measuring the bar mustn't clamp the reader's anchor on slot expiry.
        scroll = copy(c.view.scroll)
        anchor = scroll.anchor
        placed = scroll.placed(lines, c._height, c._view_height(), c._gap())
        return _scroll.caption_bar_metrics(
            lines, placed, anchor, c._height, c._view_height()
        )

    def scroll_view_by(self, dy: float) -> None:
        """Scroll towards older lines for positive ``dy``."""
        c = self.canvas
        scroll = c.view.scroll
        origin = None
        if c._viewport.held and scroll.anchor is not None:
            for line, _, y in c._viewport.held.page:
                if line.key == scroll.anchor.key:
                    origin = Placed(line, y - PAD)
                    break
        elif scroll.following:
            if c._live_return_glide.running and c.placed:
                line, _, rect = c.placed[0]
                # The animation is interruptible from the row the learner sees.
                origin = Placed(line, rect.top() - PAD)
            else:
                placed, _ = self.measure_positions()
                if placed:
                    origin = placed[0]
        c._live_return_glide.stop()
        scroll.scroll_by(
            dy,
            c.lines_in_view(),
            c._height,
            c._view_height(),
            c._gap(),
            origin=origin,
        )
        self.prepare_page(c.owner.clock(), initial=True)
        c.update()

    def laid_line(self, line: Line) -> LaidLine:
        c = self.canvas
        width = c._width()
        laid = c.engine.laid(line, width, c.view.text_size)
        if c.height() <= MIN_PANEL_HEIGHT:
            # A language's preferred face can make one glyph taller than
            # the entire panel at maximum zoom. Fit the newest source row.
            for row in reversed(laid.rows):
                count = row.layout.lineCount()
                if row.row.kind is RowKind.ORIGINAL and count:
                    glyph = row.layout.lineAt(count - 1).naturalTextRect().height()
                    if glyph > c.height():
                        laid = c.engine.laid(
                            line,
                            width,
                            c.view.text_size,
                            fit=(c.height() - 1) / glyph,
                        )
                    break
        return self.reserve_translation(line, laid)

    def untranslated(self, line: Line) -> bool:
        c = self.canvas
        return c.owner._second() is None and set(line.heard) == {c.view.target}

    def translation_room(self) -> float:
        return self.slots.room(
            lambda: self.probe_room(self.canvas.view._display.options)
        )

    def translation_size(self) -> None:
        c = self.canvas
        view = c.view
        self.slots.style(
            (
                view.text_size,
                c.engine.style,
                view.target,
                c.owner._second(),
                c._width(),
            )
        )

    def reserve_translation(self, line: Line, laid: LaidLine) -> LaidLine:
        """Reserve height until the translation fills the slot or the wait ends."""
        c = self.canvas
        single = len({row.clause for row in line.rows}) == 1
        if (
            c.view.target is None
            or not c.owner.look.show_original
            or (single and not c.owner.look.preview)
            or self.untranslated(line)
        ):
            return laid
        flow = c.engine.style.flow
        shared = laid.poured and (single or (flow is not None and flow.share))
        self.translation_size()  # another size or look: slots forgotten
        translated = {
            row.clause for row in line.rows if row.kind is RowKind.TRANSLATION
        }
        now = self.layout_time if self.layout_time is not None else c.owner.clock()
        reserved = self.slots.reserve(
            line.key,
            [
                (row.row.clause, row.row.text)
                for row in laid.rows
                if row.row.kind is RowKind.ORIGINAL
                and row.row.text.strip()
                and row.row.clause not in translated
            ],
            live=line.live,
            translated=bool(translated),
            newest=c.view.lines[-1].key if c.view.lines else line.key,
            now=now,
            wait=TRANSLATION_WAIT_SEC.value,
            shared=shared,
            height=laid.height,
            room=lambda: min(
                self.translation_room(),
                max(0.0, c._view_height() - laid.height),
            ),
            reduced_motion=c._motion_reduced(),
        )
        if reserved is None:
            return laid
        if reserved.deadline:
            self.schedule_translation_expiry(now)
        if reserved.height is not None and reserved.height > laid.height:
            height = reserved.height
            return replace(laid, height=height, breaks=(*laid.breaks[:-1], height))
        if reserved.spaces:
            return reserve_translation_space(laid, reserved.spaces)
        return laid

    def close_translation_gaps(self) -> None:
        c = self.canvas
        c.update()
        now = c.owner.clock()
        self.prepare_page(now, initial=False)
        self.schedule_translation_expiry(now)

    def schedule_translation_expiry(self, now: float) -> None:
        """Wake at the next deadline, then repaint each frame of the collapse."""
        c = self.canvas
        if c.view.target is None or not c.owner.look.show_original:
            return
        ms = self.slots.next_expiry(now, c._motion_reduced())
        if ms is None:
            return
        timer = self.translation_expiry
        if not timer.isActive() or ms < timer.remainingTime():
            timer.start(ms)

    def probe_room(self, options: DisplayOptions) -> float:
        c = self.canvas
        view = c.view
        target = view.target
        if target is None or not view.sources:
            return 0.0
        source = next(iter(view.sources))
        probe = CaptionLines(
            (source,),
            target,
            keep=2,
            second=c.owner._second(),
            options=options,
            text_size=view.text_size,
            sizes=CAPTION_TEXT_SIZES,
        )
        probe.set_models(True)  # measure the same paired layout the card uses
        said = Language("fr" if target == "en" else "en")
        tall: list[float] = []
        for name, lines in (("bare", {}), ("full", {target: "汉字 Ágyj"})):
            probe.apply(
                CaptionUpdate(
                    CaptionId(f"probe.{name}"),
                    source,
                    CaptionKind.FINISHED,
                    (Clause("Ágyj", lines),),
                    said,
                    (said,),
                )
            )
            # Negative synthetic keys avoid colliding with real lines in engine._kept
            line = replace(probe.lines[-1], key=-1 - len(tall))
            tall.append(c.engine.laid(line, c._width(), view.text_size).height)
        return max(0.0, tall[1] - tall[0])

    def measure_positions(
        self, *, buffer_above: int = 0
    ) -> tuple[list[Placed[Line]], dict[int, LaidLine]]:
        """Keep each layout used to measure the scroll so it can be drawn."""
        c = self.canvas
        measured: dict[int, LaidLine] = {}
        lines = c.lines_in_view()

        def height(line: Line) -> float:
            if line.key not in measured:
                measured[line.key] = self.laid_line(line)
            return c._height(line, measured[line.key])

        placed = self.place_lines(lines, height)
        if c.view.scroll.following and len(placed) == 1 and placed[-1].top < 0:
            view_height = c._view_height()
            newest = measured[placed[-1].line.key]
            at = placed[-1].top
            whole = {
                row.row.kind
                for row in newest.rows
                for n in range(row.layout.lineCount())
                if at + row.top + row.layout.lineAt(n).naturalTextRect().top() >= 0
                and at + row.top + row.layout.lineAt(n).naturalTextRect().bottom()
                <= view_height
            }
            sources = [
                row
                for row in newest.rows
                if row.row.kind is RowKind.ORIGINAL and row.layout.lineCount()
            ]
            if (
                sources
                and RowKind.ORIGINAL not in whole
                and RowKind.TRANSLATION in whole
            ):
                source = sources[-1]
                glyph = source.layout.lineAt(source.layout.lineCount() - 1)
                # Keep a full original at the top with room for its translation.
                top = -source.top - glyph.y()
                placed[-1] = Placed(placed[-1].line, top)
        if buffer_above > 0:
            placed = _scroll.with_buffer_above(
                placed, lines, height, c._gap(), buffer_above
            )
        return placed, measured

    def list_positions(self, scene: RenderScene) -> tuple[Page, float]:
        c = self.canvas
        travel = c._live_return_glide.offset if c._live_return_glide.running else 0.0
        page, drawn, moved = c._viewport.positions(
            scene,
            travel=travel,
            sliding=c.owner.sliding,
            edge=PAD,
        )
        c._paint.staged_shown = len(page)
        return c._reveal_wraps(drawn, scene, moving=bool(moved)), moved

    def place_frame(
        self,
        scene: RenderScene,
        width: int,
        top_edge: float,
        asked: float,
    ) -> None:
        c = self.canvas
        p = c._paint
        shown, offset = self.list_positions(scene)
        if held := c._viewport.held:
            blocks = held.blocks
            offset = held.offset
        else:
            blocks = {b.key: b for b in scene.blocks} if c.owner.sliding else {}
        top = max(top_edge, asked)
        placed = []
        for line, laid, y in shown:
            if asked > top_edge and y < asked - 0.01 and line.key != shown[-1][0].key:
                by_clause = {row.row.clause: y + row.top for row in reversed(laid.rows)}
                if not any(t >= asked - 0.01 for t in by_clause.values()):
                    continue  # keep captions clear below an active top notice banner
            if not any(
                y + row.top + row.layout.boundingRect().bottom() > top + 0.01
                for row in laid.rows
            ):
                continue  # Skip only rows wholly above the clip edge.
            block = blocks.get(line.key)
            height = c._height(line, laid)
            if block and (offset or held is not None):
                height = min(height, block.height)
            placed.append(
                Block(
                    line,
                    c._line_left(line, width),
                    y,
                    height,
                    laid,
                    opacity=block.opacity if block else 1.0,
                )
            )
        p.staged_blocks = blocks
        p.staged_offset = offset
        c._stream.stage(
            StreamFrame.submit(
                tuple(placed),
                top=top,
                foot=PAD + c._view_height(),
                width=width,
                offset=offset,
            ),
            partial=p.partial,
        )

    def prepare_page(
        self, now: float, *, initial: bool, known: set[int] | None = None
    ) -> None:
        from polyglotic_desktop.ui_next.views.arrivals import ENTRY_GAP_PX

        c = self.canvas
        frame = Frame(
            following=lambda: c.view.scroll.following,
            sliding=c.owner.sliding,
            height=c.height(),
            gap=c._gap(),
            entry_gap=ENTRY_GAP_PX.value * c.view.text_size,
            paired=c.engine.style.paired_lines,
        )
        self.layout_time = now
        try:
            page = c._viewport.prepare(now, frame, initial=initial, known=known)
        finally:
            self.layout_time = None
        c.at_rest = c._rows_of(page)

    def layout_page(self, offset: float) -> Page:
        c = self.canvas
        buffer_above = TOP_BUFFER_CAPTIONS.value
        placed, measured = self.measure_positions(buffer_above=buffer_above)
        if offset and placed:
            placed = _scroll.extend_run_on(
                placed,
                c.lines_in_view(),
                c._height,
                c._view_height(),
                c._gap(),
                offset,
                buffer_above=buffer_above,
            )
        return c._page_of(placed, measured)

    def line_area(self, key: int) -> QRect | None:
        """Where line `key` was last drawn, with what's drawn just around its rows."""
        c = self.canvas
        for line, _, rect in c.owner.placed():
            if line.key == key:
                area = c._line_area(rect)
                bar = c.owner._interactions.line_actions_rect(line, rect).translated(
                    -c.pos()
                )
                return area.united(QRectF(bar)).toAlignedRect()
        return None

    def link_area(
        self, key: int, links: Collection[tuple[int, int]] | None = None
    ) -> QRect | None:
        """The smallest practical repaint containing a line's linked words."""
        c = self.canvas
        for line, laid, placed in c.owner.placed():
            if line.key != key:
                continue
            area = QRectF()
            first = True
            if c.marks is None:
                return None
            for row in laid.rows:
                linked = (
                    (start, end)
                    for start, end, mark in c.marks(line, row.index)
                    if mark.hasProperty(LINK_MARK)
                    and (
                        links is None
                        or (row.row.clause, int(mark.property(LINK_MARK))) in links
                    )
                )
                for start, end in linked:
                    for word in row.rectangles(start, end):
                        word.translate(placed.left(), placed.top() + row.top)
                        area = word if first else area.united(word)
                        first = False
            if first:
                return None
            # Curves and underlines can extend outside the glyph boxes.
            return area.adjusted(-4.0, -6.0, 4.0, 6.0).toAlignedRect()
        return None

    def shown_row(
        self, key: int, index: int, span: tuple[int, int] | None = None
    ) -> tuple[Line, LaidRow, QPointF] | None:
        """The drawn fragment of the row and span, with its top left."""
        return painted_row(
            (
                (line, laid, rect.topLeft())
                for line, laid, rect in self.canvas.owner.placed()
                if line.key == key
            ),
            index,
            span,
        )

    def row_of(self, key: int, clause: int, side: RowKind) -> LaidRow | None:
        """The drawn row of line `key` showing `clause` on `side`."""
        for line, laid, _ in self.canvas.owner.placed():
            if line.key == key:
                for row in laid.rows:
                    if (row.row.clause, row.row.kind) == (clause, side):
                        return row
        return None

    def char_at(self, row: LaidRow, origin: QPointF, pos: QPointF) -> int:
        """The character of `row` nearest `pos` - a drag needn't stay on it."""
        layout = row.layout
        lines = [layout.lineAt(i) for i in range(layout.lineCount())]
        if not lines:
            return 0
        text_line = next(
            (li for li in lines if pos.y() < origin.y() + li.y() + li.height()),
            lines[-1],
        )
        index = text_line.xToCursor(
            pos.x() - origin.x(), QTextLine.CursorPosition.CursorOnCharacter
        )
        return min(row.source_index(index), row.start + max(0, len(row.row.text) - 1))
