"""Rendering canvas for the live caption window.

Keep the same clipping boundary during a glide and at rest so a row
remains visible until it has scrolled completely out of view."""

import logging
import math
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QPainter,
    QPaintEvent,
    QPicture,
    QRegion,
    QResizeEvent,
    QTextLine,
)
from PySide6.QtWidgets import QWidget

from polyglotic_desktop.core.learning.levels import LinkChoice
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.display import (
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import spans, trace
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption import panel_paint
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
from polyglotic_desktop.ui_next.caption_layout import (
    LINK_MARK,
    OWN_BAR_GAP_PX,
    CaptionLayout,
    Ink,
    LaidLine,
    LaidRow,
    Marks,
    painted_char_under,
    painted_row,
    reserve_translation_space,
)
from polyglotic_desktop.ui_next.caption_marks import link_colour
from polyglotic_desktop.ui_next.caption_paint import (
    MARK_RADIUS,
    paint_marked_pill,
    paint_said_now,
)
from polyglotic_desktop.ui_next.caption_selection import (
    PADDING,
    CharacterHit,
    Marked,
    held_words,
    linked_with,
    word_rects,
)
from polyglotic_desktop.ui_next.caption_surface import PAD
from polyglotic_desktop.ui_next.selection_reading import SAID_NOW
from polyglotic_desktop.ui_next.views import scroll as _scroll
from polyglotic_desktop.ui_next.views.arrivals import (
    ENTRY_GAP_PX,
    OLDER_ALPHA,
    OLDER_TRANSLATION_ALPHA,
    older_alphas,
    visible_ink,
)
from polyglotic_desktop.ui_next.views.caption_viewport import (
    CaptionViewport,
    Frame,
    TranslationSlot,
    TranslationSlots,
)
from polyglotic_desktop.ui_next.views.caption_viewport import (
    row_key as _row_key,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_PANEL,
    LIGHT_PLAYING,
    LIGHT_SAVED,
    CaptionLook,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CaptionLines,
    Line,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    OWN_BAR_INSET_PX,
    PAINT_ERROR_LOG_INTERVAL_SEC,
    TOP_BUFFER_CAPTIONS,
    TRANSLATION_WAIT_SEC,
)
from polyglotic_desktop.ui_next.views.cards import Glide
from polyglotic_desktop.ui_next.views.contrast import (
    contrast_alpha,
)
from polyglotic_desktop.ui_next.views.lab import (
    OLDER_STEPS,
    by_place,
    ink_between,
    newness,
)
from polyglotic_desktop.ui_next.views.placement import Size
from polyglotic_desktop.ui_next.views.scene_orchestrator import (
    RenderScene,
    RowKey,
    SceneOrchestrator,
)
from polyglotic_desktop.ui_next.views.scene_tripwire import SceneTripwire
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed, Scroll
from polyglotic_desktop.ui_next.views.sentences import saved_key

if TYPE_CHECKING:
    CaptionWindow = Any

log = logging.getLogger(__name__)

LINE_ACTION_BORDER, LINE_ACTION_MARGIN = 1, 2
"""The hover Save/Copy pill's border and its margin around the buttons, in
px. The buttons' corners are the pill's (`MARK_RADIUS`) less both, so the
curves run together: 3 px, on the interface's scale. They were 4, off it
(the UI lab's design check)."""

MIN_PANEL = Size(320, 120)
"""At 100 % text size: the width holds the hover band, so it grows with
the text size (`least_size`); the height holds captions, at their own."""
_RECORD_DIAMETER = 10  # Logical pixels inside the rounded panel corner.
AROUND = (-PAD, -6.0, PAD, 8.0)
"""How far around a line's rows what's drawn with it reaches: a hovered
word's highlight, a dotted mark under its last row."""
HOVERED = QColor(255, 255, 255, 46)
"""Behind the word under the mouse, on a dark panel - on a light
one (Paper's) the same in black (`shade`): white there was invisible."""
LINE_ACTION_SIDE = 22
"""Side length of each hover Save/Copy icon button at 100% text size, in px."""


def bookmark_reserve() -> int:
    """Trailing width reserved for the resting bookmark."""
    return style.px(LINE_ACTION_SIDE) + 2 * (LINE_ACTION_MARGIN + LINE_ACTION_BORDER)


SELECTED = QColor(124, 156, 255, 90)
"""Behind a phrase being dragged across."""


def high_contrast() -> bool:
    """Whether the learner asked Windows for high contrast (Qt's contrast
    preference): then no caption steps back."""
    hints = QGuiApplication.styleHints()  # held: its accessibility() is its child
    preference = hints.accessibility().contrastPreference()
    return preference is Qt.ContrastPreference.HighContrast


def reduced_motion() -> bool:
    """Whether the learner turned Windows' animation effects off (Qt's
    motion preference, from `SPI_GETCLIENTAREAANIMATION` on Windows): then
    the listening mark stands still."""
    hints = QGuiApplication.styleHints()  # held: its accessibility() is its child
    preference = hints.accessibility().motionPreference()
    return preference is Qt.MotionPreference.ReducedMotion


def shown_links(look: CaptionLook) -> WordLinks:
    """How `look`'s captions carry their ordinary paired word links."""
    return (
        WordLinks.OFF if look.word_link_coverage is LinkChoice.OFF else look.word_links
    )


type Page = list[tuple[Line, LaidLine, float]]


def _baseline(row: LaidRow) -> float:
    return row.layout.lineAt(0).y() if row.layout.lineCount() else 0.0


class Canvas(QWidget):
    """The window's captions and what's painted with them. Takes no mouse
    of its own: the window has it (resizing, moving, hovering)."""

    def __init__(
        self,
        window: "CaptionWindow",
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
        self._drawn_revision = -1
        self._drawn_clear_top = -1.0
        self.owner = window
        self._motion_reduced = motion_reduced
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.placed: list[tuple[Line, LaidLine, QRectF]] = []
        """The lines the last paint drew, laid out, and where."""
        self.hovered: Marked | None = None
        """The word under the mouse: drawn behind, with its word links."""
        self.hovered_line: int | None = None
        """The caption block under the mouse: drawn with a soft tint behind it."""
        self.selection: Marked | None = None
        """A phrase being dragged across."""
        self._held: dict[int, list[Words]] = {}
        """The words the window's selection holds in the lines being drawn
        (`CaptionWindow.held`), by line key - drawn behind them."""
        self.said_now: dict[int, list[Words]] = {}
        """The word being read aloud (Say it), by line key."""
        self.clear_top = float(PAD)
        """Top clip edge of the last paint (PAD, below the hover band, or a notice)."""
        self.mark_rect: QRect | None = None
        self.hover_time_rect: QRectF | None = None
        self.hover_time_text: str = ""
        self._dirty = QRectF()
        """What the paint under way was asked to draw: lines outside it are
        placed, not painted (a hovered word repaints its line alone)."""
        self._last_paint_failure = -math.inf
        self._panel_kept: panel_paint.PanelCache | None = None
        """The panel's picture and what it was drawn for (`_panel`)."""
        self._viewport = CaptionViewport(
            layout_page=self._layout_page,
            viewport_key=self._viewport_key,
            signature=self._signature,
            baseline=_baseline,
        )
        self._tripwire = SceneTripwire()
        self._live_return = QVariantAnimation(self)
        self._live_return.setDuration(360)
        self._live_return.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._live_return.valueChanged.connect(lambda _value: self.update())
        self._slid = False
        """Something slid at the last frame: the next paints it at rest."""
        self._slots = TranslationSlots()
        self._translation_expiry = QTimer(self, singleShot=True)
        self._translation_expiry.setTimerType(Qt.TimerType.PreciseTimer)
        self._translation_expiry.timeout.connect(self._close_translation_gaps)
        self.at_rest: dict[RowKey, float] = {}
        """Rest positions from the last arrival or completed frame."""

    @property
    def _scene(self) -> SceneOrchestrator:
        return self._viewport.scene

    @property
    def _translation_slots(self) -> dict[int, TranslationSlot]:
        return self._slots.slots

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
        # On right-aligned lines the bookmark lives on the left instead.
        if line.by_you and self.engine.style.own_right:
            return self.width() - width - OWN_BAR_GAP_PX - OWN_BAR_INSET_PX.value
        return PAD

    def _gap(self) -> float:
        return self.engine.style.caption_gap * self.view.text_size

    def _view_height(self) -> float:
        return max(1.0, self.height() - 2.0 * PAD)

    def place_lines(
        self, lines: Sequence[Line], height: Callable[[Line], float] | None = None
    ) -> list[Placed[Line]]:
        """Place the view's lines using this canvas's height and caption spacing."""
        return self.view.scroll.placed(
            lines,
            self._height if height is None else height,
            self._view_height(),
            self._gap(),
        )

    def scroll_to(self, key: int) -> None:
        self._live_return.stop()
        self.view.scroll.anchor = Anchor(key, 0.0)
        self.place_lines(self.lines_in_view())

    def scroll_bar_metrics(self) -> tuple[int, int, int]:
        """Return (maximum, value, page) for the vertical scroll bar in all modes."""
        lines = self.lines_in_view()
        if not lines:
            return 0, 0, 1
        # Placement may release or move the anchor. Report the position requested.
        anchor = self.view.scroll.anchor
        return _scroll.caption_bar_metrics(
            lines, self.place_lines(lines), anchor, self._height, self._view_height()
        )

    def _scroll_view_by(self, dy: float) -> None:
        """Scroll towards older lines for positive ``dy``."""
        scroll = self.view.scroll
        origin = None
        if scroll.following:
            if (
                self._live_return.state() == QAbstractAnimation.State.Running
                and self.placed
            ):
                line, _, rect = self.placed[0]
                # The animation is interruptible from the row the learner sees.
                origin = Placed(line, rect.top() - PAD)
            else:
                placed, _ = self._measure_positions()
                if placed:
                    origin = placed[0]
        self._live_return.stop()
        scroll.scroll_by(
            dy,
            self.lines_in_view(),
            self._height,
            self._view_height(),
            self._gap(),
            origin=origin,
        )
        self._prepare_page(self.owner.clock(), initial=True)
        self.update()

    def start_live_return(self) -> None:
        """Sweep from the held viewport to the live bottom in one short move."""
        if self._motion_reduced() or not self.isVisible():
            return
        if self.view.scroll.following:
            return
        shown = self.place_lines(self.lines_in_view())
        if not shown:
            return
        first = shown[0]
        lines = self.lines_in_view()
        start = lines.index(first.line)
        remaining = lines[start:]
        height = sum(self._height(line) for line in remaining)
        gap = max(0, len(remaining) - 1) * self._gap()
        distance = first.top + height + gap - self._view_height()
        if distance > 1:
            self.finish_glide()
            self._live_return.setStartValue(distance)
            self._live_return.setEndValue(0.0)
            self._live_return.start()

    def lines_in_view(self) -> Sequence[Line]:
        """The caption lines this canvas can scroll through."""
        return self.view.lines

    def _all_placed(self) -> list[tuple[Line, LaidLine, QRectF]]:
        """Every caption drawn in the window and where (what a hover or a
        click finds)."""
        return self.owner.placed()

    def _height(self, line: Line, laid: LaidLine | None = None) -> float:
        """How much further down `line` takes the text: its height."""
        if laid is None:
            laid = self._laid(line)
        return laid.height

    def _laid(self, line: Line) -> LaidLine:
        width = self._width()
        laid = self.laid_at(line, width)
        if self.height() <= MIN_PANEL.height:
            # A language's preferred face can make one glyph taller than
            # the entire panel at maximum zoom. Fit the newest source row.
            for row in reversed(laid.rows):
                count = row.layout.lineCount()
                if row.row.kind is RowKind.ORIGINAL and count:
                    glyph = row.layout.lineAt(count - 1).naturalTextRect().height()
                    if glyph > self.height():
                        laid = self.engine.laid(
                            line,
                            width,
                            self.view.text_size,
                            fit=(self.height() - 1) / glyph,
                        )
                    break
        return self._reserve_translation(line, laid)

    def _reserve_translation(self, line: Line, laid: LaidLine) -> LaidLine:
        """Reserve height until the translation fills the slot or the wait ends."""
        single = len({row.clause for row in line.rows}) == 1
        if (
            self.view.target is None
            or not self.owner.look.show_original
            or (single and not self.owner.look.preview)
            or self._untranslated(line)
        ):
            return laid
        flow = self.engine.style.flow
        shared = laid.poured and (single or (flow is not None and flow.share))
        self._translation_size()  # another size or look: slots forgotten
        translated = {
            row.clause for row in line.rows if row.kind is RowKind.TRANSLATION
        }
        now = self.owner.clock()
        reserved = self._slots.reserve(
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
            newest=self.view.lines[-1].key if self.view.lines else line.key,
            now=now,
            wait=TRANSLATION_WAIT_SEC.value,
            shared=shared,
            height=laid.height,
            room=lambda: min(
                self._translation_room(), max(0.0, self._view_height() - laid.height)
            ),
            reduced_motion=self._motion_reduced(),
        )
        if reserved is None:
            return laid
        if reserved.deadline:
            self._schedule_translation_expiry(now)
        if reserved.height is not None and reserved.height > laid.height:
            height = reserved.height
            return replace(laid, height=height, breaks=(*laid.breaks[:-1], height))
        if reserved.spaces:
            return reserve_translation_space(laid, reserved.spaces)
        return laid

    def _close_translation_gaps(self) -> None:
        self.update()
        self._prepare_page(self.owner.clock(), initial=False)
        self._schedule_translation_expiry(self.owner.clock())

    def _schedule_translation_expiry(self, now: float) -> None:
        """Wake at the next deadline, then repaint each frame of the collapse."""
        if self.view.target is None or not self.owner.look.show_original:
            return
        ms = self._slots.next_expiry(now, self._motion_reduced())
        if ms is None:
            return
        if (
            not self._translation_expiry.isActive()
            or ms < self._translation_expiry.remainingTime()
        ):
            self._translation_expiry.start(ms)

    def _untranslated(self, line: Line) -> bool:
        """With a second target, even speech in the first gets a translation."""
        return self.owner._second() is None and set(line.heard) == {self.view.target}

    def _translation_room(self) -> float:
        """Measure once per size on demand, including descenders."""
        return self._slots.room(self._probe_room)

    def _translation_size(self) -> None:
        """At another size or look, what was kept for the last one goes:
        the source heights and slots kept for translations awaited, and the
        room measured."""
        view = self.view
        self._slots.style(
            (
                view.text_size,
                self.engine.style,
                view.target,
                self.owner._second(),
                self._width(),
            )
        )

    def _probe_room(self) -> float:
        view = self.view
        target = view.target
        if target is None or not view.sources:
            return 0.0
        source = next(iter(view.sources))
        probe = CaptionLines(
            (source,),
            target,
            keep=2,
            second=self.owner._second(),
            options=self.owner._options(),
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
            tall.append(self.laid_at(line, self._width()).height)
        return max(0.0, tall[1] - tall[0])

    # -- measuring at a width --------------------------------------------------------

    def laid_at(self, line: Line, width: int) -> LaidLine:
        return self.engine.laid(line, width, self.view.text_size)

    def rows_that_fit(self) -> float:
        """About how many rows of text the window shows at its text sizes -
        a row the mean of what was said's and its translation's."""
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
            self._prepare_page(self.owner.clock(), initial=True)

    def paintEvent(self, event: QPaintEvent) -> None:
        self._dirty = QRectF(event.rect())
        try:
            with QPainter(self) as painter:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                self._paint_frame(painter)
        except Exception as error:  # noqa: BLE001 - Qt paint boundary
            self._log_paint_failure(error)
            try:
                self._recover_paint()
            except Exception as recovery_error:  # noqa: BLE001 - Qt paint boundary
                self._log_paint_failure(recovery_error)
            if not QRegion(self.rect()).subtracted(event.region()).isEmpty():
                self.update()  # Qt clipped this event to only part of the canvas.
        else:
            fresh = (
                self._drawn_revision != self.view.revision
                or self._drawn_clear_top != self.clear_top
            )
            self._drawn_revision = self.view.revision
            self._drawn_clear_top = self.clear_top
            if fresh:  # what's drawn changed: an open card's word, as it is now
                self.owner.follow_card()

    def _paint_frame(self, painter: QPainter) -> None:
        with spans.span("caption_window.paint"):
            trace.tracer().painted()  # what was put in a view shows now
            self._paint_panel(painter)
            self._paint_saved_marks(painter)
            self.hover_time_rect, self.hover_time_text = self.owner.paint_hover_time(
                painter, self.placed, self.ink
            )
            if self.owner.band_shown:
                self._paint_band(painter)
            elif self.owner.record_button.isChecked():
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#ff5050"))
                painter.drawEllipse(
                    PANEL_RADIUS, PANEL_RADIUS, _RECORD_DIAMETER, _RECORD_DIAMETER
                )

    def _paint_saved_marks(self, painter: QPainter) -> None:
        """A saved caption's filled bookmark in the reserved trailing gutter,
        drawn at rest too; the hovered one's
        is the bar's own. Unsaved captions draw none."""
        self.owner.paint_saved_marks(painter, self.placed, self._saved)

    def _saved(self, line: Line) -> bool:
        return saved_key(line) in self.owner._saved_occurrences

    def _log_paint_failure(self, error: Exception) -> None:
        canvas = self.owner.canvas  # one limit for the window
        now = self.owner.clock()
        if now - canvas._last_paint_failure < PAINT_ERROR_LOG_INTERVAL_SEC.value:
            return
        canvas._last_paint_failure = now
        site = error.__traceback__
        assert site is not None
        while site.tb_next is not None:
            site = site.tb_next
        code = site.tb_frame.f_code
        # The exception message and traceback source can include caption text.
        log.error(
            "Caption paint failed with %s at %s:%d in %s",
            type(error).__name__,
            Path(code.co_filename).name,
            site.tb_lineno,
            code.co_name,
        )

    def _recover_paint(self) -> None:
        """Replace the failed frame with a clean panel and the drawable captions."""
        self.placed = []
        self.mark_rect = None
        self.shown = 0
        owner = self.owner
        with QPainter(self) as painter:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_SourceOver
            )
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            try:
                self._panel(painter, 0, self.height())
            except Exception as error:  # noqa: BLE001 - keep drawing captions
                self._log_paint_failure(error)
            top = float(PAD)
            bottom = PAD + self._view_height()
            scroll = Scroll()
            # Leave room for the toolbar without retrying its paint.
            if owner.band_shown:
                top = max(top, band_bottom_y(owner.look.background) + 1.0)
            top = max(top, owner.notice_foot())
            scroll.anchor, scroll.sticky = (
                self.view.scroll.anchor,
                self.view.scroll.sticky,
            )
            height = max(0.0, bottom - top)
            painter.setClipRect(
                QRectF(0, top, self.width(), height), Qt.ClipOperation.IntersectClip
            )
            self.clear_top = top
            width = self._width()
            layouts: dict[int, LaidLine] = {}

            def measure(line: Line) -> float:
                if line.key in layouts:
                    return layouts[line.key].height
                try:
                    laid = self.engine.laid(line, width, self.view.text_size)
                except Exception as error:  # noqa: BLE001 - skip an undrawable caption
                    self._log_paint_failure(error)
                    return 0.0
                layouts[line.key] = laid
                return laid.height

            for item in scroll.placed(
                self.lines_in_view(), measure, height, self._gap()
            ):
                line = item.line
                laid = layouts.get(line.key)
                if laid is None:
                    continue
                at = QPointF(self._line_left(line, width), top + item.top)
                # Only copy a caption once all of its drawing has succeeded.
                picture = QPicture()
                try:
                    with QPainter(picture) as record:
                        record.setRenderHint(QPainter.RenderHint.TextAntialiasing)
                        self.engine.paint(record, line, laid, at, self.ink)
                except Exception as error:  # noqa: BLE001 - skip an undrawable caption
                    self._log_paint_failure(error)
                    continue
                painter.drawPicture(QPointF(), picture)
                self.placed.append(
                    (line, laid, QRectF(at.x(), at.y(), width, laid.height))
                )
            self.shown = len(self.placed)

    def _panel(self, painter: QPainter, top: float, bottom: float) -> None:
        owner = self.owner
        self._panel_kept = panel_paint.paint_panel(
            painter,
            self.rect(),
            top,
            bottom,
            owner.look,
            owner.bar,
            owner.inner_sides(),
            self._panel_kept,
            hovered=owner.band_shown or owner.hovered,
            hit_tested=not owner.locked,
            dragging=owner.host is not None and owner.host.dragging,
        )

    def forget_panel(self) -> None:
        """The panel's picture let go (the window hidden): drawn again when
        it shows."""
        self._panel_kept = None

    def _measure_positions(
        self, *, buffer_above: int = 0
    ) -> tuple[list[Placed[Line]], dict[int, LaidLine]]:
        """Keep each layout used to measure the scroll so it can be drawn."""
        measured: dict[int, LaidLine] = {}
        lines = self.lines_in_view()

        def height(line: Line) -> float:
            if line.key not in measured:
                measured[line.key] = self._laid(line)
            return self._height(line, measured[line.key])

        placed = self.place_lines(lines, height)
        if self.view.scroll.following and len(placed) == 1 and placed[-1].top < 0:
            view_height = self._view_height()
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
                placed, lines, height, self._gap(), buffer_above
            )
        return placed, measured

    def _forget_glide_page(self) -> None:
        self._viewport.forget_glide_page()

    def _signature(self) -> tuple[object, ...]:
        return self.view.revision, self.engine, self._viewport_key(), self.size()

    def _list_positions(self, scene: RenderScene) -> tuple[Page, float]:
        returning = self._live_return.state() == QAbstractAnimation.State.Running
        page, drawn, moved = self._viewport.positions(
            scene,
            travel=float(self._live_return.currentValue()) if returning else 0.0,
            sliding=self.owner.sliding,
            edge=PAD,
        )
        self.shown = len(page)
        return self._reveal_wraps(drawn, scene, moving=bool(moved)), moved

    def _paint_panel(self, painter: QPainter) -> None:
        owner = self.owner
        view = self.view
        width = self._width()
        listening = owner.mark_showing
        self._panel(painter, 0, self.height())
        asked = owner.notice_foot()
        foot = PAD + self._view_height()
        now = owner.clock()
        scene = self._scene.snapshot(now)
        blocks = {b.key: b for b in scene.blocks} if owner.sliding else {}
        shown, offset = self._list_positions(scene)
        # Clip at the same edge both at rest and during a glide.
        top_edge = owner.band_bottom() + 1.0 if owner.band_shown else float(PAD)
        if not owner.band_shown and owner.record_button.isChecked():
            top_edge = max(top_edge, PANEL_RADIUS + _RECORD_DIAMETER + 1.0)
        top = max(top_edge, asked)
        self.clear_top = top
        if owner.sliding:
            self._tripwire.check(
                scene,
                now=now,
                top=top,
                foot=foot,
                following=view.scroll.following,
                bursts=self._scene.bursts,
            )
        painter.save()
        painter.setClipRect(
            QRectF(0, top, self.width(), max(0.0, foot - top)),
            Qt.ClipOperation.IntersectClip,
        )
        self.placed = []
        whole = self._dirty.contains(QRectF(self.rect()))  # a part: its lines
        assert self.ink.panel is not None
        older, older_translation = older_alphas(
            high_contrast(),
            view.scroll.following,
            (
                contrast_alpha(self.ink.original.name(), self.ink.panel, OLDER_ALPHA),
                contrast_alpha(
                    self.ink.translation.name(),
                    self.ink.panel,
                    OLDER_TRANSLATION_ALPHA,
                ),
            ),
        )
        # Rank confirmed lines in display order. Keys identify lines across joins.
        places: dict[int, int] = {}
        for line in reversed(self.lines_in_view()):
            if not line.provisional:
                places[line.key] = len(places)
                if len(places) >= OLDER_STEPS:
                    break
        chosen = owner.held.selection
        self._held = held_words((ln for ln, _, _ in shown), chosen) if chosen else {}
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
            at = QPointF(self._line_left(line, width), y)
            alpha = translation = 1.0
            place = places.get(line.key, OLDER_STEPS)
            if not line.provisional and place > 0:
                new = newness(owner.age_of(line.key, now))
                new = max(new, by_place(place))
                alpha = ink_between(older, new)
                translation = ink_between(older_translation, new) / alpha
            ink = self.ink
            if alpha < 1.0 or translation != 1.0:
                ink = replace(self.ink, alpha=alpha, translation_alpha=translation)
            correction = owner.correction_colour(line.key, now, ink.original)
            if correction is not None:  # a quiet correction
                ink = replace(ink, correction=correction)
            block = blocks.get(line.key)
            height = self._height(line, laid)
            if block and offset:
                height = min(height, block.height)
            rect = QRectF(at.x(), at.y(), width, height)
            if whole or self._dirty.intersects(
                self._line_area(rect)
            ):  # else outside what this paint redraws: placed, not painted
                link_fades = owner.link_fades(line)
                highlighted = (
                    line.key in self._held
                    or line.key in self.said_now
                    or (self.hovered is not None and self.hovered.key == line.key)
                    or (self.selection is not None and self.selection.key == line.key)
                )
                part = height < laid.height - 0.01
                opacity = block.opacity if block else 1.0
                if opacity < 1 or part:
                    painter.save()
                    painter.setOpacity(painter.opacity() * opacity)
                if part:
                    painter.setClipRect(
                        QRectF(0.0, y, float(self.width()), height),
                        Qt.ClipOperation.IntersectClip,
                    )
                saved = self._saved(line)
                if saved or (self.hovered_line == line.key and not owner.locked):
                    panel_paint.paint_line_tint(
                        painter, rect, self.width(), owner.look, owner.bar, saved=saved
                    )
                if highlighted:
                    self._paint_marked(painter, line, laid, at)
                fades = None
                if offset and y < top:
                    pairs: dict[int, tuple[float, float]] = {}
                    for row in laid.rows:
                        start = y + row.top
                        end = start + row.layout.boundingRect().height()
                        clause = row.row.clause
                        first, last = pairs.get(clause, (start, end))
                        pairs[clause] = min(first, start), max(last, end)
                    fades = {
                        clause: visible_ink(first, last, top)
                        for clause, (first, last) in pairs.items()
                        if last - offset <= top
                    }
                self.engine.paint(
                    painter,
                    line,
                    laid,
                    at,
                    ink,
                    self.marks,
                    pair_opacity=fades or None,
                    link_fades=link_fades,
                )
                if opacity < 1 or part:
                    painter.restore()
            self.placed.append((line, laid, rect))
        painter.restore()
        if not view.lines:
            panel_paint.paint_empty(
                painter,
                self.size(),
                self.font(),
                owner.look,
                owner.source,
                owner.label.name,
                owner.capture_message,
                listening,
            )
        self.mark_rect = (
            panel_paint.paint_mark(
                painter,
                self.height(),
                view.text_size,
                owner.look,
                None if self._motion_reduced() else time.monotonic(),
            )
            if listening
            else None
        )
        if parts := self._locked_parts():
            panel_paint.paint_locked(
                painter, parts, owner.bar, owner.look.background, owner.unlock_keys
            )
        if self.hovered_line is not None:
            owner._sync_line_actions()

    def _rows_of(self, shown: Page) -> dict[RowKey, float]:
        """Screen positions by caption, clause, side and visual line."""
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
        """Project the scheduled reveals onto the shared local line layouts."""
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
            self._scroll_view_by(dy)
            self.view.scroll.sticky = not self.view.scroll.following

    def note_replacements(self, update: CaptionUpdate) -> None:
        self._viewport.note_replacements(self.view.lines, update)

    def note_arrivals(self) -> None:
        lines = self.lines_in_view()
        known = self._viewport.arrived(lines)
        now = self.owner.clock()
        if self.isVisible():
            if known is None and len(lines) > 1:
                # The initial transcript can arrive while dictionaries are loading.
                self._viewport.hold()
                return
            # An empty window already painted is ready for live arrivals.
            initial = (
                known is None
                or self._drawn_revision < 0
                or (not known and len(lines) > 1)
            )
            self._prepare_page(now, initial=initial, known=known)

    def _prepare_page(
        self, now: float, *, initial: bool, known: set[int] | None = None
    ) -> None:
        frame = Frame(
            following=lambda: self.view.scroll.following,
            sliding=self.owner.sliding,
            height=self.height(),
            gap=self._gap(),
            entry_gap=ENTRY_GAP_PX.value * self.view.text_size,
            paired=self.engine.style.paired_lines,
        )
        page = self._viewport.prepare(now, frame, initial=initial, known=known)
        self.at_rest = self._rows_of(page)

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
        self._live_return.stop()
        if self.arriving:
            self._scene.stop()
            self.update()

    def update_arrival_frame(self) -> bool:
        """Schedule the active frame, including one last frame after the glide."""
        arriving = self.arriving
        if arriving or self._slid:
            # Repaint at rest if the last tick fell between paints.
            # Otherwise the newest rows can stay below the clip.
            if self.placed:
                y = max(
                    0,
                    math.floor(
                        min(r.top() for _, _, r in self.placed)
                        - abs(self._scene.motion(self.owner.clock()).px)
                        - PAD
                    ),
                )
                self.update(0, y, self.width(), self.height() - y)
            else:
                self.update()
        self._slid = arriving
        return arriving

    def rest_rows(self, left: float | None = None) -> dict[RowKey, float]:
        return self._rows_of(self._layout_page(left or 0.0))

    def _layout_page(self, offset: float) -> Page:
        buffer_above = TOP_BUFFER_CAPTIONS.value
        placed, measured = self._measure_positions(buffer_above=buffer_above)
        if offset and placed:
            placed = _scroll.extend_run_on(
                placed,
                self.lines_in_view(),
                self._height,
                self._view_height(),
                self._gap(),
                offset,
                buffer_above=buffer_above,
            )
        return self._page_of(placed, measured)

    def _page_of(
        self, placed: list[Placed[Line]], measured: dict[int, LaidLine]
    ) -> Page:
        """Draw positions and the layouts already measured, including run-on rows."""
        return [
            (
                item.line,
                measured.get(item.line.key) or self._laid(item.line),
                PAD + item.top,
            )
            for item in placed
        ]

    def _line_area(self, rect: QRectF) -> QRectF:
        return rect.adjusted(
            -rect.left(), AROUND[1], self.width() - rect.right(), AROUND[3]
        )

    def _paint_marked(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        """Behind the words selected (`CaptionWindow.held`), the hovered
        word and a phrase being dragged out: a soft highlight - under the
        text, so its word links and marks still show; and the hovered
        word's word links - it and its counterpart in the link's colour
        (links "On hover", and on hover with Colours or Arrows)."""
        painter.setPen(Qt.PenStyle.NoPen)
        light = self.owner.look.background == LIGHT_PANEL
        selected = QColor(LIGHT_SAVED) if light else SELECTED
        painter.setBrush(selected)
        for box in word_rects(laid, self._held.get(line.key, ())):
            painter.drawRoundedRect(box.translated(at), MARK_RADIUS, MARK_RADIUS)
        if said := self.said_now.get(line.key):
            paint_said_now(
                painter,
                at,
                word_rects(laid, said),
                QColor(LIGHT_PLAYING) if light else SAID_NOW,
            )
        hovered_tint = (
            QColor(LIGHT_PLAYING) if light else shade(self.owner.bar, HOVERED.alpha())
        )
        for marked, color in ((self.hovered, hovered_tint), (self.selection, selected)):
            if marked is not None and marked.key == line.key:
                self._fill(painter, laid, at, marked, color)
        hovered = self.hovered
        look = self.owner.look
        if (
            hovered is None
            or hovered.key != line.key
            or shown_links(look) is WordLinks.OFF
        ):
            return
        hidden = self.owner.marks.hidden_links(line)
        for partner, link in linked_with(line, hovered):
            if (line.rows[partner.row].clause, link) in hidden:
                continue
            tint = QColor(link_colour(self.owner.marks.panel, link, line.key))
            tint.setAlphaF(0.4)
            self._fill(painter, laid, at, partner, hovered_tint if light else tint)

    @staticmethod
    def _fill(
        painter: QPainter, laid: LaidLine, at: QPointF, marked: Marked, color: QColor
    ) -> None:
        paint_marked_pill(painter, laid, at, marked, color, padding=PADDING)

    # -- words under the mouse -----------------------------------------------------------

    def line_area(self, key: int) -> QRect | None:
        """Where line `key` was last drawn, with what's drawn just around its
        rows (a hovered word's highlight, dots under a row): what a change
        to that line alone repaints. None if it wasn't drawn."""
        for line, _, rect in self._all_placed():
            if line.key == key:
                area = self._line_area(rect)
                bar = self.owner._line_actions_rect(line, rect).translated(-self.pos())
                return area.united(QRectF(bar)).toAlignedRect()
        return None

    def link_area(
        self, key: int, links: Collection[tuple[int, int]] | None = None
    ) -> QRect | None:
        """The smallest practical repaint containing a line's linked words.

        It also spans the gap between linked rows, which contains an arrow.
        Unlinked words on either side are deliberately excluded.
        """
        for line, laid, placed in self._all_placed():
            if line.key != key:
                continue
            area = QRectF()
            first = True
            if self.marks is None:
                return None
            for row in laid.rows:
                linked = (
                    (start, end)
                    for start, end, mark in self.marks(line, row.index)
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

    def hit(self, pos: QPointF) -> CharacterHit | None:
        """The character under `pos`: its line, row, the row's top left
        (in the canvas) and its index in the row's text - or None."""
        if pos.y() < self.clear_top:
            return None  # under the band: not drawn
        # Run-on captions can share a line pair. Keep looking in the next
        # eligible caption if the first one did not paint a character here.
        return painted_char_under(
            (
                (line, laid, rect.topLeft())
                for line, laid, rect in self._all_placed()
                if rect.top() <= pos.y() < rect.bottom()
            ),
            pos,
        )

    def shown_row(
        self, key: int, index: int, span: tuple[int, int] | None = None
    ) -> tuple[Line, LaidRow, QPointF] | None:
        """The drawn fragment of the row and span, with its top left."""
        return painted_row(
            (
                (line, laid, rect.topLeft())
                for line, laid, rect in self._all_placed()
                if line.key == key
            ),
            index,
            span,
        )

    def row_of(self, key: int, clause: int, side: RowKind) -> LaidRow | None:
        """The drawn row of line `key` showing `clause` on `side`."""
        for line, laid, _ in self._all_placed():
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

    def _paint_band(self, painter: QPainter) -> None:
        panel_paint.paint_band(
            painter, self.owner.look, self.width(), self.owner.inner_sides()
        )

    def _locked_parts(self) -> panel_paint.LockParts | None:
        owner = self.owner
        host = owner.host
        if not owner.locked or (host is not None and host.columns[-1:] != [owner]):
            return None
        return panel_paint.locked_parts(self.size(), self.font(), owner.unlock_keys)

    def lock_spot(self) -> QRect | None:
        parts = self._locked_parts()
        return panel_paint.lock_spot(parts, self.rect()) if parts else None
