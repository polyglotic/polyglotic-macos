"""W2, the transcript window: one app's finished captions this session
(polyglotic-hq project 109's structure, section 3; the user, 2026-11-06:
"a different transcript per app", and its settings in the window).

A normal window - title bar, taskbar entry - in the new interface's
window theme (`ui_next.style`: today's theme's colours, which `main`
hands over), dressed by a stylesheet of its own. Its parts:
- **the app strip:** the app's dot and label (and the mic mark while its
  caption window shows my speech); its caption window's language (or
  Original only) - the same control as the caption window's; A- / A+ for
  this transcript's own text size; search;
  Copy all; Save transcript as…; Settings. Below `FOLD_BELOW` px, Copy
  all and Save as… fold into "…".
- **the line canvas** (`CaptionLineCanvas`): painted on the caption layout engine,
  only the lines that show laid out - 1,000 lines listed, never a document
  rebuilt (today's took 87-116 ms per caption; project 108). Each line:
  its time, "You" for my speech, the language spoken, "checked by the
  best model" - then what was said and its translation, with search matches
  marked. Follows the newest
  line until scrolled back ("Back to live · N new"); right-click copies a
  line - as Copy all
  writes it, what was said alone, or its translation alone (333).
  **Selecting** (polyglotic-hq 343): a drag across lines and within them
  selects what was said and translations as they show (`anchor`, `head`:
  places in the text, so lines scrolled away stay selected; above or below
  the list, a drag scrolls); Shift-click extends it; Ctrl+C, Ctrl+A and
  the right-click menu - Copy, Select all, in place of the line's while
  something is selected - copy it (`views.transcript.selected_text`).
  **The lookup:**
  the word under the mouse - by the word split - is drawn softly behind
  and looked up in the card every caption window shares (`lookup_card`,
  owned by `CaptionWindows`) once the mouse rests; a click pins it, on
  release, unless the mouse dragged (today's transcript: hover to look
  up, click to keep it open).
- **the settings rail** (`SettingsRail`): slides in from the right and
  narrows the list; below 700 px wide it opens as a popover instead. It
  holds the session's three panels (`ui_next.panels`: Languages - with
  "This window", its caption window's language and Show my speech here -
  and Look), made the first time the rail opens.
- **the foot:** "N lines · following", "· scrolled back", "N matches"; past
  the lines listed, that Copy all and Save have them all (137); and,
  while not searching, that the transcript is gone when the app quits
  unless it's saved - it's kept this session only (polyglotic-hq 228);
  the list itself gives empty Transcript and Saved instructions. During a
  search the foot alone reports the result count, including zero.

**Its own layout cache** (decided in project 116, 110's open question):
a transcript and its caption window never lay out a line at the same
width, text size and style - the transcript has its own text size, its
own width (less its rail), its own type (theme colours, 16 px, a heading
per line) and only finished captions - so a shared cache would have no
hits, while its keys would need the view in them and the two windows'
evictions would be tied. Each surface keeps its own (`CaptionLayout`),
of `LINES_LAID_OUT` lines (polyglotic-hq 239).

Holds caption text: never log it.
"""

