"""The line canvas shared by the live transcript and the archive.

Each surface keeps its own layouts. The heading, text width and appearance
can all differ from the caption window showing the same line.

Holds caption text. Never log it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt, QTimerEvent, Signal
from PySide6.QtGui import (
    QContextMenuEvent,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QPaintEvent,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QMenu, QWidget
from shiboken6 import isValid

from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.line_action_pill import BOOKMARK_TARGET
from polyglotic_desktop.ui_next.kit.line_actions import LocalKeys, SavedOccurrences
from polyglotic_desktop.ui_next.kit.line_actions import actions as declared_line_actions
from polyglotic_desktop.ui_next.line_bookmarks import LineBookmarkController
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_layout import (
    CaptionLayout,
    LaidLine,
    Mark,
)
from polyglotic_desktop.ui_next.render.caption_marks import Learner
from polyglotic_desktop.ui_next.render.caption_selection import (
    CharacterHit,
    Marked,
    word_rects,
)
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.surface_playback import SurfacePlaybackBinder
from polyglotic_desktop.ui_next.surfaces.canvas_actions import CanvasActions
from polyglotic_desktop.ui_next.surfaces.canvas_input import CanvasInput
from polyglotic_desktop.ui_next.surfaces.canvas_paint import CanvasPaint
from polyglotic_desktop.ui_next.surfaces.canvas_state import CanvasState
from polyglotic_desktop.ui_next.surfaces.canvas_types import (
    GAP,
    HEADING_GAP,
    HEADING_PX,
    LINES_LAID_OUT,
    PAD,
    SEARCH_JUMP_FLASH_MS,
    SELECTED,
    STYLE,
    WHEEL_STEP,
    YOU,
    CaptionSurface,
    TranscriptColors,
    _Heading,
    _style_for,
)
from polyglotic_desktop.ui_next.surfaces.canvas_types import (
    reduced_motion as _reduced_motion,
)
from polyglotic_desktop.ui_next.surfaces.transcript_controls import TranscriptScrollbar
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line, format_caption_time
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed
from polyglotic_desktop.ui_next.views.sentences import SentenceVocabulary, saved_key
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplay
from polyglotic_desktop.ui_next.views.transcript import Spot

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption.mark_feedback import MarkFeedback
    from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing
    from polyglotic_desktop.ui_next.views.word_actions import WordActions

__all__ = [
    "GAP",
    "HEADING_GAP",
    "HEADING_PX",
    "LINES_LAID_OUT",
    "PAD",
    "SEARCH_JUMP_FLASH_MS",
    "SELECTED",
    "STYLE",
    "WHEEL_STEP",
    "YOU",
    "CaptionLineCanvas",
    "CaptionSurface",
    "TranscriptColors",
    "_Heading",
    "_reduced_motion",
    "_style_for",
    "declared_line_actions",
    "word_rects",
]


class CaptionLineCanvas[Surface: CaptionSurface](QWidget):
    """Caption lines painted with the caption layout engine.

    This is the reusable line surface for the live transcript and its Saved
    view.  Window chrome, live-following policy, and the transcript model stay
    outside the canvas.
    """

    word_actions: WordActions | None = None
    mark_feedback: MarkFeedback | None = None
    engine: CaptionLayout
    copy_wanted = Signal(object, str)
    """A line's key and which of its rows to copy."""
    text_step = Signal(int)
    """Ctrl+wheel: the text a step bigger (1) or smaller (-1)."""
    scrolled = Signal()
    line_clicked = Signal(object)
    saved_changed = Signal()

    _mouse_anchor = canvas_host.HoldAttr[Anchor | None]("anchor")
    _mouse_sticky = canvas_host.HoldAttr[bool]("sticky")
    _mouse_hold_needs_reentry = canvas_host.HoldAttr[bool]("needs_reentry")

    def __init__(
        self,
        transcript: Surface,
        learner: Learner | None = None,
        you: SourceLabel | None = None,
        parent: QWidget | None = None,
        look: CaptionLook | None = None,
        saved_occurrences: SavedOccurrences | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        super().__init__(parent)
        self._local_keys = local_keys
        self.setObjectName("transcript_window.list")
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.transcript = transcript
        look = look or CaptionLook()
        self.colors = TranscriptColors.caption(look)
        self.learner = learner
        self.inspecting_saved_line = False
        self.you = you or SourceLabel("You", YOU)
        self.tone = (look.contrast, look.vibrance)
        """The caption windows' contrast and vibrance (`set_tone`)."""
        self.zone: tzinfo | None = None
        self.timestamp_mode: str = "local"
        self.session_started_at: datetime | None = None
        self.placed: list[tuple[Line, QRectF]] = []
        self.drawn: list[tuple[Line, LaidLine, QPointF]] = []
        self.said_now: dict[int, list[Words]] = {}
        self.source_color = ""
        self.hovered: Marked | None = None
        self.hovered_line: int | None = None
        self.editing: TranscriptEditing | None = None
        self.on_save_strip: Callable[[Line], object] | None = None
        self.on_drag_select: Callable[[int, int, int, int], object] | None = None
        self.line_editor: Callable[[int], None] | None = None
        self.marker_action: (
            Callable[[Line], tuple[str, Callable[[], None]] | None] | None
        ) = None
        self.anchor: Spot | None = None
        self.head: Spot | None = None
        self.shown = 0
        self.clock: Callable[[], float] = time.monotonic
        self.motion_reduced: Callable[[], bool] | None = None
        self._bookmarks = saved_occurrences or SavedOccurrences()
        self._saved_occurrences = self._bookmarks.entries
        self._state = CanvasState(self, look, learner, is_valid=isValid)
        self._paint = CanvasPaint(self, look, learner)
        self._actions = CanvasActions(self)
        self._input = CanvasInput(self)
        self._line_bookmarks = LineBookmarkController(
            self, self._bookmarks, self._state.bookmarks_changed
        )
        self.recorded_listen: Callable[[Line], bool] | None = None
        self.has_recorded_line: Callable[[Line], bool] | None = None
        self.is_recorded_playing: Callable[[Line], bool] | None = None
        self.line_for: Callable[[object], LineRef | None] = lambda _key: None
        self.archive_row_for: Callable[[LineRef], SessionLine | None] = lambda _ref: (
            None
        )
        self._playback = SurfacePlaybackBinder(
            self,
            lines=lambda: [ln for ln, _ in self.placed] or self.lines,
            saved=self._saved_occurrences,
            line_for=lambda: self.line_for,
            links_active=lambda: self._state.look.word_links is not WordLinks.OFF,
            apply_words=self._set_karaoke_words,
            changed=self._actions.place_line_actions,
        )
        self._line_karaoke = self._playback.karaoke
        self.line_marker: Callable[[Line], str] | None = None
        self.sentence_vocabulary: SentenceVocabulary | None = None
        self.bar = TranscriptScrollbar(self, self.colors.focus, self.colors.translation)
        self.bar.setObjectName("transcript_window.scrollbar")
        self.bar.setCursor(Qt.CursorShape.ArrowCursor)
        self.bar.valueChanged.connect(self._state.bar_moved)
        self.bar.sliderPressed.connect(self._input.gestures.scroll)
        self.bar.sliderReleased.connect(self._input.gestures.end_scroll)
        self.focused_line: int | None = None
        self.saved_only = False
        self.search_count_in_footer = False

    @property
    def _hover_hold(self) -> canvas_host.HoverHoldController:
        return self._state.hover_hold

    @property
    def lines(self) -> Sequence[Line]:
        """Lines currently exposed by this canvas, in transcript order."""
        lines = self.transcript.lines
        if self.saved_only:
            return tuple(
                self.editing.saved_line(line) if self.editing is not None else line
                for line in lines
                if self.is_bookmarked(line)
            )
        return lines

    def show_saved(self, saved: bool) -> None:
        """Switch between the complete transcript and its saved occurrences."""
        if saved == self.saved_only:
            return
        self._state.live_return_glide.stop()
        self._state.release_hover_hold(reentry=False)
        self.saved_only = saved
        self.anchor = self.head = None
        self.transcript.scroll.follow()
        self.focused_line = None
        self.update()
        self.scrolled.emit()

    @property
    def card(self) -> LookupCard | None:
        return self._state.card

    @card.setter
    def card(self, value: LookupCard | None) -> None:
        self._state.set_card(value)

    def _hold(self) -> None:
        self._state.hover_hold.hold()

    def let_go(self) -> None:
        self._state.hover_hold.let_go()

    def let_in(self) -> None:
        self._state.hover_hold.let_in()

    def _width(self) -> int:
        return max(1, self.width() - 2 * PAD - self.bar.width())

    def _scale(self) -> float:
        return self.transcript.text_size

    def _gap(self) -> float:
        return GAP * self._scale()

    def _laid(self, line: Line) -> LaidLine:
        return self.engine.laid(
            line, max(1, self._width() - style.px(BOOKMARK_TARGET)), self._scale()
        )

    def _height(self, line: Line) -> float:
        heading = self._paint.heading(line)
        return heading.height + HEADING_GAP * self._scale() + self._laid(line).height

    def _view_height(self) -> float:
        return max(1.0, self.height() - 2.0 * PAD)

    def changed(self) -> None:
        """The transcript changed: repaint, if what it shows did."""
        if self.transcript.revision != self._paint.drawn_revision:
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        with spans.span("transcript.paint"):
            # The scrollbar may obscure part of a complete widget repaint.
            partial = not self.visibleRegion().subtracted(event.region()).isEmpty()
            self._paint.paint(partial)

    @property
    def bursts(self) -> int:
        return self._paint.glide.bursts

    def is_bookmarked(self, line: Line) -> bool:
        return not line.live and saved_key(line) in self._saved_occurrences

    def _set_karaoke_words(self, words: dict[int, list[Words]]) -> None:
        if words != self.said_now:
            self.said_now = words
            self.update()

    @property
    def line_speaker(self) -> LineSpeaker | None:
        return self._playback.speaker

    @line_speaker.setter
    def line_speaker(self, speaker: LineSpeaker | None) -> None:
        self._playback.bind_speaker(speaker)

    def hasSelectedText(self) -> bool:
        return bool(self.selectedText())

    @property
    def say_it(self) -> SelectionReading | None:
        return self._playback.reader

    def use_say_it(self, reading: SelectionReading | None) -> None:
        self._playback.bind_reader(reading)

    # Polymorphic hooks overridden by ArchiveList.
    def _heading_time(self, at: datetime) -> datetime:
        return self._paint.heading_time(at)

    def _heading_stamp(self, at: datetime) -> str:
        local_dt = self._heading_time(at)
        if self.timestamp_mode == "local":
            return f"{local_dt:%H:%M:%S}"
        origin_raw = self.session_started_at or (
            self.lines[0].started_at if self.lines else None
        )
        origin_dt = self._heading_time(origin_raw) if origin_raw is not None else None
        return format_caption_time(
            local_dt,
            mode=self.timestamp_mode,
            origin=origin_dt,
            show_seconds=True,
            already_local=True,
        )

    def set_timestamp_mode(self, mode: str) -> None:
        mode = mode if mode in ("local", "elapsed", "both") else "local"
        if mode == self.timestamp_mode:
            return
        self.timestamp_mode = mode
        self._paint.headings.clear()
        self.update()

    def _show_you(self, line: Line) -> bool:
        return self._paint.show_you(line)

    def _align_top(self) -> bool:
        return self._paint.align_top()

    def _placed(self) -> list[Placed[Line]]:
        return self._paint.placed()

    def _words_said_now(self, line: Line) -> list[Words] | None:
        return self._paint.words_said_now(line)

    def line_at(self, y: float) -> Line | None:
        return self._actions.line_at(y)

    def _listening(self, line: Line) -> bool:
        return self._actions.listening(line)

    # Protocol hooks used by caption/word_actions.py.
    def _word_hit(self, pos: QPointF) -> CharacterHit | None:
        return self._input.word_hit(pos)

    def _save_rect(self, key: int) -> QRectF:
        return self._actions.save_rect(key)

    # Public cross-surface API.
    def marks(self, line: Line, row: int) -> Sequence[Mark]:
        return self._paint.marks(line, row)

    def learning_changed(self, what: str) -> None:
        self._state.learning_changed(what)

    def set_glass_surface(
        self,
        look: CaptionLook | None,
        colors: TranscriptColors | None = None,
        opacity: float = 1.0,
        *,
        display: SurfaceDisplay | None = None,
    ) -> None:
        self._state.set_glass_surface(look, colors, opacity, display=display)

    def set_display(self, display: SurfaceDisplay) -> None:
        self._state.set_display(display)

    def set_look(self, look: CaptionLook) -> None:
        self._state.set_look(look)

    def dictionary_ready(self) -> None:
        self._state.dictionary_ready()

    def scroll_by(self, dy: float) -> None:
        self._state.scroll_by(dy)

    def go_to_oldest(self) -> None:
        self._state.go_to_oldest()

    def show_caption(self, caption_id: CaptionId) -> bool:
        return self._state.show_caption(caption_id)

    def show_line(self, key: int, *, anchor: float = 0.0) -> bool:
        return self._state.show_line(key, anchor=anchor)

    def selectedText(self) -> str:
        return self._input.selectedText()

    def word_at(self, marked: Marked) -> WordAt | None:
        return self._input.word_at(marked)

    def sentence_save_state(self, key: int) -> bool | None:
        return self._actions.sentence_save_state(key)

    def toggle_sentence_save(self, key: int) -> bool:
        return self._actions.toggle_sentence_save(key)

    def menu_at(self, y: float) -> QMenu | None:
        return self._actions.menu_at(y)

    def line_menu(self, line: Line) -> QMenu:
        return self._actions.line_menu(line, declared_actions=declared_line_actions)

    def _line_key_label(self, key: str) -> str:
        keys = self._local_keys
        return keys.line_key_label(LineKey(key)) if keys is not None else ""

    def _source_label_name(self, label: object) -> str:
        return label.name if isinstance(label, SourceLabel) else ""

    def listen_line(self, line: Line) -> bool:
        return self._actions.listen_line(line)

    def save_line(self, line: Line) -> bool:
        return self._actions.save_line(line)

    # Qt event overrides.
    def timerEvent(self, event: QTimerEvent) -> None:
        self._state.timerEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._input.resizeEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._input.wheelEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        self._input.keyPressEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        return self._input.eventFilter(watched, event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._input.mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:
        self._input.leaveEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._input.hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._input.mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._input.mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self._input.mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        self._actions.contextMenuEvent(event)
