"""The line canvas shared by the live transcript and the archive.

Each surface keeps its own layouts. The heading, text width and appearance
can all differ from the caption window showing the same line.

Holds caption text. Never log it.
"""

import bisect
import contextlib
import re
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import (
    QBasicTimer,
    QEvent,
    QObject,
    QPointF,
    QRectF,
    Qt,
    QTimerEvent,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QContextMenuEvent,
    QCursor,
    QFont,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.core.learning.vocabulary import Changed, Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import RowKind, WordLinks
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ui_next import glyphs, reading_lines, style
from polyglotic_desktop.ui_next.above_all import to_rect
from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.caption.selection import transcript_bounds
from polyglotic_desktop.ui_next.caption_layout import (
    LINK_MARK,
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
    Mark,
    Marks,
    painted_char_under,
    painted_row,
)
from polyglotic_desktop.ui_next.caption_marks import (
    CaptionMarks,
    Learner,
    Panel,
)
from polyglotic_desktop.ui_next.caption_paint import paint_said_now, paint_saved_mark
from polyglotic_desktop.ui_next.caption_selection import (
    CaptionDetails,
    CharacterHit,
    Marked,
    linked_with,
    marked_from_hit,
    word_at_for_surface,
    word_rects,
)
from polyglotic_desktop.ui_next.copying import (
    say_copied,
    selection_menu,
)
from polyglotic_desktop.ui_next.languages import (
    spoken_names,
)
from polyglotic_desktop.ui_next.line_action_pill import BOOKMARK_TARGET, LineActionPill
from polyglotic_desktop.ui_next.line_actions import (
    LINE_ACTION_ICON_PX,
    LineActionKey,
    LocalKeys,
    SavedOccurrences,
    add_to_menu,
    by_key,
    listen_action,
    order_line_actions,
)
from polyglotic_desktop.ui_next.line_actions import (
    actions as declared_line_actions,
)
from polyglotic_desktop.ui_next.line_bookmarks import LineBookmarkController
from polyglotic_desktop.ui_next.line_karaoke import (
    LineSpeaker,
    canvas_has_recording,
    canvas_listen_line,
)
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.surface_playback import SurfacePlaybackBinder
from polyglotic_desktop.ui_next.transcript_controls import (
    TranscriptScrollbar,
    heading_dot_x,
    paint_heading_dot,
)
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.card_window_defaults import VIEW_GRACE_SEC
from polyglotic_desktop.ui_next.views.contrast import _mix
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.panels import link_text_colours
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.scroll import (
    Anchor,
    Placed,
    Scroll,
    scroll_bar_metrics,
)
from polyglotic_desktop.ui_next.views.sentence_links import (
    effective_word_links,
    word_links_active,
)
from polyglotic_desktop.ui_next.views.sentence_playback import target_for_line
from polyglotic_desktop.ui_next.views.sentences import (
    SentenceVocabulary,
    line_sentence,
    saved_key,
)
from polyglotic_desktop.ui_next.views.tone import vibrant
from polyglotic_desktop.ui_next.views.transcript import (
    FOCUSED_LINE_ALPHA,
    Spot,
    match_spans,
    selected_spans,
    selected_text,
)
from polyglotic_desktop.ui_next.word_links_control import (
    paint_hovered_link_arcs,
    paint_hovered_links,
    paint_hovered_word,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing


PAD = 16
GAP = 14
HEADING_GAP = 3
HEADING_PX = 12
SELECTED = 0.35
WHEEL_STEP = 60
LINES_LAID_OUT = 300
STYLE = CaptionStyle(
    text_px=16.0,
    row_gap=2.0,
    clause_gap=5.0,
    weight=QFont.Weight.Normal,
    own_right=True,
)
YOU = "#7c9cff"


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def _style_for(look: CaptionLook) -> CaptionStyle:
    """The transcript type with the learner's reading-line and word-link choices."""
    links = word_links_active(look)
    return replace(
        STYLE,
        link_room=links,
        arrows=links and look.word_links is WordLinks.ARROWS,
        reading_lines=frozenset(look.reading_lines),
        reading_share=reading_lines.SHARES[look.reading_size],
        reading_past=look.reading_past,
        respelling_past=look.respelling_past,
        reading_system=look.reading_system,
        japanese_reading=look.japanese_reading,
    )


@dataclass(frozen=True, slots=True)
class TranscriptColors:
    background: str = "#11151d"
    surface: str = "#181d27"
    surface_2: str = "#1f2532"
    surface_3: str = "#232b3a"
    border: str = "#2a3140"
    text: str = "#e9ecf1"
    dim: str = "#a3abb9"
    translation: str = "#f2c14e"
    faint: str = "#8c95a5"
    accent: str = "#e9ecf1"
    accent_text: str = "#11151d"
    success: str = "#6fcf97"
    focus: str = "#ff8fbe"
    marker: str = "#5c2440"
    light: bool = False

    @classmethod
    def caption(cls, look: CaptionLook) -> "TranscriptColors":
        return cls(
            background=look.background,
            text=look.original,
            translation=look.translation,
            light=QColor(look.background).lightnessF() > 0.5,
        )

    def readable(self, color: str) -> QColor:
        """A bright colour as it reads on this theme."""
        found = QColor(color)
        return found.darker(170) if self.light else found

    @classmethod
    def of(cls, theme: style.Theme) -> "TranscriptColors":
        """The colours of a window theme."""
        return cls(
            background=theme["BG"],
            surface=theme["SURFACE"],
            surface_2=theme["SURFACE_2"],
            surface_3=theme["SURFACE_3"],
            border=theme["BORDER"],
            text=theme["TEXT"],
            dim=theme["TEXT_DIM"],
            translation=theme["WARNING"],
            faint=theme["TEXT_FAINT"],
            accent=theme["ACCENT"],
            accent_text=theme["ACCENT_TEXT"],
            success=theme["SUCCESS"],
            focus=theme["FOCUS"],
            marker=theme["MARKER"],
            light=not theme.dark,
        )


@dataclass(frozen=True, slots=True)
class _Heading:
    """A line's heading laid out: what it says, and its layout."""

    said: tuple[object, ...]
    layout: QTextLayout
    height: float
    you: tuple[int, int] | None
    dot: tuple[float, str] | None = None


class CaptionSurface(Protocol):
    @property
    def lines(self) -> Sequence[Line]: ...

    @property
    def scroll(self) -> Scroll: ...

    @property
    def revision(self) -> int: ...

    @property
    def text_size(self) -> float: ...

    @property
    def search_pattern(self) -> re.Pattern[str] | None: ...

    @property
    def captions(self) -> CaptionDetails: ...

    def go_live(self) -> None: ...


class CaptionLineCanvas[Surface: CaptionSurface](QWidget):
    """Caption lines painted with the caption layout engine.

    This is the reusable line surface for the live transcript and its Saved
    view.  Window chrome, live-following policy, and the transcript model stay
    outside the canvas.
    """

    copy_wanted = Signal(object, str)
    """A line's key and which of its rows to copy."""
    text_step = Signal(int)
    """Ctrl+wheel: the text a step bigger (1) or smaller (-1)."""
    scrolled = Signal()
    line_clicked = Signal(object)
    saved_changed = Signal()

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
        self._translucent_background = False
        self._panel_opacity = 1.0
        self._theme_colors: TranscriptColors | None = None
        self.transcript = transcript
        look = look or CaptionLook()
        self._look = look
        self.colors = TranscriptColors.caption(look)
        self.learner = learner
        self._saved_word_marks = CaptionMarks(learner)
        self._sync_link_marks(look)
        self.inspecting_saved_line = False
        self.you = you or SourceLabel("You", YOU)
        self.tone = (look.contrast, look.vibrance)
        """The caption windows' contrast and vibrance (`set_tone`)."""
        self.zone: tzinfo | None = None
        self._readings = reading_lines.sources(learner) if learner else None
        initial_style = _style_for(look)
        initial_readings = (
            self._readings(
                look.reading_past, look.respelling_past, look.japanese_reading
            )
            if self._readings is not None
            else None
        )
        self.engine = CaptionLayout(
            initial_style,
            lines_kept=LINES_LAID_OUT,
            readings=initial_readings,
        )
        self.placed: list[tuple[Line, QRectF]] = []
        self.drawn: list[tuple[Line, LaidLine, QPointF]] = []
        self._card: LookupCard | None = None
        self.said_now: dict[int, list[Words]] = {}
        self.source_color: str = ""
        self.hovered: Marked | None = None
        self._hovered_link: Marked | None = None
        self.hovered_line: int | None = None
        self._hover_pause_enabled = True
        self._hover_suppressed = False
        self._holding = False
        self._mouse_anchor: Anchor | None = None
        self._mouse_sticky = False
        self._mouse_hold_needs_reentry = False
        self._hold_timer = QBasicTimer()
        self._pill: LineActionPill | None = None
        self.editing: TranscriptEditing | None = None
        self.on_save_strip: Callable[[Line], object] | None = None
        self.on_drag_select: Callable[[int, int, int, int], object] | None = None
        self.line_editor: Callable[[int], None] | None = None
        self.marker_action: (
            Callable[[Line], tuple[str, Callable[[], None]] | None] | None
        ) = None
        self.anchor: Spot | None = None
        self.head: Spot | None = None
        self._gestures = gestures.Gestures[None]()
        self.shown = 0
        self._drawn_revision = -1
        self._headings: OrderedDict[int, _Heading] = OrderedDict()
        self._floor_scope: tuple[object, ...] = ()
        self._floor_tops: dict[int, float] = {}
        self._formats: dict[tuple[str, str], QTextCharFormat] = {}
        self._syncing = False
        self._bookmarks = saved_occurrences or SavedOccurrences()
        self._saved_occurrences = self._bookmarks.entries
        self._line_bookmarks = LineBookmarkController(
            self, self._bookmarks, self._bookmarks_changed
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
            links_active=lambda: (
                self._look is not None and self._look.word_links is not WordLinks.OFF
            ),
            apply_words=self._set_karaoke_words,
            changed=self._place_line_actions,
        )
        self._line_karaoke = self._playback.karaoke
        self.line_marker: Callable[[Line], str] | None = None
        self.sentence_vocabulary: SentenceVocabulary | None = None
        self.bar = TranscriptScrollbar(self, self.colors.focus, self.colors.translation)
        self.bar.setObjectName("transcript_window.scrollbar")
        self.bar.setCursor(Qt.CursorShape.ArrowCursor)
        self.bar.valueChanged.connect(self._bar_moved)
        self.bar.sliderPressed.connect(self._gestures.scroll)
        self.bar.sliderReleased.connect(self._gestures.end_scroll)
        self.focused_line: int | None = None
        self.saved_only = False
        self.search_count_in_footer = False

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
        self.release_hover_hold(reentry=False)
        self.saved_only = saved
        self.anchor = self.head = None
        self.transcript.scroll.follow()
        self.focused_line = None
        self.update()
        self.scrolled.emit()

    @property
    def card(self) -> LookupCard | None:
        return self._card

    @card.setter
    def card(self, value: LookupCard | None) -> None:
        if (old := self._card) is value:
            return
        if old is not None and isValid(old):
            for sig in (old.opened, old.closed):
                with contextlib.suppress(RuntimeError, TypeError):
                    sig.disconnect(self._on_card_changed)
        self._card = value
        if value is not None and isValid(value):
            value.opened.connect(self._on_card_changed)
            value.closed.connect(self._on_card_changed)

    def _can_hover_hold(self) -> bool:
        return self._hover_pause_enabled and not (
            self.saved_only or self._hover_suppressed
        )

    def _card_keeps_hold(self) -> bool:
        card = self._card
        return card is not None and isValid(card) and card.holds_source(self)

    def _hold_on_words(self, on_words: bool) -> None:
        if not (self._gestures.selecting or on_words) or not self._can_hover_hold():
            self._mouse_hold_needs_reentry = False
            if self._holding:
                self.let_go()
            return
        self._hold()

    def _hold(self) -> None:
        if not self._can_hover_hold() or self._mouse_hold_needs_reentry:
            return
        self._holding = True
        self._hold_timer.stop()
        if self.transcript.scroll.following and self._mouse_anchor is None:
            self._hold_view()

    def _hold_view(self) -> None:
        scroll = self.transcript.scroll
        if self.placed:
            first = (self.placed[0][0].key, self.placed[0][1].top() - PAD)
        elif placed := self._placed():
            first = (placed[0].line.key, placed[0].top)
        else:
            return
        self._mouse_sticky = scroll.sticky
        self._mouse_anchor = scroll.anchor = Anchor(*first)
        scroll.sticky = True

    def let_go(self) -> None:
        self._holding = self._mouse_hold_needs_reentry = False
        if self._mouse_anchor is not None and not self._card_keeps_hold():
            self._hold_timer.start(round(VIEW_GRACE_SEC.value * 1000), self)

    @property
    def hover_hold_pending(self) -> bool:
        return self._hold_timer.isActive()

    def flush_hover_hold(self) -> None:
        if self._hold_timer.isActive():
            self.timerEvent(QTimerEvent(self._hold_timer.timerId()))

    def timerEvent(self, event: QTimerEvent) -> None:
        if event.timerId() == self._hold_timer.timerId():
            self.let_in()
        else:
            super().timerEvent(event)

    def let_in(self) -> None:
        self._holding = False
        self._hold_timer.stop()
        if self._card_keeps_hold():
            return
        anchor, self._mouse_anchor = self._mouse_anchor, None
        if anchor is not None and not self._hover_suppressed:
            self._mouse_hold_needs_reentry = True
            scroll = self.transcript.scroll
            if scroll.anchor == anchor:
                scroll.sticky = self._mouse_sticky
                scroll.follow()
                self.update()
                self.scrolled.emit()

    def release_hover_hold(
        self, *, restore_sticky: bool = True, reentry: bool = True
    ) -> None:
        self._holding = False
        self._hold_timer.stop()
        anchor, self._mouse_anchor = self._mouse_anchor, None
        if restore_sticky and anchor is not None:
            self.transcript.scroll.sticky = self._mouse_sticky
        if reentry:
            self._mouse_hold_needs_reentry = True

    def take_hover_hold(self) -> tuple[bool, bool] | None:
        self._hold_timer.stop()
        self._holding = False
        held, self._mouse_anchor = self._mouse_anchor, None
        if held is not None and self.transcript.scroll.anchor == held:
            return True, self._mouse_sticky
        return None

    def _on_card_changed(self) -> None:
        if not isValid(self):
            return
        if self._card_keeps_hold():
            self._hold_timer.stop()
            if self._can_hover_hold() and self.transcript.scroll.following:
                self._hold_view()
        elif not (self._holding or self.hover_hold_pending) and self._mouse_anchor:
            self.let_go()

    def clear_hover(self) -> None:
        changed = any((self.hovered, self._hovered_link, self.hovered_line is not None))
        self.hovered = self._hovered_link = self.hovered_line = None
        if self._pill is not None and self._pill.isVisible():
            self._pill.hide()
        if self._card is not None and isValid(self._card):
            self._card.dismiss_for(self)
        if changed:
            self.setToolTip("")
            self.update()

    def set_hover_suppressed(self, suppressed: bool) -> None:
        self._hover_suppressed = suppressed
        if suppressed:
            self.clear_hover()
            if self.cursor().shape() == Qt.CursorShape.PointingHandCursor:
                self.setCursor(Qt.CursorShape.ArrowCursor)

    # -- measuring --------------------------------------------------------------------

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
        heading = self._heading(line)
        return heading.height + HEADING_GAP * self._scale() + self._laid(line).height

    def _view_height(self) -> float:
        return max(1.0, self.height() - 2.0 * PAD)

    def _heading(self, line: Line) -> _Heading:
        px = max(8, round(HEADING_PX * min(self._scale(), 1.6)))
        said = (
            line.started_at,
            line.by_you,
            line.label,
            line.label_color,
            line.heard,
            line.respoken,
            px,
            self.you,
            self.line_marker(line) if self.line_marker is not None else "",
        )
        found = self._headings.get(line.key)
        if found is not None and found.said == said:
            self._headings.move_to_end(line.key)
            return found
        found = self._headings[line.key] = self._lay_heading(line, said, px)
        if len(self._headings) > LINES_LAID_OUT:
            self._headings.popitem(last=False)
        return found

    def _heading_time(self, at: datetime) -> datetime:
        return at.astimezone(self.zone)

    def _show_you(self, line: Line) -> bool:
        return line.by_you

    def _lay_heading(self, line: Line, said: tuple[object, ...], px: int) -> _Heading:
        time = self._heading_time(line.started_at)
        parts = [f"{time:%H:%M:%S}"]
        you = None
        dot_at: int | None = None
        at = len(parts[0])
        if line.label:
            dot_at = at + 3 if line.label_color else None
            label_part = f"    {line.label}" if line.label_color else line.label
            parts.append(label_part)
            label_start = at + 3 + (4 if line.label_color else 0)
            at += 3 + len(label_part)
            if self._show_you(line):
                you = (label_start, at)
        elif self._show_you(line):
            at += 3
            you = (at, at + len(self.you.name))
            parts.append(self.you.name)
            at = you[1]
        if line.respoken:  # said again by the learner, for its app
            words = _tr("re-spoken")
            parts.append(words)
            at += 3 + len(words)
        heard = spoken_names(str(lang) for lang in line.heard if lang)
        if heard:
            parts.append(heard)
            at += 3 + len(heard)
        mark = said[-1]
        if isinstance(mark, str) and mark:
            parts.append(mark)
        font = QFont()
        font.setFamilies(style.UI_FAMILIES)
        font.setPixelSize(px)
        layout = QTextLayout(" · ".join(parts), font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(option)
        layout.setCacheEnabled(True)
        layout.beginLayout()
        text_line = layout.createLine()
        text_line.setLineWidth(100_000)
        text_line.setPosition(QPointF(0, 0))
        layout.endLayout()
        dot = (
            (heading_dot_x(text_line, dot_at), line.label_color)
            if dot_at is not None and line.label_color
            else None
        )
        return _Heading(said, layout, text_line.height(), you, dot)

    # -- marks, drawn at paint time -----------------------------------------------------

    def marks(self, line: Line, row: int) -> Sequence[Mark]:
        """Underline deck words in the inspected line, word links, and search matches."""
        found: list[Mark] = []
        if self.inspecting_saved_line and self.focused_line == line.key:
            found.extend(self._saved_word_marks(line, row))
        elif (
            self._saved_word_marks.word_links in (WordLinks.COLOURS, WordLinks.ARROWS)
            and row < len(line.rows)
            and line.rows[row].links
        ):
            found.extend(
                mark
                for mark in self._saved_word_marks(line, row)
                if mark[2].hasProperty(LINK_MARK)
            )
        search = self.transcript.search_pattern
        if search is not None and row < len(line.rows):
            marker = self._format("match", self.colors.marker)
            found += [
                (a, b, marker) for a, b in match_spans(line.rows[row].text, search)
            ]
        return found

    def _format(self, kind: str, color: str) -> QTextCharFormat:
        found = self._formats.get((kind, color))
        if found is None:
            found = QTextCharFormat()
            if kind == "match":
                found.setBackground(QColor(color))
            else:
                found.setForeground(self.colors.readable(color))
            self._formats[(kind, color)] = found
        return found

    def _vivid(self, color: str) -> str:
        """`color` at the caption windows' vibrance."""
        return vibrant(color, self.tone[1])

    def _bookmarks_changed(self) -> None:
        self.saved_changed.emit()
        self._place_line_actions()
        self.update()

    def learning_changed(self, what: str) -> None:
        """Refresh supported reading, word-link, and saved-sentence presentation."""
        if self._saved_word_marks.learning_changed(what) and (
            self.inspecting_saved_line
            or self._saved_word_marks.word_links is not WordLinks.OFF
        ):
            self.update()
        # a sentence unsaved elsewhere (the Words page, its caption window):
        # its line's bookmark empty again
        if what == Changed.SENTENCES.value:
            self._line_bookmarks.learning_changed()
        style = self.engine.style
        if what in (Changed.STATUSES.value, Changed.LEVEL.value) and (
            style.follows_known
        ):
            self._lay_out_again(style)

    def _sync_link_marks(self, look: CaptionLook) -> None:
        self._saved_word_marks.set_look(
            effective_word_links(look),
            Panel(
                self.colors.background,
                self.colors.text,
                self.colors.translation,
                self._panel_opacity,
                look.vibrance,
            ),
            coverage=look.word_link_coverage,
        )

    def set_glass_surface(
        self,
        look: CaptionLook | None,
        colors: TranscriptColors | None = None,
        opacity: float = 1.0,
    ) -> None:
        self._translucent_background = look is not None and colors is not None
        self._panel_opacity = opacity if self._translucent_background else 1.0
        self.setAttribute(
            Qt.WidgetAttribute.WA_OpaquePaintEvent, not self._translucent_background
        )
        if self._translucent_background and look is not None and colors is not None:
            self._theme_colors, self.colors, self._look = None, colors, look
            self.tone = (look.contrast, look.vibrance)
        elif colors is not None:
            self._theme_colors = self.colors = colors
        self._sync_link_marks(self._look)
        self._formats.clear()
        self.bar._saved_ink = QColor(self.colors.focus)
        self.bar._search_ink = QColor(self.colors.translation)
        self.bar.update()
        self._place_line_actions()
        self.update()

    def set_look(self, look: CaptionLook) -> None:
        """Apply reading lines, tone, and word-link settings from ``look``."""
        changed = look != self._look
        self._look = look
        self.set_tone(look)
        self._sync_link_marks(look)
        self.set_reading(look)
        if changed:
            self.update()

    def set_reading(self, look: CaptionLook) -> None:
        """The caption windows' reading lines, here too: pinyin above
        Chinese, its size, and every word or only the words past what the
        learner knows (decision 0155)."""
        style = _style_for(look)
        if style != self.engine.style:
            self._lay_out_again(style)

    def set_tone(self, look: CaptionLook) -> None:
        """Use the caption surface and ink inside the themed window."""
        tone = (look.contrast, look.vibrance)
        if self._translucent_background:
            return
        colors = self._theme_colors or TranscriptColors.caption(look)
        if (tone, colors) != (self.tone, self.colors):
            self.tone, self.colors = tone, colors
            self._sync_link_marks(self._look)
            self._formats.clear()
            self._place_line_actions()
            self.update()

    def dictionary_ready(self) -> None:
        """The dictionary's word split is read: lines laid out before it
        without their pinyin are laid out again with it."""
        if self.engine.style.reading_lines:
            self._lay_out_again(self.engine.style)

    def _lay_out_again(self, style: CaptionStyle) -> None:
        readings = (
            self._readings(
                style.reading_past, style.respelling_past, style.japanese_reading
            )
            if self._readings
            else None
        )
        self.engine = CaptionLayout(style, lines_kept=LINES_LAID_OUT, readings=readings)
        self.update()

    # -- what shows ---------------------------------------------------------------------

    def changed(self) -> None:
        """The transcript changed: repaint, if what it shows did."""
        if self.transcript.revision != self._drawn_revision:
            self.update()

    def _align_top(self) -> bool:
        return self.saved_only

    def _placed(self) -> list[Placed[Line]]:
        scroll = self.transcript.scroll
        mouse_held = (
            self._mouse_anchor is not None and scroll.anchor == self._mouse_anchor
        )
        placed = scroll.placed(
            self.lines,
            self._height,
            self._view_height(),
            self._gap(),
            align_top=self._align_top(),
        )
        if mouse_held and scroll.anchor is not None:
            self._mouse_anchor = scroll.anchor
        if not scroll.following or self.saved_only or not placed:
            self._floor_scope = ()
            self._floor_tops.clear()
            return placed
        scope = (
            id(self.transcript),
            self._width(),
            self._scale(),
            self._view_height(),
            self.transcript.search_pattern,
        )
        if scope != self._floor_scope:
            self._floor_scope = scope
            self._floor_tops = {item.line.key: item.top for item in placed}
            return placed
        gap = self._gap()
        limit = float("inf")
        adjusted: list[Placed[Line]] = []
        for item in reversed(placed):
            top = min(item.top, self._floor_tops.get(item.line.key, item.top))
            if limit < float("inf"):
                top = min(top, limit - self._height(item.line) - gap)
            adjusted.append(Placed(item.line, top) if top != item.top else item)
            limit = top
        adjusted.reverse()
        self._floor_tops = {item.line.key: item.top for item in adjusted}
        return adjusted

    def paintEvent(self, event: QPaintEvent) -> None:
        with spans.span("transcript.paint"):
            self._paint()

    def _own_right(self, line: Line) -> bool:
        return line.by_you and self.engine.style.own_right

    def _heading_x(self, line: Line, heading: _Heading) -> float:
        if self._own_right(line):
            return PAD + self._width() - heading.layout.lineAt(0).naturalTextWidth()
        return float(PAD)

    def _paint(self) -> None:
        colors = self.colors
        lines = self.lines
        placed = self._placed()
        painter = QPainter(self)
        if not self._translucent_background:
            painter.fillRect(self.rect(), QColor(colors.background))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.save()
        painter.setClipRect(QRectF(0, PAD, self.width(), self._view_height()))
        colour_original, colour_translation = link_text_colours(self._look)
        ink = Ink(
            QColor(colors.text),
            QColor(colors.translation),
            QColor(colors.faint),
            panel=colors.background,
            panel_opacity=self._panel_opacity,
            contrast=self.tone[0],
            reading_colour=self._look.reading_colour,
            reading=(
                QColor(self._look.reading_custom) if self._look.reading_custom else None
            ),
            readings_in_link_colours=self._look.readings_in_link_colours,
        ).with_link_text_colours(
            colour_original=colour_original,
            colour_translation=colour_translation,
        )
        width = self._width()
        self.placed, self.drawn = [], []
        for item in placed:
            line = item.line
            right = self._own_right(line)
            heading = self._heading(line)
            top = PAD + item.top
            laid = self._laid(line)
            rows_top = top + heading.height + HEADING_GAP * self._scale()
            at = QPointF(PAD + (width - laid.width if right else 0.0), rows_top)
            rect = QRectF(PAD, top, width, rows_top - top + laid.height)
            row_ink = ink
            if self.focused_line == line.key or self.hovered_line == line.key:
                tint = QColor(colors.focus)
                if self.focused_line == line.key:
                    tint.setAlphaF(FOCUSED_LINE_ALPHA.value)
                else:
                    # A solid, quieter tint keeps text readable even on thin glass.
                    bg = _mix(
                        colors.background, colors.text, FOCUSED_LINE_ALPHA.value / 2
                    )
                    tint = QColor(bg)
                    row_ink = replace(ink, panel=bg, panel_opacity=1.0)
                painter.fillRect(rect.adjusted(-PAD / 2, -2, PAD / 2, 2), tint)
            heading_x = self._heading_x(line, heading)
            painter.setPen(QColor(colors.faint))
            heading.layout.draw(
                painter, QPointF(heading_x, top), self._heading_marks(heading)
            )
            if heading.dot is not None:
                paint_heading_dot(
                    painter,
                    heading_x + heading.dot[0],
                    top,
                    heading.height,
                    self.colors.readable(heading.dot[1]),
                )
            target = self.hovered or self._hovered_link
            partners = []
            if target is not None and target.key == line.key:
                partners = self._hovered_partners(line, target)
                if not partners and target.row < len(line.rows):
                    paint_hovered_word(
                        painter,
                        laid,
                        at,
                        target,
                        self._saved_word_marks.panel.own(line.rows[target.row].kind),
                        colors.surface_3,
                        colors.background,
                    )
            self._paint_selected(painter, line, laid, at)
            self._paint_said_now(painter, line, laid, at)
            marks: Marks = self.marks
            if partners:
                marks = paint_hovered_links(
                    painter,
                    line,
                    laid,
                    at,
                    partners,
                    panel=self._saved_word_marks.panel,
                    ink=row_ink,
                    link_colours=(colour_original, colour_translation),
                    marks=marks,
                    overlays=self._hover_overlays(line),
                )
            self.engine.paint(painter, line, laid, at, row_ink, marks)
            if partners:
                paint_hovered_link_arcs(
                    painter,
                    line,
                    laid,
                    at,
                    partners,
                    panel=self._saved_word_marks.panel,
                    caption_style=self.engine.style,
                    background=colors.background,
                    light=colors.light,
                )
            self.drawn.append((line, laid, at))
            self.placed.append((line, rect))
            if (
                self.hovered_line != line.key or self._gestures.selecting
            ) and self.is_bookmarked(line):
                side = style.px(LINE_ACTION_ICON_PX.value)
                bookmark_x = float(PAD) if right else PAD + width - side
                paint_saved_mark(painter, bookmark_x, top, side, QColor(colors.text))
        painter.restore()
        if not lines:
            self._paint_empty(painter)
        painter.end()
        self.shown = len(placed)
        fresh = self._drawn_revision != self.transcript.revision
        self._drawn_revision = self.transcript.revision
        self._sync_bar(lines, placed)
        if self.hovered_line is not None:
            self._place_line_actions()
        if fresh:
            Marked.follow_card(self.card, self, self.word_at)

    def _heading_marks(self, heading: _Heading) -> list[QTextLayout.FormatRange]:
        found = []
        for span, color, bold in (
            (heading.you, self.colors.readable(self._vivid(self.you.color)), True),
        ):
            if span is None:
                continue
            format_ = QTextCharFormat()
            format_.setForeground(color)
            if bold:
                format_.setFontWeight(QFont.Weight.DemiBold)
            selection = QTextLayout.FormatRange()
            selection.start, selection.length = span[0], span[1] - span[0]
            selection.format = format_
            found.append(selection)
        return found

    def _paint_selected(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        """Behind the selected text of `line`, if any."""
        if self.anchor is None or self.head is None:
            return
        spans = selected_spans(line, self.anchor, self.head)
        if not spans:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        selected = QColor(self.colors.focus)
        selected.setAlphaF(SELECTED)
        painter.setBrush(selected)
        for index, begin, end in spans:
            for row in laid.rows:
                if row.index == index:
                    for rect in row.rectangles(begin, end):
                        painter.drawRect(rect.translated(at.x(), at.y() + row.top))

    def _karaoke_color(self, line: Line) -> QColor:
        """Speaker- and theme-aware karaoke highlight fill for `line`."""
        from polyglotic_desktop.ui_next.views.karaoke import karaoke_fill

        speaker = (
            self.you.color
            if line.by_you
            else (line.label_color or self.source_color or None)
        )
        r, g, b, a = karaoke_fill(
            speaker,
            self.colors.background,
            self.colors.text,
            self.colors.accent,
            dark=not self.colors.light,
        )
        return QColor(r, g, b, a)

    def _words_said_now(self, line: Line) -> list[Words] | None:
        return self.said_now.get(line.key)

    def _paint_said_now(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        """Behind the word being read aloud, if it's in `line`."""
        words = self._words_said_now(line)
        if not words:
            return
        paint_said_now(painter, at, word_rects(laid, words), self._karaoke_color(line))

    def _hovered_partners(self, line: Line, marked: Marked) -> list[tuple[Marked, int]]:
        """Linked spans touching ``marked`` when word links are active."""
        if self._saved_word_marks.word_links is WordLinks.OFF:
            return []
        hidden = self._saved_word_marks.hidden_links(line)
        return [
            (partner, link)
            for partner, link in linked_with(line, marked)
            if (line.rows[partner.row].clause, link) not in hidden
        ]

    def _hover_overlays(self, line: Line) -> list[tuple[int, int, int, str]]:
        """Selection and playback colours for the rim of a hovered link."""
        overlays: list[tuple[int, int, int, str]] = []
        if self.anchor is not None and self.head is not None:
            overlays.extend(
                (row, a, b, self.colors.focus)
                for row, a, b in selected_spans(line, self.anchor, self.head)
            )
        if said := self._words_said_now(line):
            color = self._karaoke_color(line).name()
            overlays.extend(
                (index, word.start, word.end, color)
                for word in said
                for index, row in enumerate(line.rows)
                if row.kind is word.side and row.clause == word.clause
            )
        return overlays

    def reset_view(self) -> None:
        """Clear transient hover, selection, focus, and layout caches for a new session."""
        self.release_hover_hold(reentry=False)
        self._mouse_hold_needs_reentry = False
        self._hover_suppressed = False
        self._gestures.end_selection()
        self._gestures.end_scroll()
        self.anchor = self.head = None
        self.focused_line = None
        self.hovered = None
        self._hovered_link = None
        self.hovered_line = None
        self.said_now = {}
        self.placed = []
        self.drawn = []
        self._headings.clear()
        self._drawn_revision = -1
        self._place_line_actions()
        self.update()

    def _paint_empty(self, painter: QPainter) -> None:
        painter.setPen(QColor(self.colors.dim))
        font = QFont()
        font.setFamilies(style.UI_FAMILIES)
        font.setPixelSize(style.px(14))
        painter.setFont(font)
        painter.drawText(
            QRectF(PAD, PAD, self._width(), self._view_height()),
            Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
            self.empty_text(),
        )

    def empty_text(self) -> str:
        """What an empty list says: the Saved tab names Save's key as the
        line actions declare it, so a changed key changes the hint too."""
        if self.transcript.search_pattern is not None:
            return "" if self.search_count_in_footer else _tr("No matches.")
        if self.saved_only:
            key = (
                self._local_keys.line_key_label(LineKey.SAVE)
                if self._local_keys is not None
                else by_key(
                    declared_line_actions(), LineActionKey.SAVE
                ).shortcut.toString(QKeySequence.SequenceFormat.NativeText)
            )
            return (
                _tr("Nothing saved yet - press {key} on a caption to save it.").format(
                    key=key
                )
                if key
                else _tr("Nothing saved yet - click Save on a caption to save it.")
            )
        return _tr("Nothing yet - finished captions collect here.")

    # -- scrolling ----------------------------------------------------------------------

    def _sync_bar(self, lines: Sequence[Line], placed: list[Placed[Line]]) -> None:
        """The scroll bar, in lines: where the top line shown is, of all."""
        first_key = (
            placed[0].line.key
            if placed and not self.transcript.scroll.following
            else None
        )
        maximum, value, page = scroll_bar_metrics(lines, len(placed), first_key)
        if maximum <= 0:
            self._gestures.end_scroll()
        self.bar.setVisible(maximum > 0)
        if (self.bar.maximum(), self.bar.value(), self.bar.pageStep()) == (
            maximum,
            value,
            page,
        ):
            return
        self._syncing = True
        self.bar.setRange(0, maximum)
        self.bar.setPageStep(page)
        self.bar.setValue(value)
        self._syncing = False

    def _bar_moved(self, value: int) -> None:
        if self._syncing:
            return
        lines = self.lines
        scroll = self.transcript.scroll
        self.release_hover_hold(reentry=False)
        if value >= self.bar.maximum() or not lines:
            scroll.follow()
        else:
            scroll.anchor = Anchor(lines[value].key, 0.0)
        self._mouse_hold_needs_reentry |= scroll.following
        self.update()
        self.scrolled.emit()

    def scroll_by(self, dy: float) -> None:
        """Back to older lines if `dy` is positive, towards the newest if not."""
        with spans.span("transcript.scroll_step"):
            self.release_hover_hold(reentry=False)
            self.transcript.scroll.scroll_by(
                dy,
                self.lines,
                self._height,
                self._view_height(),
                self._gap(),
                align_top=self._align_top(),
            )
            self._mouse_hold_needs_reentry |= self.transcript.scroll.following
            self.update()
        self.scrolled.emit()

    def go_to_oldest(self) -> None:
        lines = self.lines
        if lines:
            self.release_hover_hold(reentry=False)
            self.transcript.scroll.anchor = Anchor(lines[0].key, 0.0)
            self.update()
            self.scrolled.emit()

    def show_caption(self, caption_id: CaptionId) -> bool:
        """Anchor at the line with `caption_id`, without changing the search."""
        lines = self.lines
        line = next((line for line in lines if line.caption_id == caption_id), None)
        if line is None:
            return False
        self._focus_line(line.key)
        return True

    def show_line(self, key: int, *, anchor: float = 0.0) -> bool:
        """Anchor the viewport at `key`, without changing the search."""
        lines = self.lines
        at = bisect.bisect_left(lines, key, key=lambda line: line.key)
        if at == len(lines) or lines[at].key != key:
            return False
        self._focus_line(key)
        if anchor:
            self.transcript.scroll.scroll_by(
                self._view_height() * anchor,
                lines,
                self._height,
                self._view_height(),
                self._gap(),
                origin=Placed(lines[at], 0.0),
            )
        return True

    def _focus_line(self, key: int) -> None:
        self.release_hover_hold(reentry=False)
        self.transcript.scroll.anchor = Anchor(key, 0.0)
        self.focused_line = key
        self.update()
        self.scrolled.emit()

    # -- events ---------------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        width = self.bar.sizeHint().width()
        self.bar.setGeometry(self.width() - width - 2, 2, width, self.height() - 4)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if gestures.wheel_zoom(event, self.text_step.emit):
            return
        notches = event.angleDelta().y() / 120
        if notches:
            self.scroll_by(notches * WHEEL_STEP * self._scale())
        event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        page = self._view_height() - 40
        key = event.key()
        reading = self.say_it
        if (
            key == Qt.Key.Key_Escape
            and reading is not None
            and reading.reading is not None
            and reading.reading[0] is self
        ):
            reading.stop()  # Esc stops it reading
        elif event.matches(QKeySequence.StandardKey.Copy) and self.copy_by_key():
            event.accept()
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
        elif (
            self._local_keys.line_action(self, event) is LineKey.LISTEN
            if self._local_keys is not None
            else key == Qt.Key.Key_L and not event.modifiers()
        ):
            hovered = self.hovered_line
            target = hovered if hovered is not None else self.focused_line
            line = self._line_by_key(target) if target is not None else None
            if line is not None and not line.live and self.listen_line(line):
                self._place_line_actions()
                event.accept()
        elif (
            self._local_keys.line_action(self, event) is LineKey.EDIT
            if self._local_keys is not None
            else (
                key == Qt.Key.Key_E
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
            )
        ):
            if self.editing is not None:
                self.editing.edit_focused()
        elif key == Qt.Key.Key_PageUp:
            self.scroll_by(page)
        elif key == Qt.Key.Key_PageDown:
            self.scroll_by(-page)
        elif key == Qt.Key.Key_Up:
            self.scroll_by(WHEEL_STEP)
        elif key == Qt.Key.Key_Down:
            self.scroll_by(-WHEEL_STEP)
        elif key == Qt.Key.Key_Home:
            self.go_to_oldest()
        elif key == Qt.Key.Key_End:
            self.release_hover_hold()
            self.transcript.go_live()
            self.update()
            self.scrolled.emit()
        else:
            super().keyPressEvent(event)

    def line_at(self, y: float) -> Line | None:
        for line, rect in self.placed:
            if rect.top() <= y < rect.bottom() + self._gap():
                return line
        return None

    def save_glyph(self, line: Line) -> glyphs.Glyph:
        """The current bookmark for a line in the transcript."""
        return (
            glyphs.Glyph.SAVE_FILLED if self.is_bookmarked(line) else glyphs.Glyph.SAVE
        )

    def _save_rect(self, key: int) -> QRectF:
        """The resting bookmark's hit area, in list coordinates."""
        side = style.px(BOOKMARK_TARGET)
        found = next((item for item in self.placed if item[0].key == key), None)
        if found is None:
            return QRectF()
        line, rect = found
        x = rect.left() if self._own_right(line) else rect.right() - side
        return QRectF(x, rect.top(), side, side)

    def is_bookmarked(self, line: Line) -> bool:
        return not line.live and saved_key(line) in self._saved_occurrences

    def _line_by_key(self, key: int) -> Line | None:
        return next((line for line in self.lines if line.key == key), None)

    def sentence_save_state(self, key: int) -> bool | None:
        """Whether line `key` is saved, or None when saving is unavailable."""
        line = self._line_by_key(key)
        if self.learner is None or line is None or line.live:
            return None
        if self.is_bookmarked(line):
            return True
        raw = self._raw_line(line)
        return (
            False
            if line_sentence(raw, self._speaker, self.transcript.captions.caption)
            is not None
            else None
        )

    def toggle_sentence_save(self, key: int) -> bool:
        line = self._line_by_key(key)
        return self.save_line(line) if line is not None else False

    def _place_line_actions(self) -> None:
        hovered = next(
            (item for item in self.placed if item[0].key == self.hovered_line), None
        )
        if (
            hovered is None
            or hovered[0].live
            or self._gestures.selecting
            or self._hover_suppressed
        ):
            if self._pill is not None:
                self._pill.hide()
            return
        can_edit = self.editing is not None or self.line_editor is not None
        if self._pill is None or (
            can_edit and LineActionKey.EDIT not in self._pill.buttons
        ):
            if self._pill is not None:
                self._pill.hide()
                self._pill.deleteLater()
            self._pill = LineActionPill(self, self._invoke_line_action, edit=can_edit)
            self._pill.installEventFilter(self)
        pill = self._pill
        line, rect = hovered
        colors = self.colors
        pill.dress(colors.background, colors.surface_3, colors.border, colors.text)
        has_recording = self._has_recording(line)
        pill.sync(
            saved=self.is_bookmarked(line),
            can_save=self.learner is not None,
            can_listen=self.line_speaker is not None
            or (self.recorded_listen is not None and has_recording),
            playing=self._listening(line),
            has_recording=has_recording,
            listen_key=(
                self._local_keys.line_key_label(LineKey.LISTEN)
                if self._local_keys is not None
                else ""
            ),
            edit_key=(
                self._local_keys.line_key_label(LineKey.EDIT)
                if self._local_keys is not None
                else ""
            ),
        )
        heading = self._heading(line)
        pill_y = round(max(PAD, rect.top()))
        if self._own_right(line):
            pill_x = round(rect.left())
            heading_left = rect.right() - heading.layout.lineAt(0).naturalTextWidth()
            if pill_x + pill.width() + 4 > heading_left:
                pill_y = round(max(PAD, rect.top() + heading.height + 2))
        else:
            pill_x = round(rect.right()) - pill.width()
            heading_right = PAD + heading.layout.lineAt(0).naturalTextWidth()
            if heading_right + 4 > pill_x:
                pill_y = round(max(PAD, rect.top() + heading.height + 2))
        pill.move(pill_x, pill_y)
        if pill.isHidden():
            pill.show()
            pill.raise_()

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

    def use_line_speaker(self, speaker: LineSpeaker | None) -> None:
        self.line_speaker = speaker

    def _invoke_line_action(self, key: LineActionKey) -> None:
        line = next(
            (item for item, _ in self.placed if item.key == self.hovered_line), None
        )
        if line is None or line.live:
            return
        if key is LineActionKey.SAVE:
            if self.on_save_strip is not None and not self.is_bookmarked(line):
                self.on_save_strip(line)
            else:
                self.save_line(line)
        elif key is LineActionKey.LISTEN:
            self.listen_line(line)
            self._place_line_actions()
        elif key is LineActionKey.COPY:
            self.copy_wanted.emit(line.key, "both")
        elif key is LineActionKey.EDIT:
            if self.editing is not None:
                self.editing.begin(line)
            elif self.line_editor is not None:
                self.line_editor(line.key)

    def _heading_marker_action(
        self, line: Line, pos: QPointF
    ) -> Callable[[], None] | None:
        action = (
            self.editing.action(line)
            if self.editing is not None
            else self.marker_action(line)
            if self.marker_action is not None
            else None
        )
        marker = self.line_marker(line) if self.line_marker is not None else ""
        if action is None or not marker:
            return None
        rect = next((r for shown, r in self.placed if shown.key == line.key), None)
        if rect is None:
            return None
        heading = self._heading(line)
        layout = heading.layout.lineAt(0)
        x = pos.x() - self._heading_x(line, heading)
        if (
            pos.y() < rect.top() + heading.height
            and 0 <= x <= layout.naturalTextWidth()
            and layout.xToCursor(x) >= heading.layout.text().rfind(marker)
        ):
            return action[1]
        return None

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._pill and event.type() == QEvent.Type.Enter:
            if self._hover_suppressed:
                self.clear_hover()
            else:
                self._hover(None, None)
                self._hold()
        return super().eventFilter(watched, event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._gestures.state is gestures.Motion.SCROLLING:
            if self.bar.isSliderDown():
                return
            self._gestures.end_scroll()
        if self._gestures.selecting:
            if self._gestures.extend(pos, gestures.drag_distance()) is not None:
                self._drag_to(pos)
            return
        if self._hover_suppressed:
            self.clear_hover()
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        line = self.line_at(pos.y())
        hovered = line.key if line is not None else None
        if hovered != self.hovered_line:
            self.hovered_line = hovered
            self._place_line_actions()
            self.update()
            self.setToolTip("")
        if line is not None and self.editing is not None:
            tip = self.editing.tooltip(line)
            if tip != self.toolTip():
                self.setToolTip(tip)
        hit = painted_char_under(self.drawn, pos)
        word, link = self._hover_targets(pos, hit)
        self._hold_on_words(hit is not None)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if word is not None
            or link is not None
            or (
                line is not None
                and (
                    self._save_rect(line.key).contains(pos)
                    or self._heading_marker_action(line, pos) is not None
                )
            )
            else Qt.CursorShape.ArrowCursor
        )
        self._hover(word, link)

    def leaveEvent(self, event: QEvent) -> None:
        self.hovered_line = None
        self._place_line_actions()
        self.update()
        self._hover(None, None)
        self.let_go()

    def hideEvent(self, event: QHideEvent) -> None:
        self._gestures.end_selection()
        self._gestures.end_scroll()
        if self.card is not None:
            self.card.dismiss_for(self)
        self.let_in()
        self._line_bookmarks.dismiss_undo()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """The left button starts a selection - Shift extends the one there
        is; a click without a drag looks the word up, on release."""
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        QApplication.setActiveWindow(self.window())
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        pos = event.position()
        line = self.line_at(pos.y())
        if (
            line is not None
            and self.is_bookmarked(line)
            and self._save_rect(line.key).contains(pos)
        ):
            self.save_line(line)
            self._gestures.end_selection()
            event.accept()
            return
        if (
            line is not None
            and (trigger := self._heading_marker_action(line, pos)) is not None
        ):
            trigger()
            event.accept()
            return
        spot = self.spot_at(pos)
        shift = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        if shift and self.anchor is not None and spot is not None:
            self.head = spot
            self.update()
            return
        self._gestures.press(pos, None)
        if not self._hover_suppressed and painted_char_under(self.drawn, pos):
            self._hold()
        self._place_line_actions()
        self.anchor = self.head = spot
        self._playback.stop_reading()
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or not self._gestures.selecting:
            super().mouseReleaseEvent(event)
            return
        selecting = self._gestures.end_selection()
        self._place_line_actions()
        if isinstance(selecting, gestures.RangeSelect):
            if self.on_drag_select is not None:
                bounds = transcript_bounds(self.lines, self.anchor, self.head)
                if bounds:
                    self.on_drag_select(*bounds)
            return
        line = self.line_at(event.position().y())
        word = self._marked_at(event.position())
        found = self.word_at(word) if word is not None else None
        self._last_click_was_word = found is not None and self.card is not None
        if line is not None:
            try:
                self.line_clicked.emit(line.key)
            finally:
                self._last_click_was_word = False
        else:
            self._last_click_was_word = False
        gestures.pin(self, self.card, found)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Select the word without repeating the first click's dictionary lookup."""
        word = None
        if event.button() == Qt.MouseButton.LeftButton:
            word = self._marked_at(event.position())
        if word is None:
            self.mousePressEvent(event)
            return
        self._gestures.end_selection()
        self.anchor = (word.key, word.row, word.start)
        self.head = (word.key, word.row, word.end)
        self.update()

    def _drag_to(self, pos: QPointF) -> None:
        """The selection's end follows the mouse; above or below the list,
        it scrolls a step."""
        if pos.y() < PAD:
            self.scroll_by(WHEEL_STEP * self._scale())
        elif pos.y() > self.height() - PAD:
            self.scroll_by(-WHEEL_STEP * self._scale())
        spot = self.spot_at(pos)
        if spot is not None and self.anchor is not None:
            self.head = spot
            self.update()

    # -- selecting and copying ------------------------------------------------------

    def spot_at(self, pos: QPointF) -> Spot | None:
        """The place in the text drawn nearest `pos`: on the nearest line
        of text (by height, then by width), between the characters the
        mouse is between."""
        best: tuple[tuple[float, float], Spot] | None = None
        for line, laid, at in self.drawn:
            for row in laid.rows:
                origin = QPointF(at.x(), at.y() + row.top)
                for i in range(row.layout.lineCount()):
                    text_line = row.layout.lineAt(i)
                    rect = text_line.naturalTextRect().translated(origin)
                    down = max(rect.top() - pos.y(), 0.0, pos.y() - rect.bottom())
                    across = max(rect.left() - pos.x(), 0.0, pos.x() - rect.right())
                    if best is None or (down, across) < best[0]:
                        cursor = text_line.xToCursor(pos.x() - origin.x())
                        spot = (line.key, row.index, row.source_index(cursor))
                        best = ((down, across), spot)
        return best[1] if best is not None else None

    def hasSelectedText(self) -> bool:
        return bool(self.selectedText())

    def selectedText(self) -> str:
        """What's selected: what was said and translations as they show,
        each row on a line of its own, in order."""
        if self.anchor is None or self.head is None:
            return ""
        return selected_text(self.lines, self.anchor, self.head)

    def copy_selection(self) -> None:
        """What's selected to the clipboard - nowhere else."""
        text = self.selectedText()
        if text:
            QGuiApplication.clipboard().setText(text)

    def copy_by_key(self) -> bool:
        """Ctrl+C (Cmd+C on macOS): copy selected text, or the hovered caption
        when nothing is selected."""
        if self.hasSelectedText():
            self.copy_selection()
            say_copied(None, self)
            return True
        if self.hovered_line is not None:
            self.copy_wanted.emit(self.hovered_line, "both")
            return True
        return False

    def _copy_chosen(self) -> None:
        """The selection menu's Copy: copied, and "Copied" by the mouse
        (Ctrl+C says nothing, as anywhere)."""
        if self.hasSelectedText():
            self.copy_selection()
            say_copied(QCursor.pos(), self)

    def _speaker(self, line: Line) -> str:
        if line.by_you:
            return self.you.name
        window = self.window()
        label = getattr(window, "label", None)
        return label.name if isinstance(label, SourceLabel) else ""

    @property
    def say_it(self) -> SelectionReading | None:
        return self._playback.reader

    def use_say_it(self, reading: SelectionReading | None) -> None:
        self._playback.bind_reader(reading)

    def select_all(self) -> None:
        """Every line listed (a search's matches while searching)."""
        lines = self.lines
        if not lines:
            return
        last = lines[-1]
        end = len(last.rows[-1].text) if last.rows else 0
        self.anchor = (lines[0].key, 0, 0)
        self.head = (last.key, max(0, len(last.rows) - 1), end)
        self.update()

    # -- the lookup ---------------------------------------------------------------------

    def _marked_at(self, pos: QPointF) -> Marked | None:
        """The learner-approved word under `pos` (for lookup, pinning, and double-click)."""
        learner = self.learner
        if learner is None or self.card is None:
            return None
        return marked_from_hit(learner, painted_char_under(self.drawn, pos))

    def _hover_targets(
        self, pos: QPointF, hit: CharacterHit | None = None
    ) -> tuple[Marked | None, Marked | None]:
        """Return ``(learner_word_hit, paint_only_link_hit)`` under ``pos``."""
        if hit is None:
            hit = painted_char_under(self.drawn, pos)
        return gestures.hover_targets(
            self.learner if self.card is not None else None,
            hit,
            marks=self._saved_word_marks,
        )

    def _hover(self, word: Marked | None, link: Marked | None = None) -> None:
        """Highlight hovered word or paint-only link span; only learner words drive lookup."""
        if word != self.hovered or link != self._hovered_link:
            self.hovered = word
            self._hovered_link = link
            self.update()
        gestures.hover_card(self, self.card, word, self.word_at)

    def word_at(self, marked: Marked) -> WordAt | None:
        """What the lookup needs for `marked`: the word, its context (its
        clause's row and translation) and where it is on the screen."""
        if self.learner is None or self.card is None:
            return None
        found = painted_row(
            (placed for placed in self.drawn if placed[0].key == marked.key), marked.row
        )
        return word_at_for_surface(
            self,
            marked,
            found,
            self.transcript.captions,
            self.drawn,
            QRectF(self.rect()),
            self._lookup_area,
        )

    def _lookup_area(self, _word: Rect) -> Rect:
        screen = self.screen()
        return (
            to_rect(screen.availableGeometry())
            if screen is not None
            else Rect(0, 0, 1920, 1040)
        )

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = self.menu_at(event.pos().y())
        if menu is not None:
            menu.exec(event.globalPos())

    def menu_at(self, y: float) -> QMenu | None:
        """The right-click menu: with text selected, Copy (it) and Select
        all; else the line's at `y` (`line_menu`), if there's one."""
        if self.hasSelectedText():
            menu = selection_menu(self, self._copy_chosen, self.select_all)
            return menu
        line = self.line_at(y)
        return self.line_menu(line) if line is not None and not line.live else None

    def line_menu(self, line: Line) -> QMenu:
        """A line's right-click menu in the canonical line-action order:
        Save, Listen, Copy (with what-was-said/translation variants), Edit,
        then surface-specific extras."""
        menu = QMenu(self)
        if line.live:
            return menu
        declared = declared_line_actions(saved=self.is_bookmarked(line))
        entries: list[tuple[LineActionKey, Callable[[], object]]] = []
        if self.learner is not None:
            entries.append(
                (
                    LineActionKey.SAVE,
                    lambda: add_to_menu(
                        menu,
                        by_key(declared, LineActionKey.SAVE),
                        lambda: self.save_line(line),
                    ),
                )
            )
        has_recording = self._has_recording(line)
        if self.line_speaker is not None or (
            self.recorded_listen is not None and has_recording
        ):
            entries.append(
                (
                    LineActionKey.LISTEN,
                    lambda: add_to_menu(
                        menu,
                        listen_action(self._listening(line), recording=has_recording),
                        lambda: self.listen_line(line),
                    ),
                )
            )

        def _add_copy_entries() -> None:
            add_to_menu(
                menu,
                by_key(declared, LineActionKey.COPY),
                lambda: self.copy_wanted.emit(line.key, "both"),
            )
            menu.addAction(
                _tr("Copy what was said"),
                lambda: self.copy_wanted.emit(line.key, "said"),
            )
            if any(row.kind is RowKind.TRANSLATION for row in line.rows):
                menu.addAction(
                    _tr("Copy the translation"),
                    lambda: self.copy_wanted.emit(line.key, "translation"),
                )

        entries.append((LineActionKey.COPY, _add_copy_entries))
        editing = self.editing
        line_editor = self.line_editor
        if editing is not None:
            entries.append(
                (
                    LineActionKey.EDIT,
                    lambda: add_to_menu(
                        menu,
                        by_key(declared, LineActionKey.EDIT),
                        lambda: editing.begin(line),
                    ),
                )
            )
        elif line_editor is not None:
            entries.append(
                (
                    LineActionKey.EDIT,
                    lambda: add_to_menu(
                        menu,
                        by_key(declared, LineActionKey.EDIT),
                        lambda: line_editor(line.key),
                    ),
                )
            )
        for _key, add_entry in order_line_actions(entries):
            add_entry()
        if editing is not None:
            if action := editing.action(line):
                menu.addAction(*action)
        elif self.marker_action is not None and (action := self.marker_action(line)):
            menu.addAction(*action)
        return menu

    def _has_recording(self, line: Line) -> bool:
        return canvas_has_recording(
            line,
            self.line_speaker,
            self._saved_occurrences,
            self.line_for,
            self.has_recorded_line,
        )

    def _listening(self, line: Line) -> bool:
        if self.is_recorded_playing is not None and self.is_recorded_playing(line):
            return True
        target = target_for_line(line, self._saved_occurrences, self.line_for)
        return bool(
            target is not None
            and self.line_speaker is not None
            and self.line_speaker.playing_target(target)
        )

    def listen_line(self, line: Line) -> bool:
        """Listen to the selected line's recording or the current voice."""
        return canvas_listen_line(
            line,
            self.line_speaker,
            self._saved_occurrences,
            self.line_for,
            self.recorded_listen,
            self,
        )

    def _raw_line(self, line: Line) -> Line:
        if self.editing is not None and self.editing.has_edits():
            return self.editing.raw_line(line) or line
        return line

    def save_line(self, line: Line) -> bool:
        if line.live:
            return False
        raw = self._raw_line(line)
        found = line_sentence(raw, self._speaker, self.transcript.captions.caption)
        return self._line_bookmarks.toggle(raw, found)

    def _keep_line(
        self,
        line: Line,
        on_saved: Callable[[Vocabulary, SentenceId], None] | None = None,
    ) -> bool:
        if line.live:
            return False
        raw = self._raw_line(line)
        found = line_sentence(raw, self._speaker, self.transcript.captions.caption)
        return self._line_bookmarks.keep(raw, found, on_saved=on_saved)