import bisect
import logging
import re
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import (
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QCursor,
    QFont,
    QFontMetrics,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QShowEvent,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpacerItem,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.sentences import SentenceId
from polyglotic_desktop.core.learning.vocabulary import Changed, Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import RowKind, WordLinks
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.transcript import (
    as_csv,
    as_srt,
    as_text,
    translation_text,
)
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ui_next import glyphs, reading_lines, style, wheel
from polyglotic_desktop.ui_next.above_all import to_rect
from polyglotic_desktop.ui_next.caption_layout import (
    LINK_MARK,
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
    Mark,
    painted_char_under,
    painted_row,
    span_rects,
)
from polyglotic_desktop.ui_next.caption_marks import CaptionMarks, Learner, Panel
from polyglotic_desktop.ui_next.caption_selection import (
    lookup_span,
    visible_line_rects,
    word_rects,
)
from polyglotic_desktop.ui_next.caption_window import (
    LivePill,
    Marked,
    live_tip,
    notice_text,
)
from polyglotic_desktop.ui_next.controls import Flow
from polyglotic_desktop.ui_next.copying import (
    COPIED_MS,
    TYPING,
    copied,
    saved_feedback,
    say_copied,
    selection_menu,
)
from polyglotic_desktop.ui_next.languages import (
    in_sentence,
    language_name,
    shown_name,
    spoken_names,
)
from polyglotic_desktop.ui_next.line_actions import (
    LINE_ACTION_ICON_PX,
    UNDO_TOAST_SEC,
    LineActionKey,
    LineSpeaker,
    LocalKeys,
    SavedOccurrences,
    UndoUnsave,
    add_to_menu,
    bind_window_keys,
    by_key,
    listen_action,
)
from polyglotic_desktop.ui_next.line_actions import (
    actions as declared_line_actions,
)
from polyglotic_desktop.ui_next.line_karaoke import (
    CanvasLineKaraoke,
    canvas_has_recording,
    canvas_listen_line,
)
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.os_words import hotkeys_here
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.sentence_card import retry_sentence_save
from polyglotic_desktop.ui_next.toast import Toast, show_toast
from polyglotic_desktop.ui_next.transcript_controls import (
    BOOKMARK_TARGET,
    TranscriptLineActions,
    TranscriptScrollbar,
    heading_dot_x,
    paint_heading_dot,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
    Notice,
    stepped,
)
from polyglotic_desktop.ui_next.views.captions import (
    Line,
    original_utterance,
)
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.panels import link_text_colours
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed, Scroll
from polyglotic_desktop.ui_next.views.sentence_links import (
    effective_word_links,
    word_links_active,
)
from polyglotic_desktop.ui_next.views.sentence_playback import target_for_line
from polyglotic_desktop.ui_next.views.sentences import (
    SavedKey,
    SentenceVocabulary,
    forget_unsaved,
    line_sentence,
    save_occurrence,
    saved_key,
)
from polyglotic_desktop.ui_next.views.tone import vibrant
from polyglotic_desktop.ui_next.views.transcript import (
    FOCUSED_LINE_ALPHA,
    MIN_SIZE,
    MOST_OF_AREA,
    RAIL_WIDTH,
    SAVED_LINE_ANCHOR,
    Spot,
    Transcript,
    TranscriptChoices,
    match_spans,
    rail_inline,
    selected_spans,
    selected_text,
)
from polyglotic_desktop.ui_next.word_links_control import (
    WordLinksToggle,
    word_links_button,
)

PAD = 16
"""Pixels around the lines."""
GAP = 14
"""Pixels between lines, at text size 1.0."""
HEADING_GAP = 3
"""Pixels between a line's heading and what was said, at text size 1.0."""
HEADING_PX = 12
SELECTED = 0.35
"""Selected text's background: the focus colour, this opaque (343)."""
WHEEL_STEP = 60
"""Pixels scrolled per notch of the mouse wheel."""
FOLD_BELOW = 820
"""Narrower than this, Copy all and Save as… fold into "…" and Settings
shows its gear alone: the strip fits down to the minimum, 520 px."""
RAIL_SLIDE_MS = 160
SECONDARY_CONTROLS_DELAY_MS = 50
"""Milliseconds (range 1-100) before building controls outside the first
frame; 50 keeps first-map work inside the click budget without a perceptible
delay when the learner reaches Search, Copy, Save or Settings."""
LINES_LAID_OUT = 300
"""Lines whose layouts - what was said and its heading - a transcript
keeps, the least recently shown dropped first: several screens of the
1,000 it lists, even at the smallest text on a tall window (about 50 a
screen). A line scrolled back to past them is laid out again as it shows,
as a resize lays out every line in view (polyglotic-hq 239: kept for all
2,500 lines, the layouts grew the app about 15 KB a line, all evening)."""
STYLE = CaptionStyle(
    text_px=16.0,
    row_gap=2.0,
    clause_gap=5.0,
    weight=QFont.Weight.Normal,
    own_right=True,
)
"""The transcript's type: a page to read, not captions over a video."""
YOU = "#7c9cff"
""""You" (my speech), as everywhere."""


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("TranscriptWindow", text, None, n)


if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ports.speaker import ClipSpeaker, Sounding
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.session_page import SessionPage
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback
    from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing


log = logging.getLogger(__name__)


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


def not_saved(name: str) -> str:
    """What Save transcript as... says when the file couldn't be written:
    open in another program (Excel locks a CSV it has open), or a folder
    that can't be written to."""
    return _tr(
        "Couldn't save {name}. It may be open in another program, or the "
        "folder may be read-only - close it or pick another folder, and "
        "try again."
    ).format(name=name)


@dataclass(frozen=True, slots=True)
class TranscriptColors:
    """The colours the list paints with ("#rrggbb"), from the window theme
    (`of`): by default today's Margin, dark. `light`: a light theme -
    bright colours (saved words', "You") drawn darker to read on it."""

    background: str = "#11151d"
    surface: str = "#181d27"
    surface_2: str = "#1f2532"
    surface_3: str = "#232b3a"
    border: str = "#2a3140"
    text: str = "#e9ecf1"
    dim: str = "#a3abb9"
    translation: str = "#f2c14e"
    """A translation's ink: the theme's amber warning hue, not quiet UI text."""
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
            background=look.background, text=look.original, translation=look.translation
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


def stylesheet(theme: style.Theme) -> str:
    """The window's own stylesheet - scoped to it, never the app's: the new
    interface's (`style.stylesheet`, which the panels in its rail need),
    and the transcript's own parts."""
    c = TranscriptColors.of(theme)
    ink = QColor(c.accent_text)
    red, green, blue = ink.red(), ink.green(), ink.blue()
    key_ink = f"{red},{green},{blue}"
    return (
        style.stylesheet(theme)
        + f"""
QWidget#transcript_window {{ background: {c.background}; }}
QWidget#transcript_window\\.strip {{ border-bottom: 1px solid {c.border}; }}
QWidget#transcript_window\\.strip QToolButton {{ border-radius: 6px; padding: 3px 6px; }}
QToolButton::menu-indicator {{ image: none; width: 0; }}
QPushButton#transcript_window\\.back_to_live {{ background: {c.accent};
  border: none; border-radius: 10px; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.words {{
  color: {c.accent_text}; background: transparent; font-weight: 600; }}
QPushButton#transcript_window\\.back_to_live QLabel#live_pill\\.keycap {{
  color: rgba({key_ink},{LivePill.KEY_INK_ALPHA}); background: rgba({key_ink},24);
  border: 1px solid rgba({key_ink},95); border-radius: {LivePill.KEY_RADIUS_PX}px;
  padding: 0px 4px; font-weight: 400; }}
QLabel#transcript_window\\.notice {{ background: {c.surface}; border: 1px solid {c.border};
  border-radius: 9px; padding: 2px 12px; }}
QLabel[foot="true"] {{ color: {c.dim}; font-size: {style.px(12)}px; }}
QLineEdit#transcript_window\\.search {{ placeholder-text-color: {c.dim}; }}
QWidget#SessionHeading {{ border-bottom: 1px solid {c.border}; }}
QWidget#SessionHeading QLineEdit#PageTitle {{
  background: transparent; border: 1px solid transparent; padding: 1px 6px; }}
QWidget#SessionHeading QLineEdit#PageTitle:hover {{ background: {c.surface}; }}
QWidget#SessionHeading QLineEdit#PageTitle:focus {{ border-color: {c.focus}; }}
QToolButton[inlineEdit="true"] {{
  background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 2px; }}
QToolButton[inlineEdit="true"]:hover:enabled {{ background: {c.surface_2}; }}
QToolButton[inlineEdit="true"]:pressed:enabled {{ background: {c.surface_3}; }}
QToolButton[inlineEdit="true"]:focus {{ border-color: {c.focus}; }}
QWidget#SessionPlayback {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QPushButton#SessionPlay {{ background: {c.accent}; color: {c.accent_text};
  border-radius: 12px; min-width: {style.px(40)}px; padding: 4px 12px; }}
QWidget#SessionToolbar {{ background: {c.background}; border-bottom: 1px solid {c.border}; }}
QPushButton[sourceChip="true"] {{
  background: {c.surface}; color: {c.dim}; border: 1px solid {c.border};
  border-radius: 10px; padding: 4px 12px; }}
QPushButton[sourceChip="true"]:hover {{ background: {c.surface_2}; color: {c.text}; }}
QPushButton[sourceChip="true"]:checked {{
  background: {c.surface_3}; color: {c.text}; border-color: {c.accent}; }}
QPushButton[sourceChip="true"]:focus {{ border-color: {c.focus}; }}
QWidget#session_page\\.review_drawer {{ background: {c.surface}; border-bottom: 1px solid {c.border}; }}
QWidget#session_page\\.review_drawer[column="true"] {{
  background: {c.surface}; border-bottom: none; border-left: 1px solid {c.border}; }}
QWidget#session_page\\.review_panel, QWidget#session_page\\.review_body {{ background: {c.surface}; }}
QLabel[railTitle="true"] {{ font-size: {style.px(16)}px; font-weight: 700; color: {c.text}; }}
QLabel[sectionHeading="true"] {{ font-size: {style.px(13)}px; font-weight: 700; color: {c.text}; }}
QLabel[statValue="true"] {{ font-size: {style.px(18)}px; font-weight: 700; color: {c.text}; }}
QFrame[reviewStat="true"] {{ background: {c.surface_2}; border-radius: 9px; }}
QLabel[countPill="true"] {{
  background: {c.surface_3}; color: {c.dim}; border-radius: 8px;
  padding: 1px 7px; font-size: {style.px(11)}px; font-weight: 600; }}
QFrame[metaChip="true"] {{ background: {c.surface}; border-radius: 10px; }}
QFrame[sessionState="live"] {{
  background: {c.surface_2}; border: 1px solid {c.success}; border-radius: 10px; }}
QFrame[sessionState="live"] QLabel {{ color: {c.success}; font-weight: 600; font-size: {style.px(12)}px; }}
QFrame[sessionState="ended"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QFrame[sessionState="ended"] QLabel {{ color: {c.dim}; font-weight: 600; font-size: {style.px(12)}px; }}
QLabel[keycap="true"] {{
  color: {c.dim}; border: 1px solid {c.border}; border-radius: 4px;
  padding: 1px 6px; font-size: {style.px(11)}px; }}
QWidget#session_page\\.narrow_tabs {{
  background: {c.background}; border-bottom: 1px solid {c.border}; }}
QListWidget#session_page\\.saved_list, QListWidget#session_page\\.new_words_list {{
  background: transparent; border: none; padding: 0px; }}
QListWidget#session_page\\.saved_list::item, QListWidget#session_page\\.new_words_list::item {{
  background: {c.surface_2}; border-radius: 8px; padding: 6px 8px; }}
QListWidget#session_page\\.saved_list::item:hover, QListWidget#session_page\\.new_words_list::item:hover {{
  background: {c.surface_3}; }}
QFrame[keywordChip="true"] {{
  background: {c.surface_2}; border: 1px solid {c.border}; border-radius: 10px; }}
QToolButton[keywordRemove="true"] {{
  background: transparent; border: none; border-radius: 6px; padding: 0px; color: {c.dim}; }}
QToolButton[keywordRemove="true"]:hover {{ background: {c.surface_3}; color: {c.text}; }}
QToolButton[keywordRemove="true"]:focus {{ border: 1px solid {c.focus}; }}
ArchiveList {{ background: {c.background}; border: none; border-radius: 0px; padding: 0px; }}
QScrollArea#transcript_window\\.rail {{ background: {c.background}; border: none;
  border-left: 1px solid {c.border}; }}
QWidget#transcript_window\\.rail_column {{ background: {c.background}; }}
"""
    )


# -- the list ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Heading:
    """A line's heading laid out: what it says, and its layout."""

    said: tuple[object, ...]
    layout: QTextLayout
    height: float
    you: tuple[int, int] | None
    dot: tuple[float, str] | None = None


class CaptionDetails(Protocol):
    def caption(self, key: int) -> Caption | None: ...

    @property
    def fallbacks(self) -> tuple[str, ...]: ...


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
        """The caption windows' contrast and vibrance (`set_tone`; 481)."""
        self.zone: tzinfo | None = None  # None: this PC's time zone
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
        """Where its rows' reading lines come from (369): every word's, or
        only those past what the learner knows."""
        self.placed: list[tuple[Line, QRectF]] = []
        """The lines the last paint drew, and where (heading and rows)."""
        self.drawn: list[tuple[Line, LaidLine, QPointF]] = []
        """The lines the last paint drew: their rows, and where they start."""
        self.card: LookupCard | None = None
        """The lookup card every caption window and transcript shares."""
        self.say_it: SelectionReading | None = None
        self.said_now: dict[int, list[Words]] = {}
        """The word being read aloud, by line key: lit behind it."""
        self.source_color: str = ""
        """Optional speaker/app colour hex for karaoke highlighting."""
        self.hovered: Marked | None = None
        """The word under the mouse: drawn softly behind, looked up."""
        self.hovered_line: int | None = None
        """The caption block under the mouse (for Ctrl+C with no selection)."""
        self._pill: TranscriptLineActions | None = None
        self.editing: TranscriptEditing | None = None
        self.on_save_strip: Callable[[Line], object] | None = None
        self.on_drag_select: Callable[[int, int, int, int], object] | None = None
        self.line_editor: Callable[[int], None] | None = None
        self.marker_action: (
            Callable[[Line], tuple[str, Callable[[], None]] | None] | None
        ) = None
        self.anchor: Spot | None = None
        """Where the selection starts (343): a press, or Shift-click's other
        end."""
        self.head: Spot | None = None
        """Where it ends: where the mouse is dragged to."""
        self._press: QPointF | None = (
            None  # the left button down here: a click or a drag
        )
        self._dragging = False
        self.shown = 0
        self._drawn_revision = -1
        self._headings: OrderedDict[int, _Heading] = OrderedDict()
        self._formats: dict[tuple[str, str], QTextCharFormat] = {}
        self._syncing = False
        self._bookmarks = saved_occurrences or SavedOccurrences()
        self._saved_occurrences = self._bookmarks.entries
        self._bookmarks.changed.connect(self._bookmarks_changed)
        self.line_speaker: LineSpeaker | None = None
        self.recorded_listen: Callable[[Line], bool] | None = None
        self.has_recorded_line: Callable[[Line], bool] | None = None
        self.is_recorded_playing: Callable[[Line], bool] | None = None
        self.line_for: Callable[[object], LineRef | None] = lambda _key: None
        self.archive_row_for: Callable[[LineRef], SessionLine | None] = lambda _ref: (
            None
        )
        self._line_karaoke = CanvasLineKaraoke(
            self,
            lines=lambda: [ln for ln, _ in self.placed] or self.lines,
            saved=self._saved_occurrences,
            line_for=lambda: self.line_for,
            links_active=lambda: (
                self._look is not None and self._look.word_links is not WordLinks.OFF
            ),
            apply_words=self._set_karaoke_words,
        )
        self.line_marker: Callable[[Line], str] | None = None
        self.sentence_vocabulary: SentenceVocabulary | None = None
        self._saving_lines = self._bookmarks.pending
        """In-flight saves: a line heard is one
        bookmark; kept up to date by `learning_changed`."""
        self._undo = UndoUnsave()
        self._undo_key: SavedKey | None = None
        self._undo_keys: set[SavedKey] = set()
        self._undo_toast: Toast | None = None
        self.bar = TranscriptScrollbar(self, self.colors.focus, self.colors.translation)
        self.bar.setObjectName("transcript_window.scrollbar")
        self.bar.setCursor(Qt.CursorShape.ArrowCursor)
        self.bar.valueChanged.connect(self._bar_moved)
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
                if saved_key(line) in self._saved_occurrences
            )
        return lines

    def show_saved(self, saved: bool) -> None:
        """Switch between the complete transcript and its saved occurrences."""
        if saved == self.saved_only:
            return
        self.saved_only = saved
        self.anchor = self.head = None
        self.transcript.scroll.follow()
        self.focused_line = None
        self.update()
        self.scrolled.emit()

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
        """The heading over `line`: its time, "You", the language spoken
        - laid out once per line, text size
        and what it says."""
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
        if line.respoken:  # said again by the learner, for its app (567)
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
        """`color` at the caption windows' vibrance (481)."""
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
        if what == Changed.SENTENCES.value and forget_unsaved(self._saved_occurrences):
            self._bookmarks.changed.emit()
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
        learner knows (369, decision 0155)."""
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

    def _placed(self) -> list[Placed[Line]]:
        return self.transcript.scroll.placed(
            self.lines,
            self._height,
            self._view_height(),
            self._gap(),
            align_top=self.saved_only,
        )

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
            1.0,
            panel=colors.background,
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
            laid = self._laid(line)
            rows_top = top + heading.height + HEADING_GAP * self._scale()
            at = QPointF(PAD + (width - laid.width if right else 0.0), rows_top)
            if self.focused_line == line.key:
                tint = QColor(colors.focus)
                tint.setAlphaF(FOCUSED_LINE_ALPHA.value)
                painter.fillRect(
                    QRectF(
                        PAD / 2,
                        top - 2,
                        width + PAD,
                        rows_top - top + laid.height + 4,
                    ),
                    tint,
                )
            if self.hovered is not None and self.hovered.key == line.key:
                self._paint_hovered(painter, laid, at, self.hovered)
            self._paint_selected(painter, line, laid, at)
            self._paint_said_now(painter, line, laid, at)
            self.engine.paint(painter, line, laid, at, ink, self.marks)
            self.drawn.append((line, laid, at))
            self.placed.append(
                (line, QRectF(PAD, top, width, rows_top - top + laid.height))
            )
            if (
                self.hovered_line != line.key or self._press is not None
            ) and self.is_bookmarked(line):
                side = style.px(LINE_ACTION_ICON_PX.value)
                bookmark_x = float(PAD) if right else PAD + width - side
                glyphs.paint(
                    painter,
                    glyphs.Glyph.SAVE_FILLED,
                    QRectF(bookmark_x, top, side, side),
                    QColor(colors.text),
                )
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

    def _paint_said_now(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        """Behind the word being read aloud, if it's in `line` (495, 2941)."""
        words = self.said_now.get(line.key)
        if not words:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._karaoke_color(line))
        for box in word_rects(laid, words):
            painter.drawRoundedRect(box.translated(at), 6, 6)

    def _paint_hovered(
        self, painter: QPainter, laid: LaidLine, at: QPointF, marked: Marked
    ) -> None:
        """Behind the word under the mouse: a soft highlight."""
        row = next((r for r in laid.rows if r.index == marked.row), None)
        if row is None:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.colors.surface_3))
        for rect in span_rects(row.layout, marked.start, marked.end):
            box = rect.translated(at.x(), at.y() + row.top).adjusted(-2, 0, 2, 0)
            painter.drawRoundedRect(box, 6, 6)  # the scale's small corner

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
        maximum = max(0, len(lines) - len(placed))
        if self.transcript.scroll.following or not placed:
            value = maximum
        else:
            first = bisect.bisect_left(lines, placed[0].line.key, key=lambda ln: ln.key)
            value = min(first, maximum)
        self.bar.setVisible(maximum > 0)
        if (self.bar.maximum(), self.bar.value(), self.bar.pageStep()) == (
            maximum,
            value,
            max(1, len(placed)),
        ):
            return
        self._syncing = True
        self.bar.setRange(0, maximum)
        self.bar.setPageStep(max(1, len(placed)))
        self.bar.setValue(value)
        self._syncing = False

    def _bar_moved(self, value: int) -> None:
        if self._syncing:
            return
        lines = self.lines
        scroll = self.transcript.scroll
        if value >= self.bar.maximum() or not lines:
            scroll.follow()
        else:
            scroll.anchor = Anchor(lines[value].key, 0.0)
        self.update()
        self.scrolled.emit()

    def scroll_by(self, dy: float) -> None:
        """Back to older lines if `dy` is positive, towards the newest if not."""
        with spans.span("transcript.scroll_step"):
            self.transcript.scroll.scroll_by(
                dy,
                self.lines,
                self._height,
                self._view_height(),
                self._gap(),
                align_top=self.saved_only,
            )
            self.update()
        self.scrolled.emit()

    def go_to_oldest(self) -> None:
        lines = self.lines
        if lines:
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
        self.transcript.scroll.anchor = Anchor(key, 0.0)
        self.focused_line = key
        self.update()
        self.scrolled.emit()

    # -- events ---------------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        width = self.bar.sizeHint().width()
        self.bar.setGeometry(self.width() - width - 2, 2, width, self.height() - 4)

    def wheelEvent(self, event: QWheelEvent) -> None:
        notches = event.angleDelta().y() / 120
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if notches:
                self.text_step.emit(1 if notches > 0 else -1)
        elif notches:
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
            reading.stop()  # Esc stops it reading (495)
        elif event.matches(QKeySequence.StandardKey.Copy) and self.copy_by_key():
            event.accept()
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
        elif (
            self._local_keys.line_action(self, event) is LineKey.LISTEN
            if self._local_keys is not None
            else key == Qt.Key.Key_L and not event.modifiers()
        ):
            target_key = (
                self.hovered_line
                if self.hovered_line is not None
                else self.focused_line
            )
            target_line = next(
                (item for item in self.lines if item.key == target_key), None
            )
            if target_line is not None and self.listen_line(target_line):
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
            glyphs.Glyph.SAVE_FILLED
            if saved_key(line) in self._saved_occurrences
            else glyphs.Glyph.SAVE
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
        return saved_key(line) in self._saved_occurrences

    def _line_by_key(self, key: int) -> Line | None:
        return next((line for line in self.lines if line.key == key), None)

    def sentence_save_state(self, key: int) -> bool | None:
        """Whether line `key` is saved, or None when saving is unavailable."""
        if self.learner is None or (line := self._line_by_key(key)) is None:
            return None
        if self.is_bookmarked(line):
            return True
        raw = (
            self.editing.raw_line(line) or line
            if self.editing is not None and self.editing.has_edits()
            else line
        )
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
        if hovered is None or self._press is not None:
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
            self._pill = TranscriptLineActions(
                self, self._invoke_line_action, edit=can_edit
            )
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

    def use_line_speaker(self, speaker: LineSpeaker | None) -> None:
        self.line_speaker = speaker
        self._line_karaoke.bind(speaker, self._place_line_actions)

    def _invoke_line_action(self, key: LineActionKey) -> None:
        line = next(
            (item for item, _ in self.placed if item.key == self.hovered_line), None
        )
        if line is None:
            return
        if key is LineActionKey.SAVE:
            if (
                self.on_save_strip is not None
                and saved_key(line) not in self._saved_occurrences
            ):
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

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._press is not None:  # the left button is down: a drag selects
            far = (pos - self._press).manhattanLength()
            self._dragging = self._dragging or far >= QApplication.startDragDistance()
            if self._dragging:
                self._drag_to(pos)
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
        word = self._marked_at(pos)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if word is not None
            or (
                line is not None
                and (
                    self._save_rect(line.key).contains(pos)
                    or self._heading_marker_action(line, pos) is not None
                )
            )
            else Qt.CursorShape.ArrowCursor
        )
        self._hover(word)

    def leaveEvent(self, event: QEvent) -> None:
        self.hovered_line = None
        self._place_line_actions()
        self.update()
        self._hover(None)

    def hideEvent(self, event: QHideEvent) -> None:
        """Its transcript window closed or hid: a card pinned from here goes
        too (polyglotic-hq 133)."""
        if self.card is not None:
            self.card.closed_with(self)
        if self._undo_toast is not None:
            self._undo_toast.dismiss()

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
            and saved_key(line) in self._saved_occurrences
            and self._save_rect(line.key).contains(pos)
        ):
            self.save_line(line)
            self._press = None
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
        self._press, self._dragging = pos, False
        self._place_line_actions()
        self.anchor = self.head = spot
        if self.say_it is not None:  # a new selection: no more reading it
            self.say_it.stop_for(self)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            super().mouseReleaseEvent(event)
            return
        dragged, self._press, self._dragging = self._dragging, None, False
        self._place_line_actions()
        if dragged:
            if (
                self.on_drag_select is not None
                and self.anchor is not None
                and self.head is not None
                and self.anchor != self.head
                and (
                    self.anchor[0] != self.head[0] or " " in self.selectedText().strip()
                )
            ):
                self.on_drag_select(
                    self.anchor[0],
                    self.anchor[2],
                    self.head[0],
                    self.head[2],
                )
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
        if found is not None and self.card is not None:
            self.card.pin(found, self)  # a click keeps the lookup up, as today

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """A double-click on a word selects it whole, as in a caption window
        (395); its first click already looked it up. Qt's own handler sends
        the press again, and its release pinned the word a second time - two
        lookups, and the second one turns a word assumed known new
        (polyglotic-hq 397, 400). Anywhere else: a press, as before."""
        word = None
        if event.button() == Qt.MouseButton.LeftButton:
            word = self._marked_at(event.position())
        if word is None:
            self.mousePressEvent(event)
            return
        self._press, self._dragging = None, False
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

    # -- selecting and copying (343) ------------------------------------------------------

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
        when nothing is selected (polyglotic-hq 950)."""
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

    def use_say_it(self, reading: SelectionReading | None) -> None:
        """Highlight the current word when the app-wide reader speaks this line."""
        if self.say_it is not None:
            self.say_it.lit.disconnect(self._said_now)
        self.say_it = reading
        if reading is not None:
            reading.lit.connect(self._said_now)

    def _said_now(self, owner: object, words: dict[int, list[Words]]) -> None:
        if owner is self and words != self.said_now:
            self.said_now = words
            self.update()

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
        """The word under `pos`, by the word split - None for none, or with
        no lookup to show it in."""
        learner = self.learner
        if learner is None or self.card is None:
            return None
        found = painted_char_under(self.drawn, pos)
        if found is None:
            return None
        line, row, _, index = found
        return Marked.from_hit(learner, line, row, row.row.text, index)

    def _hover(self, word: Marked | None) -> None:
        """The word under the mouse, highlighted and looked up after the
        card's hover delay - or nothing."""
        if word != self.hovered:
            self.hovered = word
            self.update()
        if word is not None:
            word.hover_card(self.card, self, self.word_at)
        elif self.card is not None:
            self.card.unhover()

    def word_at(self, marked: Marked) -> WordAt | None:
        """What the lookup needs for `marked`: the word, its context (its
        clause's row and translation) and where it is on the screen."""
        found = painted_row(
            (placed for placed in self.drawn if placed[0].key == marked.key), marked.row
        )
        if found is None:
            return None
        line, row, origin = found
        anchors = lookup_span(
            self,
            [
                r.translated(origin)
                for r in span_rects(row.layout, marked.start, marked.end)
            ],
        )
        if anchors is None:
            return None
        screen = self.screen()
        area = (
            to_rect(screen.availableGeometry())
            if screen is not None
            else Rect(0, 0, 1920, 1040)
        )
        lines = visible_line_rects(
            self.drawn,
            QRectF(self.rect()),
            self.mapToGlobal(QPoint(0, 0)),
        )
        return marked.lookup_word(
            row.row.text,
            line,
            row.row,
            self.transcript.captions.caption(line.key),
            (*anchors, area),
            self.transcript.captions.fallbacks,
            lines,
        )

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        menu = self.menu_at(event.pos().y())
        if menu is not None:
            menu.exec(event.globalPos())

    def menu_at(self, y: float) -> QMenu | None:
        """The right-click menu: with text selected, Copy (it) and Select
        all (343); else the line's at `y` (`line_menu`), if there's one."""
        if self.hasSelectedText():
            menu = selection_menu(self, self._copy_chosen, self.select_all)
            return menu
        line = self.line_at(y)
        return self.line_menu(line) if line is not None else None

    def line_menu(self, line: Line) -> QMenu:
        """A line's right-click menu in the caption bar's order (row 13): Save
        or Unsave caption with a learner (1010), Listen with a speaker, Copy;
        then Copy what was said and Copy the translation (with one shown)."""
        menu = QMenu(self)
        declared = declared_line_actions(
            saved=saved_key(line) in self._saved_occurrences
        )
        if self.learner is not None:
            add_to_menu(
                menu,
                by_key(declared, LineActionKey.SAVE),
                lambda: self.save_line(line),
            )
        has_recording = self._has_recording(line)
        if self.line_speaker is not None or (
            self.recorded_listen is not None and has_recording
        ):
            add_to_menu(
                menu,
                listen_action(self._listening(line), recording=has_recording),
                lambda: self.listen_line(line),
            )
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
        if (editing := self.editing) is not None:
            add_to_menu(
                menu,
                by_key(declared, LineActionKey.EDIT),
                lambda: editing.begin(line),
            )
            if action := editing.action(line):
                menu.addAction(*action)
        else:
            if (line_editor := self.line_editor) is not None:
                add_to_menu(
                    menu,
                    by_key(declared, LineActionKey.EDIT),
                    lambda: line_editor(line.key),
                )
            if self.marker_action is not None and (action := self.marker_action(line)):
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

    def save_line(self, line: Line) -> bool:
        """Toggle one transcript occurrence in Saved sentences."""
        occurrence_key = saved_key(line)
        learner = self.learner
        if learner is None or occurrence_key in self._saving_lines:
            return False
        if (
            occurrence_key == self._undo_key or occurrence_key in self._undo_keys
        ) and self._undo.available:
            self._undo.undo()
            assert self._undo_toast is not None
            self._undo_toast.dismiss()
            return True
        # taken out first: unsaving publishes the change `learning_changed`
        # follows, while this runs
        already = self._saved_occurrences.pop(occurrence_key, None)
        if already is not None:
            vocabulary, sentence_id = already
            bound_keys = [occurrence_key]
            for other_key, (other_vocab, other_id) in list(
                self._saved_occurrences.items()
            ):
                if other_id == sentence_id and other_vocab is vocabulary:
                    self._saved_occurrences.pop(other_key, None)
                    bound_keys.append(other_key)
            sentence = vocabulary.sentence(sentence_id)
            vocabulary.unsave_sentence(sentence_id, keep_clip=sentence is not None)
            if sentence is not None:

                def restore() -> None:
                    vocabulary.restore_sentence(sentence)
                    for k in bound_keys:
                        self._saved_occurrences.setdefault(k, already)
                    self._bookmarks.changed.emit()

                if self._undo_toast is None:
                    self._undo_toast = Toast(self.window())
                    self._undo_toast.setObjectName("transcript_window.undo")
                self._undo_toast.dismiss()
                self._undo_key = occurrence_key
                self._undo_keys = set(bound_keys)
                self._undo.offer(
                    restore, lambda: vocabulary.delete_sentence_clip(sentence_id)
                )
                self._undo_toast.show_message(
                    QApplication.translate("CaptionWindow", "Caption unsaved — Undo"),
                    self,
                    duration=UNDO_TOAST_SEC.value,
                    action=self._undo.undo,
                    expired=self._undo.clear,
                )
            self._bookmarks.changed.emit()
            return True
        return self._keep_line(line)

    def _keep_line(
        self,
        line: Line,
        on_saved: Callable[[Vocabulary, SentenceId], None] | None = None,
    ) -> bool:
        learner = self.learner
        if learner is None:
            return False
        if self.editing is not None and self.editing.has_edits():
            line = self.editing.raw_line(line) or line
        occurrence_key = saved_key(line)
        found = line_sentence(line, self._speaker, self.transcript.captions.caption)
        if found is None:
            return False
        reference = self.line_for(line.caption_id)

        def start() -> None:
            if (
                occurrence_key in self._saving_lines
                or occurrence_key in self._saved_occurrences
            ):
                return
            self._saving_lines.add(occurrence_key)
            if self.sentence_vocabulary is None:
                keep(learner.of(found.language).vocabulary)
            else:
                self.sentence_vocabulary(found.language, keep)

        def keep(vocabulary: Vocabulary | None) -> None:
            self._saving_lines.discard(occurrence_key)
            saved = (
                save_occurrence(
                    vocabulary,
                    found,
                    line,
                    lambda key: reference or self.line_for(key),
                    clip=True,
                )
                if vocabulary is not None
                else None
            )
            if saved is None:
                retry_sentence_save(self, QCursor.pos(), start)
                return
            assert vocabulary is not None
            sentence_id = saved
            self._saved_occurrences[occurrence_key] = (vocabulary, sentence_id)
            self._bookmarks.changed.emit()
            if on_saved is not None:
                on_saved(vocabulary, sentence_id)
            elif isValid(self):
                show_toast(saved_feedback(), self, QCursor.pos())

        start()
        return (
            occurrence_key in self._saving_lines
            or occurrence_key in self._saved_occurrences
        )


