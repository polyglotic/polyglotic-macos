"""Rendering canvas for the live caption window.

Keep the same clipping boundary during a glide and at rest so a row
remains visible until it has scrolled completely out of view."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Collection, Sequence
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPoint, QRectF, Qt
from PySide6.QtGui import QGuiApplication, QPainter, QRegion
from PySide6.QtWidgets import QWidget

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption import (
    canvas_layout,
    canvas_paint,
    panel_paint,
)
from polyglotic_desktop.ui_next.caption.panel_paint import (  # noqa: F401 - public canvas imports
    ACCENT,
    BAND_ALPHA,
    BAND_HEIGHT,
    BAR_CONTRAST,
    DARK_DANGER,
    DOT_PX,
    GLYPH_PX,
    HIT_TESTED,
    HOVER_BLOCK_PAD_X,
    HOVER_BLOCK_PAD_Y,
    LABEL_CONTRAST,
    LIGHT_DANGER,
    LIGHT_EDGE,
    LIGHT_EDGE_ALPHA,
    LIGHT_SHADOW_ALPHA,
    LIGHT_SHADOW_WIDTH,
    LOADING_PERIOD,
    LOCK_SPOT_AROUND,
    LOCKED_ALPHA,
    MARK_LIT_ALPHA,
    MARK_THICK,
    MARK_TRACK_ALPHA,
    PANEL_RADIUS,
    TEXT,
    TEXT_DIM,
    UNTURNED,
    BarInk,
    PanelInsets,
    band_alpha,
    band_bottom_y,
    band_height,
    bar_ink,
    copies_exactly,
    dot_inks,
    draw_panel,
    paint_dots,
    paint_loading,
    panel_insets,
    panel_picture,
    shade,
    whose_captions,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render.caption_layout import (
    OWN_BAR_GAP_PX,
    CaptionLayout,
    Ink,
    LaidLine,
    Marks,
)
from polyglotic_desktop.ui_next.render.caption_selection import (
    CharacterHit,
    Marked,
    linked_with,  # noqa: F401 - public canvas import
)
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.render.stream_canvas import StreamCanvas, row_baseline
from polyglotic_desktop.ui_next.views.caption_viewport import (
    CaptionViewport,
    HeldFrame,
)
from polyglotic_desktop.ui_next.views.caption_viewport import row_key as _row_key
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    OWN_BAR_INSET_PX,
    PAINT_ERROR_LOG_INTERVAL_SEC,  # noqa: F401 - public canvas import
)
from polyglotic_desktop.ui_next.views.cards import Glide
from polyglotic_desktop.ui_next.views.placement import Size
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    PlacedBlock,
    RenderScene,
    RowKey,
    SceneOrchestrator,
)
from polyglotic_desktop.ui_next.views.scene_tripwire import SceneTripwire
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed
from polyglotic_desktop.ui_next.views.sentences import saved_key

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF, QRect, QTimer
    from PySide6.QtGui import QPaintEvent, QResizeEvent

    from polyglotic_desktop.core.listening.caption_model import Words

    CaptionWindow = Any

LINE_ACTION_BORDER, LINE_ACTION_MARGIN = 1, 2
MIN_PANEL = Size(220, 120)
_RECORD_DIAMETER = canvas_paint._RECORD_DIAMETER
AROUND = (-PAD, -6.0, PAD, 8.0)
HOVERED = canvas_paint.HOVERED
LINE_ACTION_SIDE = 22
SELECTED = canvas_paint.SELECTED


def bookmark_reserve() -> int:
    """Trailing width reserved for the resting bookmark."""
    return style.px(LINE_ACTION_SIDE) + 2 * (LINE_ACTION_MARGIN + LINE_ACTION_BORDER)


def high_contrast() -> bool:
    """Whether the learner asked Windows for high contrast."""
    hints = QGuiApplication.styleHints()
    preference = hints.accessibility().contrastPreference()
    return preference is Qt.ContrastPreference.HighContrast


def reduced_motion() -> bool:
    """Whether the learner turned Windows' animation effects off."""
    hints = QGuiApplication.styleHints()
    preference = hints.accessibility().motionPreference()
    return preference is Qt.MotionPreference.ReducedMotion


def shown_links(look: CaptionLook) -> WordLinks:
    """How `look`'s captions carry their ordinary paired word links."""
    return (
        WordLinks.OFF if look.word_link_coverage is LinkChoice.OFF else look.word_links
    )


type Page = list[tuple[Line, LaidLine, float]]