# -- the settings rail -------------------------------------------------------------------


class SettingsRail(QScrollArea):
    """The transcript's settings: the session's panels - Languages (with
    "This window") and Look - one under another."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transcript_window.rail")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        column_widget = QWidget()
        column_widget.setObjectName("transcript_window.rail_column")
        self.column = QVBoxLayout(column_widget)
        self.column.setContentsMargins(12, 12, 12, 12)
        self.column.setSpacing(12)
        self.column.addStretch(1)
        self.setWidget(column_widget)
        self.panels: list[QWidget] = []
        wheel.guard(self)  # the wheel scrolls the rail, never a setting (304)

    def add_panel(self, panel: QWidget) -> None:
        """A panel under the others (each its own card)."""
        self.column.insertWidget(len(self.panels), panel)
        self.panels.append(panel)


class _AppTag(QWidget):
    """The app's colour dot and label, and the mic mark while its caption
    window shows my speech."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.label = SourceLabel("", YOU)
        self.mic = False
        self.color = "#e9ecf1"
        self._font = QFont()
        self._font.setFamilies(style.UI_FAMILIES)
        self._font.setPixelSize(style.px(13))
        self._font.setWeight(QFont.Weight.DemiBold)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(style.px(48))

    def restyle(self) -> None:
        """At the text size now."""
        self._font.setPixelSize(style.px(13))
        self.setMinimumWidth(style.px(48))
        self.updateGeometry()

    def show_label(self, label: SourceLabel, mic: bool, color: str) -> None:
        self.label, self.mic, self.color = label, mic, color
        self.setToolTip(
            _tr("{app} - shows my speech").format(app=label.name) if mic else label.name
        )
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        width = 16 + QFontMetrics(self._font).horizontalAdvance(self.label.name[:28])
        return QSize(width + (20 if self.mic else 0) + 4, style.px(26))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.label.color))
        painter.drawEllipse(QRectF(2, self.height() / 2 - 4.5, 9, 9))
        painter.setPen(QColor(self.color))
        painter.setFont(self._font)
        metrics = QFontMetrics(self._font)
        room = self.width() - 16 - (20 if self.mic else 0)
        name = metrics.elidedText(self.label.name, Qt.TextElideMode.ElideRight, room)
        painter.drawText(
            QRectF(16, 0, room, self.height()), Qt.AlignmentFlag.AlignVCenter, name
        )
        if self.mic:  # a small microphone: the window shows my speech
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(YOU))
            x = 16 + metrics.horizontalAdvance(name) + 8
            mid = self.height() / 2
            painter.drawRoundedRect(QRectF(x, mid - 7, 6, 9), 3, 3)
            painter.drawRect(QRectF(x + 2.5, mid + 3, 1, 3))
            painter.drawRect(QRectF(x - 1, mid + 6, 8, 1))
        painter.end()


# -- the window -----------------------------------------------------------------------


class TranscriptShell(QWidget):
    """Window or embedded container and tabs shared by live and kept transcripts."""

    def __init__(
        self,
        title: str,
        theme: style.Theme | None = None,
        *,
        owner: QWidget | None = None,
        as_window: bool = True,
    ) -> None:
        flags = Qt.WindowType.Window if as_window else Qt.WindowType.Widget
        super().__init__(owner, flags)
        self.setObjectName("transcript_window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.theme = theme or style.current()
        # Applying the sheet before the child tree is built avoids a repolish
        # and first-frame delay when the learner opens the window.
        self.setStyleSheet(stylesheet(self.theme))
        self.setWindowTitle(title)

    def apply_theme(self, theme: style.Theme) -> None:
        """Apply a Light or Dark window theme stylesheet to this transcript shell."""
        self.theme = theme
        self.setStyleSheet(stylesheet(theme))

    def _transcript_tabs(
        self, show: Callable[[bool], None]
    ) -> tuple[QWidget, QPushButton, QPushButton]:
        tabs = QWidget(self)
        tabs.setObjectName("Segmented")
        row = QHBoxLayout(tabs)
        row.setContentsMargins(4, 4, 4, 4)
        row.setSpacing(4)
        transcript = QPushButton(_tr("Transcript"), tabs)
        saved = QPushButton(tabs)
        for button in (transcript, saved):
            button.setCheckable(True)
            row.addWidget(button)
        tabs.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        transcript.clicked.connect(lambda: show(False))
        saved.clicked.connect(lambda: show(True))
        return tabs, transcript, saved

    @staticmethod
    def _saved_tab_text(count: int) -> str:
        return _tr("Saved ({count})").format(count=count)

    def _save_document(
        self, folder: SaveFolder, write: Callable[[Path], None], formats: str
    ) -> bool:
        path, _ = QFileDialog.getSaveFileName(
            self, _tr("Save transcript"), folder.start("transcript.txt"), formats
        )
        if not path:
            return False
        target = Path(path)
        try:
            write(target)
        except OSError:
            log.warning("Could not write the transcript export")
            QMessageBox.warning(self, _tr("Save transcript"), not_saved(target.name))
            return False
        folder.saved(target)
        return True


def live_playback(
    audio: "RecordedSession", speaker: "ClipSpeaker", sounding: "Sounding"
) -> tuple["SessionPlayback", Callable[["RecordedSession"], None]]:
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback

    player = SessionPlayback(audio, speaker, sounding)
    player.setObjectName("LiveRecording")
    player.timeline.setObjectName("LiveRecordingPosition")
    return player, player.update_audio


class TranscriptWindow(TranscriptShell):
    """One app's transcript window. `choices` are what it remembers (text
    size, rail); its caption window's choices and the session's are shown
    by `follow`, and asked for through its signals."""

    changed = Signal()
    """Its choices changed (text size, rail open)."""
    language_wanted = Signal(str)
    """Its caption window's language (ORIGINAL_ONLY: none), from the strip."""
    links_wanted = Signal(bool)
    """Word links toggled from the transcript strip."""
    back_wanted = Signal(str, int)
    attach_wanted = Signal()

    def __init__(
        self,
        key: str,
        transcript: Transcript,
        label: SourceLabel,
        choices: TranscriptChoices,
        theme: style.Theme | None = None,
        learner: Learner | None = None,
        you: SourceLabel | None = None,
        card: LookupCard | None = None,
        panels: Sequence[Callable[[], QWidget]] = (),
        save_folder: SaveFolder | None = None,
        kept: bool = True,
        look: CaptionLook | None = None,
        defer_secondary_controls: bool = False,
        *,
        saved_occurrences: SavedOccurrences | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        """`theme`: the window theme (default: the new interface's now);
        `card`: the lookup card the caption windows share (none: no lookup);
        `panels`: what makes each of the session's panels for its rail -
        made one per turn of the event loop once the window shows
        (`_prepare_rail`), or all at once if the rail opens first;
        `save_folder`: where Save transcript as... opens (none: Documents,
        this window's last save remembered while it's open)."""
        super().__init__(_tr("{app} - Transcript").format(app=label.name), theme)
        self._local_keys = local_keys or LocalKeys()
        self.key = key
        self.transcript = transcript
        self.label = label
        self.choices = choices
        self.colors = TranscriptColors.of(self.theme)
        self._links = WordLinksToggle(look)
        self._defer_secondary_controls = defer_secondary_controls
        self._makers = list(panels)
        self._preparing = False
        self._predrawn = 0  # steps of drawing the rail unseen done (of 2)
        self.translate_into = (
            str(transcript.target) if transcript.target else ORIGINAL_ONLY
        )
        self._language_actions: dict[str, QAction] = {}
        self.save_folder = save_folder or SaveFolder()
        self.kept = kept
        self.notice_shown: Notice | None = None
        self.animate = True  # the rail slides (off in the lab and tests)
        self._slide = QVariantAnimation(self)
        self._slide.setDuration(RAIL_SLIDE_MS)
        self._slide.valueChanged.connect(self._rail_width)
        self._slide.finished.connect(self._slid)
        self._area: Rect | None = None  # the work area it opened on (`keep_to`)
        self.popover_open = False
        """The rail floats over the list's right (narrower than 700 px)."""
        self._keep_minimum()

        workspace_layout = QVBoxLayout(self)
        workspace_layout.setContentsMargins(0, 0, 0, 0)
        self._workspace = QStackedWidget()
        workspace_layout.addWidget(self._workspace)
        self._live_view = QWidget()
        self._workspace.addWidget(self._live_view)
        bind_window_keys(
            self._live_view,
            self._local_keys,
            {
                WindowAction.FIND: self._focus_search,
                WindowAction.BACK: self._back_by_key,
            },
        )
        column = QVBoxLayout(self._live_view)
        self._column = column
        self.recording_key: Callable[[], str | None] = lambda: None
        self.read_recording: Callable[[str], RecordedSession | None] | None = None
        self.make_playback: (
            Callable[
                [RecordedSession],
                tuple[SessionPlayback, Callable[[RecordedSession], None]],
            ]
            | None
        ) = None
        self.recording_position: Callable[[int | None], None] = lambda _position: None
        self.live_player: SessionPlayback | None = None
        self._live_recording: str | None = None
        self._update_audio: Callable[[RecordedSession], None] | None = None
        self._reviewing_recording = False
        from polyglotic_desktop.ui_next.session_playback import (
            LIVE_RECORDING_POLL_MS,
            _RecordingRead,
        )

        self._recording_read = _RecordingRead()
        self._recording_read.ready.connect(self._show_recording)
        self._recording_poll = QTimer(self)
        self._recording_poll.setInterval(LIVE_RECORDING_POLL_MS)
        self._recording_poll.timeout.connect(self.poll_recording)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_strip())
        self.line_navigation: QWidget = None  # type: ignore[assignment]
        self._navigation_keys: tuple[int, ...] = ()
        self._return_to: tuple[str, int] | None = None
        self._saved_tab_return: tuple[Anchor | None, str] | None = None
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.list = CaptionLineCanvas(
            transcript,
            learner,
            you,
            self,
            look=look,
            saved_occurrences=saved_occurrences,
        )
        self.list.search_count_in_footer = True
        self.list.card = card
        if learner is not None:
            from polyglotic_desktop.ui_next.transcript_editing import TranscriptEditing

            self.list.editing = TranscriptEditing(self)
            self.list.line_marker = self.list.editing.marker
        self.list.copy_wanted.connect(self._copy_line)
        self.list.text_step.connect(self.step_text)
        self.list.scrolled.connect(self.refresh)
        self.list.line_clicked.connect(self._saved_line_clicked)
        self.list.saved_changed.connect(self._sync_tabs)
        column.insertWidget(1, self._build_tabs())
        body.addWidget(self.list, 1)
        self.rail = SettingsRail(self)
        self.rail.setFixedWidth(0)
        self.rail.hide()
        body.addWidget(self.rail)
        self.body = body
        column.addLayout(body, 1)
        self._editor_slot = QVBoxLayout()
        self._editor_slot.setContentsMargins(PAD, 0, PAD, 0)
        self._editor_slot.setSpacing(0)
        self.save_strip: SaveStripWidget | None = None
        self.list.on_save_strip = self.open_save_strip_for_line
        self.list.on_drag_select = self.open_save_strip_for_selection
        column.addLayout(self._editor_slot)
        self.foot = QLabel(self)
        self.foot.setObjectName("transcript_window.foot")
        self.foot.setProperty("foot", True)
        self.foot.setWordWrap(True)  # narrow, the longest foot takes two lines
        self.foot.setContentsMargins(PAD, 4, PAD, 6)
        column.addWidget(self.foot)

        self.pill = LivePill(self.list)
        self.pill.setObjectName("transcript_window.back_to_live")
        self.pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pill.clicked.connect(self.go_live)
        self.pill.setToolTip(live_tip(""))
        self._live_text = ""
        self._live_short = ""
        """Back to live's words without the count, for a narrow window."""
        self.pill.hide()
        self.notice = QLabel(self.list)
        self.notice.setObjectName("transcript_window.notice")
        self.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.notice.hide()

        self.resize(720, 520)
        self.show_label(label, False)
        self._sync_strip()
        self.refresh()
        if self._defer_secondary_controls:
            QTimer.singleShot(
                SECONDARY_CONTROLS_DELAY_MS, self, self._build_secondary_controls
            )

    def _build_tabs(self) -> QWidget:
        tabs, self.transcript_tab, self.saved_tab = self._transcript_tabs(
            self._show_tab
        )
        self._sync_tabs()
        return tabs

    def _sync_tabs(self) -> None:
        count = sum(
            saved_key(line) in self.list._saved_occurrences
            for line in self.transcript.lines
        )
        self.saved_tab.setText(self._saved_tab_text(count))
        self.transcript_tab.setChecked(not self.list.saved_only)
        self.saved_tab.setChecked(self.list.saved_only)
        if self._saved_tab_return is not None:
            self._navigation_keys = self._saved_line_keys()
            self._sync_saved_marks()
            self._sync_saved_position()

    def _saved_line_keys(self) -> tuple[int, ...]:
        return tuple(
            line.key
            for line in self.transcript.all_lines
            if saved_key(line) in self.list._saved_occurrences
        )

    def _show_tab(self, saved: bool) -> None:
        if saved:
            self._close_line_navigation()
        self.list.show_saved(saved)
        self._sync_tabs()
        self.refresh()

    def _saved_line_clicked(self, key: int) -> None:
        if not self.list.saved_only:
            return
        self._build_secondary_controls()
        place = (self.transcript.scroll.anchor, self.search.text())
        if self.show_saved_line(key, self._saved_line_keys()):
            self._return_to = None
            self._saved_tab_return = place

    def _build_line_navigation(self) -> QWidget:
        """The controls shown while a saved occurrence is being inspected."""
        bar = QWidget(self)
        bar.setObjectName("transcript_window.line_navigation")
        row = Flow(bar, spacing=6)
        row.setContentsMargins(12, 4, 12, 4)
        self.line_back = QPushButton(_tr("Back"), bar)
        self.line_previous = QPushButton(_tr("Previous saved line"), bar)
        self.line_next = QPushButton(_tr("Next saved line"), bar)
        self.line_find = QPushButton(_tr("Find"), bar)
        self.search.installEventFilter(self)
        self._sync_find()
        self.line_count = QLabel(bar)
        self.line_count.setObjectName("transcript_window.saved_position")
        for button in (self.line_back, self.line_previous, self.line_next):
            row.addWidget(button)
        row.addWidget(self.line_count)
        row.addWidget(self.line_find)
        self.line_previous.clicked.connect(lambda: self._step_saved(-1))
        self.line_next.clicked.connect(lambda: self._step_saved(1))
        self.line_find.clicked.connect(self._focus_search)
        self.line_back.clicked.connect(self._back_to_words)
        bar.hide()
        self.line_navigation = bar
        return bar

    def _ensure_line_navigation(self) -> None:
        """Build the normally hidden saved-line controls on their first use."""
        if self.line_navigation is not None:
            return
        self._build_secondary_controls()
        self._column.insertWidget(1, self._build_line_navigation())

    def _sync_find(self) -> None:
        """Wrapping Search, or hiding its window, still leaves a field to use."""
        self.line_find.setVisible(self.search.isHidden())

    def show_saved_line(
        self, key: int, saved_keys: Sequence[int], *, row_id: str = "", offset: int = 0
    ) -> bool:
        """Open and tint a live line, retaining the exact Words viewport place."""
        if not self.show_line(key):
            return False
        self._ensure_line_navigation()
        available = {line.key for line in self.transcript.all_lines}
        self._navigation_keys = tuple(sorted(available.intersection(saved_keys)))
        self._return_to = (row_id, offset)
        assert self.line_navigation is not None
        self.line_navigation.show()
        self.list.inspecting_saved_line = True
        self._column.activate()
        self.list.show_line(key, anchor=SAVED_LINE_ANCHOR.value)
        self._sync_saved_marks()
        self._sync_saved_position()
        return True

    def _step_saved(self, amount: int) -> bool:
        current = self.list.focused_line
        if current is None:
            return False
        if self.line_navigation is not None and not self.line_navigation.isHidden():
            if not self._navigation_keys:
                return False
            at = bisect.bisect_left(self._navigation_keys, current)
            if amount > 0 and (
                at == len(self._navigation_keys) or self._navigation_keys[at] != current
            ):
                at -= 1
            key = self._navigation_keys[(at + amount) % len(self._navigation_keys)]
            if self.transcript.search_pattern is not None and all(
                line.key != key for line in self.transcript.lines
            ):
                self.search.clear()
            shown = self.list.show_line(key, anchor=SAVED_LINE_ANCHOR.value)
            self._sync_saved_position()
            return shown

        lines = self.transcript.lines
        at = bisect.bisect_left(lines, current, key=lambda line: line.key)
        if amount > 0 and (at == len(lines) or lines[at].key != current):
            at -= 1
        learner = self.list.learner
        saved: dict[tuple[Vocabulary, str], set[int]] = {}
        for offset in range(1, len(lines) + 1):
            line = lines[(at + amount * offset) % len(lines)]
            if saved_key(line) in self.list._saved_occurrences:
                return self.show_line(line.key)
            reference = self.list.line_for(line.caption_id)
            if learner is None or reference is None:
                continue
            utterance = original_utterance(line)
            if utterance is None:
                continue
            vocabulary = learner.of(utterance[1]).vocabulary
            session = (vocabulary, reference.session_id)
            if session not in saved:
                saved[session] = set(
                    vocabulary.saved_sentence_lines(reference.session_id)
                )
            if reference.line_number in saved[session]:
                return self.show_line(line.key)
        return False

    def _sync_saved_marks(self) -> None:
        """Expose saved positions to the scrollbar and accessibility tools."""
        keys = (
            {line.key: i for i, line in enumerate(self.transcript.all_lines)}
            if self._navigation_keys or self.transcript.search_pattern is not None
            else {}
        )
        positions = tuple(keys[key] for key in self._navigation_keys if key in keys)
        hits = (
            tuple(keys[line.key] for line in self.transcript.lines)
            if self.transcript.search_pattern is not None
            else ()
        )
        self.list.bar.set_marks(positions, hits, len(keys))
        self.list.bar.setAccessibleDescription(
            _tr("Saved line marks: {count}").format(count=len(positions))
        )

    def _sync_saved_position(self) -> None:
        key = self.list.focused_line
        keys = self._navigation_keys
        self.line_count.setText(
            _tr("{position} of {total} saved").format(
                position=keys.index(key) + 1, total=len(keys)
            )
            if key is not None and key in keys
            else ""
        )
        self.line_previous.setEnabled(bool(keys))
        self.line_next.setEnabled(bool(keys))

    def _back_to_words(self) -> None:
        external, saved_tab = self._return_to, self._saved_tab_return
        self._close_line_navigation()
        if external is not None:
            self.back_wanted.emit(*external)
        elif saved_tab is not None:
            anchor, query = saved_tab
            self.search.setText(query)
            self._show_tab(True)
            self.transcript.scroll.anchor = anchor
            self.refresh()
            self.list.setFocus()

    def _close_line_navigation(self) -> None:
        if self.line_navigation is not None and not self.line_navigation.isHidden():
            self.line_navigation.hide()
            self._navigation_keys = ()
            self._return_to = None
            self._saved_tab_return = None
            self.list.inspecting_saved_line = False
            self.list.update()
            self._sync_saved_marks()

    def show_line(self, key: int) -> bool:
        """Show one live-session caption at the top of the transcript."""
        if self.list.saved_only:
            self.list.show_saved(False)
            self._sync_tabs()
        if not self.list.show_line(key):
            return False
        self._close_line_navigation()
        self.list.setFocus()
        return True

    def show_caption(self, caption_id: CaptionId) -> bool:
        """Show the line with this caption identity as `show_line` shows a key."""
        keys = {line.caption_id: line.key for line in self.transcript.lines}
        key = keys.get(caption_id)
        return key is not None and self.show_line(key)

    # -- the app strip --------------------------------------------------------------

    def _tool(
        self,
        name: str,
        text: str,
        tip: str = "",
        *,
        chip: bool = False,
        icon: bool = False,
    ) -> QToolButton:
        button = QToolButton(self)
        button.setObjectName(f"transcript_window.{name}")
        button.setText(text)
        button.setToolTip(tip or text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setProperty("kind", "ghost" if chip else ("icon" if icon else "quiet"))
        button.setProperty("chip", chip)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.buttons[name] = button
        return button

    def _build_strip(self) -> QWidget:
        strip = QWidget(self)
        strip.setObjectName("transcript_window.strip")
        column = QVBoxLayout(strip)
        column.setContentsMargins(12, 8, 12, 8)
        column.setSpacing(6)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        column.addLayout(row)
        self._strip = strip
        self._strip_column = column
        self._strip_row = row
        self._search_holder = QWidget(strip)
        self._search_holder_row = QHBoxLayout(self._search_holder)
        self._search_holder_row.setContentsMargins(0, 0, 0, 0)
        self._search_holder_row.setSpacing(0)
        self._search_holder.hide()
        column.addWidget(self._search_holder)
        self._strip_spacer: QSpacerItem | None = None
        self._search_wrapped = False
        self._attach_action: QAction | None = None
        self.buttons: dict[str, QToolButton] = {}
        self._copied_shown = QTimer(self)  # Copy all's "✓ Copied", a moment
        self._copied_shown.setSingleShot(True)
        self._copied_shown.timeout.connect(self._copied_done)
        self.tag = _AppTag(strip)
        row.addWidget(self.tag)
        self.attach = self._tool("attach", _tr("Pop out"), _tr("Pop out transcript"))
        self.attach.clicked.connect(self.attach_wanted)
        row.addWidget(self.attach)
        language = self._tool("language", "", chip=True)
        language.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        language.clicked.connect(self._show_language_menu)
        row.addWidget(language)
        smaller = self._tool(
            "smaller", "A-", hotkeys_here(_tr("Smaller text (Ctrl+wheel)")), icon=True
        )
        smaller.clicked.connect(lambda: self.step_text(-1))
        row.addWidget(smaller)
        bigger = self._tool(
            "bigger", "A+", hotkeys_here(_tr("Bigger text (Ctrl+wheel)")), icon=True
        )
        bigger.clicked.connect(lambda: self.step_text(1))
        row.addWidget(bigger)
        self.links_button = word_links_button(strip, "transcript_window.links")
        self.links_button.setChecked(self._links.is_on)
        self.links_button.clicked.connect(self._toggle_links)
        self.buttons["links"] = self.links_button
        row.addWidget(self.links_button)
        if not self._defer_secondary_controls:
            self._build_secondary_controls()
        return strip

    def _toggle_links(self, on: bool) -> None:
        updated = self._links.toggle(bool(on))
        self.list.set_look(updated)
        self.refresh()
        self.links_wanted.emit(bool(on))

    def follow_look(self, look: CaptionLook) -> None:
        """Follow the caption setting for word links, readings, and tone."""
        self._links.sync(look)
        with QSignalBlocker(self.links_button):
            self.links_button.setChecked(self._links.is_on)
        self.list.set_look(look)
        self.refresh()

    def _ensure_language_menu(self) -> dict[str, QAction]:
        """Build the language menu once, importing its choices on first use."""
        if not self._language_actions:
            from polyglotic_desktop.ui_next.transcript_menus import build_language_menu

            self._language_actions = build_language_menu(
                self.buttons["language"],
                self.language_wanted.emit,
                self.translate_into,
            )
        return self._language_actions

    def _show_language_menu(self) -> None:
        self._ensure_language_menu()
        self.buttons["language"].showMenu()

    @property
    def language_actions(self) -> dict[str, QAction]:
        return self._ensure_language_menu()

    def _focus_search(self) -> None:
        """Build deferred header controls on demand and focus Find."""
        self._build_secondary_controls()
        self.search.show()
        self.search.setFocus()

    def _build_secondary_controls(self) -> None:
        """Add actions not needed to paint the transcript's first frame."""
        if "copy" in self.buttons:
            return
        row = self._strip_row
        self.search = QLineEdit(self)
        self.search.setObjectName("transcript_window.search")
        self.search.setPlaceholderText(_tr("Search the transcript"))
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName(_tr("Search the transcript"))
        clear = self.search.findChild(QToolButton)
        if clear is not None:  # the field's own x: named, and reached by Tab
            clear.setAccessibleName(_tr("Clear the search"))
            clear.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.search.setMinimumWidth(90)
        self.search.textChanged.connect(self.set_search)
        row.addWidget(self.search, 1)
        copy = self._tool("copy", _tr("Copy all"))
        copy.clicked.connect(self._copy_all_clicked)
        row.addWidget(copy)
        save = self._tool(
            "save",
            _tr("Save transcript as…"),
            _tr("Save the finished captions as text, subtitles (SRT) or CSV"),
        )
        save.clicked.connect(self.save_as)
        row.addWidget(save)
        more = self._tool("more", "…", _tr("Copy all, Save transcript as…"), icon=True)
        more.setAccessibleName(_tr("More: Copy all, Save transcript as…"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._more_menu_ready = False
        more.hide()
        row.addWidget(more)
        settings = self._tool("settings", "⚙ " + _tr("Settings"), _tr("Settings"))
        settings.setAccessibleName(_tr("Settings"))
        settings.setCheckable(True)
        settings.setChecked(self._rail_showing())
        settings.clicked.connect(self.toggle_rail)
        row.addWidget(settings)
        self.search.show()
        settings.show()
        self._fold()

    def mount_editor(self, editor: QWidget) -> None:
        self._editor_slot.addWidget(editor)

    def open_save_strip_for_line(self, line: Line) -> "SaveStripWidget | None":
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_transcript_window_strip,
        )

        return open_transcript_window_strip(self, line_key=line.key)

    def open_save_strip_for_selection(
        self, start_key: int, start_char: int, end_key: int, end_char: int
    ) -> "SaveStripWidget | None":
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_transcript_window_strip,
        )

        return open_transcript_window_strip(
            self, char_selection=(start_key, start_char, end_key, end_char)
        )

    def close_save_strip(self) -> None:
        strip = self.save_strip
        if strip is not None and isValid(strip):
            strip.close_strip()
        self.save_strip = None

    def closeEvent(self, event: QCloseEvent) -> None:
        self.close_save_strip()
        if self.list.editing is not None:
            self.list.editing.close_editor()
        if self.live_player is not None:
            self.live_player.stop()
        active = self._workspace.currentWidget()
        if active is not None and active is not self._live_view:
            active.close()
        super().closeEvent(event)

    def poll_recording(self) -> None:
        key, read = self.recording_key(), self.read_recording
        if key != self._live_recording:
            self._clear_recording()
            self._live_recording = key
        if not self.isVisible() or self.isMinimized() or self._recording_read.busy:
            return
        if key is None or read is None:
            self._recording_poll.stop()
            return
        self._recording_poll.start()
        self._recording_read.start(key, lambda: read(key))

    def _show_recording(self, key: str, audio: "RecordedSession | None") -> None:
        self._recording_read.busy = False
        if key != self.recording_key():
            self.poll_recording()
            return
        if audio is None:
            self._clear_recording()
        if audio is None or not self.isVisible():
            return
        if self._update_audio is not None:
            self._update_audio(audio)
        elif self.make_playback is not None:
            player, self._update_audio = self.make_playback(audio)
            self.live_player = player
            player.playing_position.connect(self._playing_recording)
            self._column.insertWidget(self._column.count() - 1, player)
            player.show()

    def _clear_recording(self) -> None:
        if self.live_player is not None:
            self.go_live()
            self.live_player.hide()
            self._column.removeWidget(self.live_player)
            self.live_player.deleteLater()
            self.live_player = None
            self._update_audio = None

    def _playing_recording(self, position: int | None) -> None:
        if position is None:
            self.recording_position(None)
            return
        if not self._reviewing_recording:
            self._reviewing_recording = True
            self.refresh()
        self.recording_position(position)

    def show_recorded(self, session: "SessionPage") -> None:
        """Keep the existing Attach control and host while replaying."""
        index = self._strip_row.indexOf(self.attach)
        self._strip_row.removeWidget(self.attach)
        session.setParent(self._workspace, Qt.WindowType.Widget)
        self._workspace.addWidget(session)
        session.navigation.addWidget(self.attach)

        def return_to_live() -> None:
            session.navigation.removeWidget(self.attach)
            self._strip_row.insertWidget(index, self.attach)
            self._workspace.setCurrentWidget(self._live_view)
            self._workspace.removeWidget(session)
            self.attach.show()

        session.closed.connect(return_to_live)
        self._workspace.setCurrentWidget(session)
        self.attach.show()

    def show_attached(self, attached: bool) -> None:
        """Show the action that changes the transcript's window mode."""
        text = _tr("Pop out") if attached else _tr("Attach")
        tip = _tr("Pop out transcript") if attached else _tr("Attach transcript")
        self.attach.setText(text)
        self.attach.setToolTip(tip)
        if self._attach_action is not None:
            self._attach_action.setText(text)
        self._fold()

    def _sync_strip(self) -> None:
        """The strip shows the caption window's language."""
        code = self.translate_into
        chip = self.buttons["language"]
        chip.setText(f"{code.upper() if code else _tr('Original only')} ▾")
        chip.setToolTip(
            in_sentence(_tr("Translate into: {language}"), language=language_name(code))
            if code
            else _tr("Original only - no translation")
        )
        action = self._language_actions.get(code)
        if action is not None:
            action.setChecked(True)
        settings = self.buttons.get("settings")
        if settings is not None:
            settings.setChecked(self._rail_showing())
        self._fold()

    def _widget_min_width(self, widget: QWidget) -> int:
        """Minimum horizontal width `widget` requires in `_strip_row`."""
        policy = widget.sizePolicy().horizontalPolicy()
        if policy in (QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Minimum):
            return max(widget.minimumWidth(), widget.sizeHint().width())
        return max(widget.minimumWidth(), widget.minimumSizeHint().width())

    def _strip_row_min_width(self, widgets: Sequence[QWidget], extra: int = 0) -> int:
        margins = self._strip_column.contentsMargins()
        spacing = self._strip_row.spacing()
        return (
            margins.left()
            + margins.right()
            + spacing * max(0, len(widgets) - 1)
            + sum(self._widget_min_width(widget) for widget in widgets)
            + extra
        )

    def _unfolded_strip_width(self) -> int:
        """Minimum width needed with Copy, Save and full Settings visible."""
        settings = self.buttons["settings"]
        full = "⚙ " + _tr("Settings")
        extra = 0
        if settings.text() != full:
            metrics = settings.fontMetrics()
            extra = max(
                0,
                metrics.horizontalAdvance(full)
                - metrics.horizontalAdvance(settings.text()),
            )
        widgets: tuple[QWidget, ...] = (
            self.tag,
            self.attach,
            self.buttons["language"],
            self.buttons["smaller"],
            self.buttons["bigger"],
            self.buttons["links"],
            self.search,
            self.buttons["copy"],
            self.buttons["save"],
            settings,
        )
        return self._strip_row_min_width(widgets, extra=extra)

    def _ensure_more_menu(self) -> None:
        if self._more_menu_ready:
            return
        more = self.buttons["more"]
        menu = QMenu(more)
        self._attach_action = menu.addAction(
            self.attach.text(), self.attach_wanted.emit
        )
        self._attach_action.setVisible(False)
        menu.addAction(_tr("Copy all"), self._copy_all_chosen)
        menu.addAction(_tr("Save transcript as…"), self.save_as)
        more.setMenu(menu)
        self._more_menu_ready = True

    def _set_search_wrapped(self, wrapped: bool) -> None:
        if wrapped == self._search_wrapped:
            return
        if wrapped:
            at = self._strip_row.indexOf(self.search)
            self._strip_row.removeWidget(self.search)
            spacer = QSpacerItem(
                0, 0, QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
            )
            self._strip_row.insertItem(at, spacer)
            self._strip_spacer = spacer
            self._search_holder_row.addWidget(self.search)
            self._search_holder.show()
        else:
            self._search_holder_row.removeWidget(self.search)
            self._search_holder.hide()
            if self._strip_spacer is not None:
                at = self._strip_row.indexOf(self._strip_spacer)
                self._strip_row.removeItem(self._strip_spacer)
                self._strip_spacer = None
            else:
                at = self._strip_row.indexOf(self.buttons["links"]) + 1
            self._strip_row.insertWidget(at, self.search, 1)
        self._search_wrapped = wrapped

    def _fold(self) -> None:
        """Copy all and Save as… on the strip, or folded into "…" - and
        Settings its gear alone - with Search wrapping to a second row (and
        Pop out folding into "…") if a long translation still needs room."""
        if "more" not in self.buttons:
            return
        width = self.width()
        narrow = width < max(style.px(FOLD_BELOW), self._unfolded_strip_width())
        if narrow:
            self._ensure_more_menu()
        settings_text = "⚙" if narrow else "⚙ " + _tr("Settings")
        self.buttons["copy"].setVisible(not narrow)
        self.buttons["save"].setVisible(not narrow)
        self.buttons["more"].setVisible(narrow)
        if self.buttons["settings"].text() != settings_text:
            self.buttons["settings"].setText(settings_text)
        wrap_search = False
        fold_attach = False
        if narrow:
            folded_row: list[QWidget] = [
                self.tag,
                self.attach,
                self.buttons["language"],
                self.buttons["smaller"],
                self.buttons["bigger"],
                self.buttons["links"],
                self.search,
                self.buttons["more"],
                self.buttons["settings"],
            ]
            wrap_search = self._strip_row_min_width(folded_row) > width
            if wrap_search:
                top_row = [w for w in folded_row if w is not self.search]
                fold_attach = (
                    self._strip_row_min_width(top_row, extra=self._strip_row.spacing())
                    > width
                )
        self._set_search_wrapped(wrap_search)
        self.attach.setVisible(not fold_attach)
        if self._attach_action is not None:
            self._attach_action.setVisible(fold_attach)

    # -- what it shows ----------------------------------------------------------------

    def show_label(self, label: SourceLabel, show_mic: bool) -> None:
        """The app's label (name and colour), and whether its caption
        window shows my speech."""
        if label != self.label:
            self.label = label
            self.setWindowTitle(_tr("{app} - Transcript").format(app=label.name))
        self.list.source_color = label.color
        self.tag.show_label(label, show_mic, self.colors.text)

    def follow(
        self,
        label: SourceLabel,
        translate_into: str,
        show_mic: bool,
        you: SourceLabel,
    ) -> None:
        """Its caption window's choices and the session's, as they are now."""
        self.show_label(label, show_mic)
        self.translate_into = translate_into
        if you != self.list.you:
            self.list.you = you
            self.list.update()
        self._sync_strip()
        self.refresh()

    def set_notice(self, notice: Notice | None) -> None:
        """The session's state over the list's top (Paused, Reconnecting, ...)."""
        self.notice_shown = notice
        if notice is None:
            self.notice.hide()
        else:
            self.notice.setText(notice_text(notice, None))
            self.notice.adjustSize()
            self.notice.show()
        self._place_overlays()

    def set_theme(self, theme: style.Theme) -> None:
        """The window theme changed: dressed and painted in it."""
        if theme == self.theme:
            return
        self.theme, self.colors = theme, TranscriptColors.of(theme)
        self.setStyleSheet(stylesheet(theme))
        self.tag.show_label(self.label, self.tag.mic, self.colors.text)

    def restyle(self) -> None:
        """At the text size now (Windows' changed while it ran): dressed
        again, its minimum and the rail at it, the strip folded to fit."""
        self.setStyleSheet(stylesheet(self.theme))
        self._keep_minimum()
        self.tag.restyle()
        if self.rail.width() > 0:
            self.rail.setFixedWidth(style.px(RAIL_WIDTH))
        self.notice.adjustSize()  # measured again, at the text size now
        self.pill.adjustSize()  # (placed by the resize)
        self.resizeEvent(QResizeEvent(self.size(), self.size()))
        self.list.update()

    def refresh(self) -> None:
        """After the transcript changed: the foot, Back to live, a repaint."""
        foot = self.transcript.foot()
        if foot.searching:
            text = _trn("%Ln match(es)", foot.count)
            if foot.heard_match or foot.edited_match:
                from polyglotic_desktop.ui_next.transcript_editing import match_label

                text += " · " + match_label(
                    heard=foot.heard_match, edited=foot.edited_match
                )
            if foot.earlier:  # the list's lines are searched, not the earlier
                text += " " + _trn("in the newest %Ln line(s)", foot.listed)
        elif not foot.count:
            text = ""  # the list says "Nothing yet - ..."
        elif foot.earlier:  # more kept than listed: say where they are (137)
            text = _tr(
                "the newest {n} of {total} lines · all in Copy all and Save"
            ).format(
                n=QLocale().toString(foot.count),
                total=QLocale().toString(foot.count + foot.earlier),
            )
        else:
            text = _trn("%Ln line(s)", foot.count)
        if foot.count:
            text += " · " + (
                _tr("following") if foot.following else _tr("scrolled back")
            )
        if foot.count and not foot.searching and not self.kept:
            text += " · " + _tr("not kept after you quit")
        if text != self.foot.text():
            self.foot.setText(text)
        if foot.following and not self._reviewing_recording:
            self.pill.hide()
        else:
            self._live_text = (
                _tr("Back to live · {n} new").format(n=foot.new)
                if foot.new
                else _tr("Back to live")
            )
            self._live_short = _tr("Back to live")
            self._fit_live_pill()
            self.pill.adjustSize()
            self.pill.show()
        self._place_overlays()
        self.list.changed()

    def _place_overlays(self) -> None:
        width = self.list.width() - self.list.bar.width()
        if self.pill.isVisible():
            self._fit_live_pill()
            self.pill.adjustSize()
            self.pill.move(
                (width - self.pill.width()) // 2,
                self.list.height() - self.pill.height() - 10,
            )
        if self.notice.isVisible():
            self.notice.move((width - self.notice.width()) // 2, 6)

    # -- the learner's choices ----------------------------------------------------------

    def set_search(self, query: str) -> None:
        with spans.span("transcript.search"):
            self.transcript.search(query)
            self._sync_saved_marks()
            self.refresh()

    def set_text_size(self, size: float) -> None:
        """This transcript's own text size: live, the window keeps its size."""
        with spans.span("transcript.text_size"):
            self.transcript.set_text_size(size)
            if self.transcript.text_size == self.choices.text_size:
                return
            self.choices = replace(self.choices, text_size=self.transcript.text_size)
            self.refresh()
        self.changed.emit()

    def step_text(self, steps: int) -> None:
        self.set_text_size(stepped(self.transcript.text_size, steps))

    def go_live(self) -> None:
        if self.live_player is not None:
            self.live_player.stop()
        if self.list.said_now:
            self.list.said_now = {}
        if self._reviewing_recording:
            self._reviewing_recording = False
            self.list.focused_line = None
        self.transcript.go_live()
        self.refresh()

    def set_live_keys(self, keys: str) -> None:
        """Cache Back to live's OS-written key for its pill and tip."""
        self.pill.set_key(keys)
        self.pill.setToolTip(live_tip(keys))
        self._fit_live_pill()

    def _fit_live_pill(self) -> None:
        width = self.list.width() - self.list.bar.width() - 12
        self.pill.setText(self._live_text, self._live_short)
        self.pill.fit(width)

    # -- the rail -------------------------------------------------------------------------

    def _rail_showing(self) -> bool:
        return self.popover_open or (
            rail_inline(self.width(), style.text_scale()) and self.choices.rail_open
        )

    def toggle_rail(self) -> None:
        """Settings: the rail slides in or out - or, narrower than 700 px,
        opens as a popover over the list."""
        with spans.span("transcript.rail"):
            if rail_inline(self.width(), style.text_scale()):
                self.choices = replace(
                    self.choices, rail_open=not self.choices.rail_open
                )
                self._show_rail(self.choices.rail_open, self.animate)
                self.changed.emit()
            elif self.popover_open:
                self.close_popover()
            else:
                self._open_popover()
            self._sync_strip()

    def _show_rail(self, shown: bool, animate: bool) -> None:
        """The rail beside the list, or not; sliding, if `animate`."""
        if self.popover_open:
            self.close_popover()
        if shown:
            self._fill_rail()
        self._slide.stop()
        target = style.px(RAIL_WIDTH) if shown else 0
        if shown:
            self.rail.show()
        if not animate:
            self._rail_width(target)
            self._slid()
            return
        self._slide.setStartValue(self.rail.width() if self.rail.isVisible() else 0)
        self._slide.setEndValue(target)
        self._slide.start()

    def _fill_rail(self) -> None:
        """Every panel not made yet, now: the rail is opening."""
        while self._makers:
            self._make_panel()

    def _make_panel(self) -> None:
        with spans.span("transcript.rail_panel"):
            panel = self._makers.pop(0)()
            self.rail.add_panel(panel)
            panel.ensurePolished()  # dressed now, not when the rail opens

    def _prepare_rail(self) -> None:
        """One step of making the rail ready, then the next on the next turn
        of the event loop: each panel made, the rail laid out at the size it
        opens at, then its first screenful drawn once out of sight. No one
        slot does it all (a fresh process's first Look panel reads the
        system's fonts), and the first click on Settings only shows it."""
        self._preparing = False
        if self._makers:
            self._make_panel()
        elif self._predrawn < 2:
            self._predraw_rail()
        else:
            return
        if self._makers or self._predrawn < 2:
            self._preparing = True
            QTimer.singleShot(0, self, self._prepare_rail)

    def _predraw_rail(self) -> None:
        """The rail sized as it will open and laid out (the first call), then
        its first screenful drawn once, unseen (the second): its words
        wrapped at the width they'll show at, its glyphs ready. A hidden
        rail takes no room beside the list, whatever its width."""
        if not self.rail.panels or self.rail.isVisible():
            self._predrawn = 2
            return
        column = self.rail.widget()
        if column is None:
            self._predrawn = 2
            return
        if self._predrawn == 0:
            with spans.span("transcript.rail_layout"):
                self.rail.ensurePolished()
                self.rail.setFixedWidth(style.px(RAIL_WIDTH))
                self.rail.resize(style.px(RAIL_WIDTH), max(1, self.list.height()))
                QApplication.sendEvent(
                    self.rail, QResizeEvent(self.rail.size(), QSize())
                )  # the scroll area places its viewport and column now
                layout = column.layout()
                if layout is not None:
                    layout.activate()
        else:
            with spans.span("transcript.rail_predraw"):
                shown = min(column.height(), max(1, self.list.height()))
                column.grab(QRect(0, 0, column.width(), shown))
        self._predrawn += 1

    def _rail_width(self, width: object) -> None:
        self.rail.setFixedWidth(int(width))  # type: ignore[call-overload]

    def _slid(self) -> None:
        if self.rail.width() == 0:
            self.rail.hide()

    def _open_popover(self) -> None:
        """The rail over the list's right, under the strip: the same widget,
        taken out of the row beside the list - never given another parent,
        which would dress its panels afresh."""
        self._slide.stop()
        self._fill_rail()
        self.body.removeWidget(self.rail)
        self.rail.setFixedWidth(style.px(RAIL_WIDTH))
        self.popover_open = True
        self._place_popover()
        self.rail.show()
        self.rail.raise_()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)  # a press elsewhere closes it

    def _place_popover(self) -> None:
        column = self.rail.widget()
        wanted = column.sizeHint().height() if column is not None else 0
        height = min(self.list.height(), max(200, wanted))
        width = style.px(RAIL_WIDTH)
        self.rail.setGeometry(self.width() - width, self.list.y(), width, height)

    def close_popover(self) -> None:
        """The popover closed; the rail back beside the list, hidden."""
        if not self.popover_open:
            return
        self.popover_open = False
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self.rail.hide()
        self.rail.setFixedWidth(0)
        self.body.addWidget(self.rail)
        self._sync_strip()

    def _in_rail(self, widget: QObject) -> bool:
        """`widget` is the rail or inside it - a list one of its choices
        drops down included."""
        found: QObject | None = widget
        while found is not None:
            if found is self.rail:
                return True
            found = found.parent()
        return False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent)
            and self.line_navigation is not None
            and watched is self.search
        ):
            self._sync_find()
        if (
            self.popover_open
            and event.type() == QEvent.Type.MouseButtonPress
            and not self._in_rail(watched)
            and watched is not self.buttons.get("settings")
        ):
            self.close_popover()
        return False

    def _back_by_key(self) -> bool:
        if self.line_navigation is None or not self.line_navigation.isVisible():
            return False
        self._back_to_words()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if self._workspace.currentWidget() is not self._live_view:
            # A replayed session (`show_recorded`) has its own Find and keys;
            # the live view's hidden controls never take them (HQ 2841).
            super().keyPressEvent(event)
            return
        if event.key() == Qt.Key.Key_Escape and self.popover_open:
            self.close_popover()
            return
        search = getattr(self, "search", None)
        if (
            event.key() == Qt.Key.Key_Escape
            and search is not None
            and search.hasFocus()
            and search.text()
        ):  # Esc in the search clears it: every line again (polyglotic-hq 133)
            search.clear()
            return
        window_action = self._local_keys.window_action(self, event)
        if window_action is WindowAction.FIND:
            self._focus_search()
            event.accept()
            return
        typing = isinstance(QApplication.focusWidget(), TYPING)
        if window_action is WindowAction.BACK and self._back_by_key():
            event.accept()
            return
        if not typing and event.text() in ("[", "]"):
            self._step_saved(-1 if event.text() == "[" else 1)
            event.accept()
            return
        if (
            event.matches(QKeySequence.StandardKey.Copy)
            and not event.isAutoRepeat()
            and not typing
            and self.list.copy_by_key()
        ):
            event.accept()
            return
        super().keyPressEvent(event)

    # -- copy and save -------------------------------------------------------------------

    def _export(self, captions: list[Caption], kind: str) -> str:
        languages = self.transcript.languages()
        seconds = self.transcript.seconds()
        names = {str(code): shown_name(str(code)) for code in languages}
        you = self.list.you.name
        if kind == "srt":
            return as_srt(captions, languages, self.transcript.started_at, seconds)
        # the times the list shows: this PC's (the exports' own default is
        # UTC, as stored)
        zone = self.list.zone or datetime.now().astimezone().tzinfo
        if kind == "csv":
            # its "source" column names the app - or "You" - on every row: it
            # was always empty, so two apps' saved files couldn't be told
            # apart (polyglotic-hq 184, 203; 062's #86 put it there)
            sources = {
                caption.source_id: you if caption.by_you else self.label.name
                for caption in captions
            }
            return as_csv(captions, languages, zone, sources, seconds)
        return as_text(
            captions,
            languages,
            names,
            you,
            zone,
            seconds=seconds,
            respoken=_tr("re-spoken"),
        )

    def text(self) -> str:
        """What Copy all copies: the whole session's lines (or, searching,
        the matches shown), as text."""
        return self._export(self.transcript.captions_kept(), "text")

    def copy_all(self) -> None:
        QGuiApplication.clipboard().setText(self.text())

    def _copy_all_clicked(self) -> None:
        """Copy all on the strip: copied, and the button says "✓ Copied" for
        a moment, as the lookup card's Copy does (polyglotic-hq 333, 360) -
        never narrower meanwhile, so the strip doesn't shift under the mouse."""
        self.copy_all()
        button = self.buttons["copy"]
        button.setMinimumWidth(button.sizeHint().width())
        button.setText(f"✓ {copied()}")
        self._copied_shown.start(COPIED_MS)

    def _copy_all_chosen(self) -> None:
        """Copy all in "…": copied, and "Copied" by the mouse (the menu has
        closed)."""
        self.copy_all()
        say_copied(QCursor.pos(), self)

    def _copied_done(self) -> None:
        button = self.buttons["copy"]
        button.setText(_tr("Copy all"))
        button.setMinimumWidth(0)

    def _copy_line(self, key: int, part: str = "both") -> None:
        """Copy the line's text, with optional original-only or translation-only copies."""
        line = next((ln for ln in self.transcript.lines if ln.key == key), None)
        if line is None:
            return
        captions = self.transcript.captions.captions_of([line])
        languages = self.transcript.languages()
        seconds = self.transcript.seconds()
        rows = []
        for caption in captions:
            if part != "translation":
                rows.append(caption.original)
            if part != "said":
                rows.append(translation_text(caption, languages, seconds))
        text = "\n".join(filter(None, rows))
        if text:
            QGuiApplication.clipboard().setText(text)
            say_copied(QCursor.pos(), self)

    def save_as(self) -> bool:
        """Save transcript as...: Windows' save dialog, opening in the folder
        saved to last or Documents - never the install folder an update
        replaces (polyglotic-hq 244) - and the transcript written where it
        says, or a message saying why it couldn't be. True if it was saved
        (Quit's question goes on then: polyglotic-hq 334)."""
        return self._save_document(
            self.save_folder,
            self.save_to,
            _tr("Text (*.txt);;Subtitles (*.srt);;Spreadsheet (*.csv)"),
        )

    def save_to(self, path: Path) -> None:
        """The transcript - the whole session's, or as searched - saved to
        `path`: text, SRT or CSV by its extension."""
        suffix = path.suffix.lower()
        kind = {".srt": "srt", ".csv": "csv"}.get(suffix, "text")
        content = self._export(self.transcript.captions_kept(), kind)
        # CSV with a byte-order mark, so Excel reads it as UTF-8
        encoding = "utf-8-sig" if kind == "csv" else "utf-8"
        path.write_text(content, encoding=encoding, newline="")

    # -- events ---------------------------------------------------------------------------

    def keep_to(self, area: Rect) -> None:
        """On the work area `area`: its minimum kept to it (`_keep_minimum`)."""
        self._area = area
        self._keep_minimum()

    def _keep_minimum(self) -> None:
        """Its minimum at the text size now (MIN_SIZE times it), but never
        more than MOST_OF_AREA of its work area: at a large text size on a
        small screen the minimum was taller than the screen, and the window
        opened at it - arrows on every edge, none moving (polyglotic-hq
        586, as the main window's)."""
        width, height = style.px(MIN_SIZE.width), style.px(MIN_SIZE.height)
        if self._area is not None:
            width = min(width, round(self._area.width * MOST_OF_AREA))
            height = min(height, round(self._area.height * MOST_OF_AREA))
        self.setMinimumSize(width, height)

    def resizeEvent(self, event: QResizeEvent) -> None:
        if (
            self.isVisible()
            and self.parentWidget() is None
            and not self.isMaximized()
            and not self.isMinimized()
        ):
            size = (self.width(), self.height())
            if size != self.choices.size:  # opened at it next time (586)
                self.choices = replace(self.choices, size=size)
                self.changed.emit()
        self._fold()
        inline = rail_inline(self.width(), style.text_scale())
        if self.popover_open:
            if inline:
                self.close_popover()
            else:
                self._place_popover()
        if not inline and not self.popover_open and self.rail.isVisible():
            self._slide.stop()
            self._rail_width(0)
            self.rail.hide()
        elif inline and self.choices.rail_open and not self.rail.isVisible():
            self._show_rail(True, animate=False)
        self._sync_strip()
        self._place_overlays()

    def hideEvent(self, event: QHideEvent) -> None:
        self._recording_poll.stop()
        self.close_popover()

    def showEvent(self, event: QShowEvent) -> None:
        self.poll_recording()
        if rail_inline(self.width(), style.text_scale()) and self.choices.rail_open:
            self._show_rail(True, animate=False)
        elif self._makers and not self._preparing:
            self._preparing = True
            QTimer.singleShot(0, self, self._prepare_rail)
        self._fold()
        self.refresh()