class Canvas(QWidget):
    """The window's captions and what's painted with them. Takes no mouse
    of its own: the window has it (resizing, moving, hovering)."""

    def __init__(
        self,
        window: CaptionWindow,
        view: CaptionLines,
        *,
        motion_reduced: Callable[[], bool],
    ) -> None:
        super().__init__(window)
        self.view = view
        self.ink = Ink()
        self.engine = CaptionLayout(lines_kept=view.keep)
        self.marks: Marks | None = None
        self.shown = 0
        self._pending_card = False
        self.painted_blocks: dict[int, PlacedBlock] = {}
        self.owner = window
        self._motion_reduced = motion_reduced
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.placed: list[tuple[Line, LaidLine, QRectF]] = []
        self.hovered: Marked | None = None
        self.hovered_line: int | None = None
        self.selection: Marked | None = None
        self.said_now: dict[int, list[Words]] = {}
        self.clear_top = float(PAD)
        self.mark_rect: QRect | None = None
        self.hover_time_rect: QRectF | None = None
        self.hover_time_text: str = ""
        self._stream = StreamCanvas()
        self._layout = canvas_layout.LayoutController(self)
        self._paint = canvas_paint.PaintController(self)
        self._viewport = CaptionViewport(
            layout_page=self._layout.layout_page,
            viewport_key=self._viewport_key,
            signature=self._signature,
            baseline=row_baseline,
        )
        self._tripwire = SceneTripwire()
        self._live_return_glide = canvas_host.LiveReturnGlide(
            self, on_step=self.update, before_start=self.finish_glide
        )
        self._live_return = self._live_return_glide.animation
        self._slid = False
        if window.card is not None:
            window.card.opened.connect(self._card_changed)
            window.card.closed.connect(self._card_changed)
        self.at_rest: dict[RowKey, float] = {}

    @property
    def _scene(self) -> SceneOrchestrator:
        return self._viewport.scene

    @property
    def _translation_expiry(self) -> QTimer:
        return self._layout.translation_expiry

    @property
    def _known(self) -> set[int] | None:
        return self._viewport.known

    @property
    def _glide_page(self) -> Page:
        return self._viewport.glide_page

    @property
    def _rest_page(self) -> Page:
        return self._viewport.rest_page

    def _width(self) -> int:
        return max(1, self.width() - 2 * PAD - bookmark_reserve())

    def _line_left(self, line: Line, width: int) -> float:
        if line.by_you and self.engine.style.own_right:
            return self.width() - width - OWN_BAR_GAP_PX - OWN_BAR_INSET_PX.value
        return PAD

    def _gap(self) -> float:
        return self.engine.style.caption_gap * self.view.text_size

    def _view_height(self) -> float:
        return max(1.0, self.height() - 2.0 * PAD)

    def scroll_to(self, key: int) -> None:
        self._live_return.stop()
        self._viewport.forget_glide_page()
        self.view.scroll.anchor = Anchor(key, 0.0)
        self._layout.place_lines(self.lines_in_view())

    def _card_changed(self) -> None:
        self.owner._hover_hold.on_card_changed()
        self._pending_card = (
            self.view.scroll.following and self.owner.card.holds_source(self.owner)
        )

    def hold_frame(self) -> None:
        self._live_return_glide.stop()
        page = [(line, laid, rect.top()) for line, laid, rect in self.placed]
        foot = PAD + self._view_height()
        if (
            page[-1][0].key != self.view.lines[-1].key
            or page[-1][1].height > self._view_height()
        ):
            foot = math.inf
        held = HeldFrame(page, self.painted_blocks, self._paint.painted_offset)
        if self._viewport.hold_frame(held, foot, self._gap()):
            self.update()

    def resume_live(self) -> None:
        if self._viewport.held:
            self._layout.prepare_page(self.owner.clock(), initial=False)

    def start_live_return(self) -> None:
        self._live_return_glide.start(
            self.view.scroll,
            self.lines_in_view(),
            self._height,
            self._view_height(),
            self._gap(),
            reduced_motion=self._motion_reduced(),
        )

    def lines_in_view(self) -> Sequence[Line]:
        return self.view.lines

    def _height(self, line: Line, laid: LaidLine | None = None) -> float:
        return self._layout.laid_line(line).height if laid is None else laid.height

    def rows_that_fit(self) -> float:
        text = self.view.text_size
        trans = (
            self.engine.style.translation_size
            if self.engine.style.translation_size is not None
            else text
        )
        mean = (text + trans) / 2 if self.view.target is not None else text
        row = self.engine.style.text_px * mean * 1.35
        return self._view_height() / row

    # -- painting ---------------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if event.oldSize().isValid() and event.oldSize() != event.size():
            self.finish_glide()
        if self._viewport.known is not None:
            self._layout.prepare_page(self.owner.clock(), initial=True)

    def paintEvent(self, event: QPaintEvent) -> None:
        p = self._paint
        p.dirty = QRectF(event.rect())
        p.partial = event.rect() != self.rect() or event.region() != QRegion(
            self.rect()
        )
        pending = self._stream.repair_pending
        try:
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                p.paint_frame(
                    painter,
                    is_high_contrast=high_contrast(),
                    mark_time=None if self._motion_reduced() else time.monotonic(),
                )
        except Exception as error:  # noqa: BLE001 - Qt paint boundary
            p.log_paint_failure(error)
            try:
                p.recover_paint()
            except Exception as recovery_error:  # noqa: BLE001 - Qt paint boundary
                p.log_paint_failure(recovery_error)
            if p.partial:
                self.update()
        else:
            if not self._stream.finish_paint(pending, self.update):
                return
            self.placed = p.staged_placed
            self.painted_blocks = p.staged_blocks
            p.painted_offset = p.staged_offset
            self.shown = p.staged_shown
            self.mark_rect = p.staged_mark
            self.hover_time_rect, self.hover_time_text = p.staged_time
            self.clear_top = self._stream.frame.top
            if self.hovered_line is not None:
                self.owner._layout.place_line_actions()
            fresh = (
                p.drawn_revision != self.view.revision
                or p.drawn_clear_top != self.clear_top
            )
            p.drawn_revision = self.view.revision
            p.drawn_clear_top = self.clear_top
            if fresh:
                Marked.follow_card(self.owner.card, self.owner, self.owner.word_at)
            if self._pending_card and self.placed:
                self._card_changed()

    def _saved(self, line: Line) -> bool:
        return saved_key(line) in self.owner._saved_occurrences

    def _signature(self) -> tuple[object, ...]:
        return self.view.revision, self.engine, self._viewport_key(), self.size()

    def _rows_of(self, shown: Page) -> dict[RowKey, float]:
        top = float(self.mapToGlobal(QPoint()).y())
        return {
            _row_key(line, row): top + y + row.top + row.layout.lineAt(0).y()
            for line, laid, y in shown
            for row in laid.rows
            if row.layout.lineCount()
        }

    def _viewport_key(self) -> tuple[object, ...]:
        return (
            self.owner.size(),
            self.owner.pos(),
            self.view.text_size,
            self.owner.choices.translation_size,
            self.engine.style.language_sizes,
            self.view.scroll.anchor,
            self.engine.style.flow,
        )

    def _reveal_wraps(self, page: Page, scene: RenderScene, *, moving: bool) -> Page:
        if scene.next_frame_at is None or not self.owner.sliding:
            return page
        return self._viewport.reveal(page, scene)

    @property
    def _wrap_fades(self) -> dict[RowKey, float | None]:
        now = self.owner.clock()
        return {
            k: r.start if now >= r.start else None
            for k, r in self._scene.reveals.items()
            if now < r.end
        }

    @property
    def glide(self) -> Glide:
        return self._scene.advance(self.owner.clock())

    def scroll_by(self, dy: float) -> None:
        if dy:
            self._layout.scroll_view_by(dy)
            self.view.scroll.sticky = not self.view.scroll.following

    def clear_retired(self, retired: Collection[int]) -> None:
        if not retired:
            return
        gone = set(retired)
        if self.hovered is not None and self.hovered.key in gone:
            self.hovered = None
        if self.hovered_line in gone:
            self.hovered_line = None
        if self.selection is not None and self.selection.key in gone:
            self.selection = None
        for key in gone:
            self._paint.held.pop(key, None)
            self.said_now.pop(key, None)
            self._layout.slots.slots.pop(key, None)

    def note_arrivals(self) -> None:
        self.clear_retired(self.view.retired)
        lines = self.lines_in_view()
        hold = self.owner._hover_hold
        if not lines and hold.active and hold.anchor == self.view.scroll.anchor:
            hold.release(reentry=False)
            self.view.scroll.follow()
        known = self._viewport.arrived(lines)
        now = self.owner.clock()
        if self.isVisible():
            if known is None and len(lines) > 1:
                self._viewport.hold()
                return
            initial = (
                known is None
                or self._paint.drawn_revision < 0
                or (not known and len(lines) > 1)
            )
            self._layout.prepare_page(now, initial=initial, known=known)

    @property
    def bursts(self) -> int:
        return self._scene.bursts

    @property
    def arriving(self) -> bool:
        return (
            self.owner.sliding
            and self._scene.snapshot(self.owner.clock()).next_frame_at is not None
        )

    def finish_glide(self) -> None:
        self._live_return_glide.stop()
        if self.arriving:
            self._scene.stop()
            self.update()

    def update_arrival_frame(self) -> bool:
        arriving = self.arriving
        if arriving or self._slid:
            self.update()
        self._slid = arriving
        return arriving

    def rest_rows(self, left: float | None = None) -> dict[RowKey, float]:
        return self._rows_of(self._layout.layout_page(left or 0.0))

    def _page_of(
        self, placed: list[Placed[Line]], measured: dict[int, LaidLine]
    ) -> Page:
        return [
            (
                item.line,
                measured.get(item.line.key) or self._layout.laid_line(item.line),
                PAD + item.top,
            )
            for item in placed
        ]

    def _line_area(self, rect: QRectF) -> QRectF:
        return rect.adjusted(
            -rect.left(), AROUND[1], self.width() - rect.right(), AROUND[3]
        )

    # -- words under the mouse --------------------------------------------------------

    def hit(self, pos: QPointF) -> CharacterHit | None:
        return self._stream.hit(pos)

    def _locked_parts(self) -> panel_paint.LockParts | None:
        owner = self.owner
        host = owner.host
        if not owner.locked or (host is not None and host.columns[-1:] != [owner]):
            return None
        return panel_paint.locked_parts(self.size(), self.font(), owner.unlock_keys)

    def lock_spot(self) -> QRect | None:
        parts = self._locked_parts()
        return panel_paint.lock_spot(parts, self.rect()) if parts else None
