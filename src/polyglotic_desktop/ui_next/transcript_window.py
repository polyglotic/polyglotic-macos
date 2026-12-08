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
  the list itself says "Nothing yet - finished captions collect here." or
  "No matches." (today's wording).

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
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from pathlib import Path

from PySide6.QtCore import (
    QEvent,
    QLocale,
    QObject,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QAction,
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
    QShortcut,
    QShowEvent,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QSizePolicy,
    QToolButton,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.vocabulary import Changed, Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.transcript import (
    as_csv,
    as_srt,
    as_text,
    translation_text,
)
from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next import glyphs, reading_lines, style, wheel
from polyglotic_desktop.ui_next.above_all import to_rect
from polyglotic_desktop.ui_next.caption_layout import (
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
    Mark,
    char_under,
    span_rects,
)
from polyglotic_desktop.ui_next.caption_marks import Learner
from polyglotic_desktop.ui_next.caption_selection import lookup_span, word_rects
from polyglotic_desktop.ui_next.caption_window import (
    LivePill,
    Marked,
    live_tip,
    notice_text,
)
from polyglotic_desktop.ui_next.copying import (
    COPIED_MS,
    TYPING,
    copied,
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
    LineActionKey,
    LineSpeaker,
    add_to_menu,
    by_key,
    listen_action,
)
from polyglotic_desktop.ui_next.line_actions import (
    actions as declared_line_actions,
)
from polyglotic_desktop.ui_next.lookup_card import (
    LookupCard,
    better_voice_steps,
    dismiss_text,
    never_again_text,
)
from polyglotic_desktop.ui_next.os_words import hotkeys_here
from polyglotic_desktop.ui_next.save_folder import SaveFolder
from polyglotic_desktop.ui_next.selection_reading import SAID_NOW, SelectionReading
from polyglotic_desktop.ui_next.sentence_card import (
    retry_sentence_save,
    saved_to_text,
    say_it_text,
)
from polyglotic_desktop.ui_next.toast import show_toast
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
    Notice,
    stepped,
)
from polyglotic_desktop.ui_next.views.captions import Line, original_utterance
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.scroll import Anchor, Placed
from polyglotic_desktop.ui_next.views.sentences import (
    SavedLines,
    Selected,
    SentenceVocabulary,
    forget_unsaved,
    line_sentence,
    save_occurrence,
    selected_sentence,
)
from polyglotic_desktop.ui_next.views.tone import vibrant
from polyglotic_desktop.ui_next.views.transcript import (
    MIN_SIZE,
    MOST_OF_AREA,
    RAIL_WIDTH,
    Spot,
    Transcript,
    TranscriptChoices,
    match_spans,
    rail_inline,
    selected_pieces,
    selected_spans,
    selected_text,
)

PAD = 16
FOCUSED_LINE_ALPHA = tunable(
    "transcript_focused_line_alpha",
    0.16,
    "ratio",
    (0.08, 0.30),
    source="933 actions-1: visible focus tint without obscuring caption text",
)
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
)
"""The transcript's type: a page to read, not captions over a video."""
YOU = "#7c9cff"
""""You" (my speech), as everywhere."""


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("TranscriptWindow", text, None, n)


log = logging.getLogger(__name__)


def _style_for(look: CaptionLook) -> CaptionStyle:
    """The transcript type with the learner's reading-line choices."""
    return replace(
        STYLE,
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
QWidget#transcript_window\\.strip QToolButton {{ background: transparent;
  border: 1px solid transparent; border-radius: 6px; padding: 3px 6px; }}
QWidget#transcript_window\\.strip QToolButton:hover {{ background: {c.surface_2}; }}
QWidget#transcript_window\\.strip QToolButton:checked {{ background: {c.surface_3}; }}
QWidget#transcript_window\\.strip QToolButton[chip="true"] {{ border: 1px solid {c.border}; }}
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
  background: transparent; border: 1px solid transparent; padding: 1px 0; }}
QWidget#SessionHeading QLineEdit#PageTitle:focus {{ border-color: {c.focus}; }}
QWidget#SessionPlayback {{ background: {c.surface}; border-top: 1px solid {c.border}; }}
QPushButton#SessionPlay {{ background: {c.accent}; color: {c.accent_text};
  border-radius: 14px; min-width: {style.px(40)}px; }}
QWidget#SessionPlayback QPushButton#history\\.delete_audio {{
  color: {c.readable(theme["DANGER"]).name()}; border-color: {c.border}; }}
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


class CaptionLineCanvas(QWidget):
    """Caption lines painted with the caption layout engine.

    This is the reusable line surface for the live transcript and its Saved
    view.  Window chrome, live-following policy, and the transcript model stay
    outside the canvas.
    """

    copy_wanted = Signal(int, str)
    """A line's key and what of it to copy: "both" (as Copy all writes
    it), "said" (what was said) or "translation" (polyglotic-hq 333)."""
    text_step = Signal(int)
    """Ctrl+wheel: the text a step bigger (1) or smaller (-1)."""
    scrolled = Signal()
    line_clicked = Signal(int)
    saved_changed = Signal()

    def __init__(
        self,
        transcript: Transcript,
        colors: TranscriptColors,
        learner: Learner | None = None,
        you: SourceLabel | None = None,
        parent: QWidget | None = None,
        look: CaptionLook | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("transcript_window.list")
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.transcript = transcript
        self.colors = colors
        self.learner = learner
        self.you = you or SourceLabel("You", YOU)
        self.tone = (0, 0)
        """The caption windows' contrast and vibrance (`set_tone`; 481)."""
        self.zone: tzinfo | None = None  # None: this PC's time zone
        self._readings = reading_lines.sources(learner) if learner else None
        initial_style = _style_for(look) if look is not None else STYLE
        initial_readings = (
            self._readings(
                look.reading_past, look.respelling_past, look.japanese_reading
            )
            if look is not None and self._readings is not None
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
        """Reads the selection aloud from its menu (polyglotic-hq 495)."""
        self.said_now: dict[int, list[Words]] = {}
        """The word being read aloud, by line key: lit behind it."""
        self.hovered: Marked | None = None
        """The word under the mouse: drawn softly behind, looked up."""
        self.hovered_line: int | None = None
        """The caption block under the mouse (for Ctrl+C with no selection)."""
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
        self._saved_occurrences: SavedLines = {}
        self.line_speaker: LineSpeaker | None = None
        self.line_for: Callable[[object], LineRef | None] = lambda _key: None
        self.sentence_vocabulary: SentenceVocabulary | None = None
        self._saving_lines: set[int] = set()
        """Its lines in Saved sentences (`SavedLines`): a line heard is one
        bookmark; kept up to date by `learning_changed`."""
        self.bar = QScrollBar(Qt.Orientation.Vertical, self)
        self.bar.setObjectName("transcript_window.scrollbar")
        self.bar.setCursor(Qt.CursorShape.ArrowCursor)
        self.bar.valueChanged.connect(self._bar_moved)
        self.focused_line: int | None = None
        self.saved_only = False

    @property
    def lines(self) -> tuple[Line, ...]:
        """Lines currently exposed by this canvas, in transcript order."""
        lines = self.transcript.lines
        if self.saved_only:
            return tuple(line for line in lines if line.key in self._saved_occurrences)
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
        return self.engine.laid(line, self._width(), self._scale())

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
            line.heard,
            line.respoken,
            px,
            self.you,
        )
        found = self._headings.get(line.key)
        if found is not None and found.said == said:
            self._headings.move_to_end(line.key)
            return found
        found = self._headings[line.key] = self._lay_heading(line, said, px)
        if len(self._headings) > LINES_LAID_OUT:
            self._headings.popitem(last=False)
        return found

    def _lay_heading(self, line: Line, said: tuple[object, ...], px: int) -> _Heading:
        time = line.started_at.astimezone(self.zone)
        parts = [f"{time:%H:%M:%S}"]
        you = None
        at = len(parts[0])
        if line.by_you:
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
        return _Heading(said, layout, text_line.height(), you)

    # -- marks, drawn at paint time -----------------------------------------------------

    def marks(self, line: Line, row: int) -> Sequence[Mark]:
        """A row's search-match marks; ordinary words retain the row ink."""
        found: list[Mark] = []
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

    def learning_changed(self, what: str) -> None:
        """Refresh supported reading and saved-sentence presentation."""
        # a sentence unsaved elsewhere (the Words page, its caption window):
        # its line's bookmark empty again
        if what == Changed.SENTENCES.value and forget_unsaved(self._saved_occurrences):
            self.saved_changed.emit()
            self.update()
        style = self.engine.style
        if what in (Changed.STATUSES.value, Changed.LEVEL.value) and (
            style.follows_known
        ):
            self._lay_out_again(style)

    def set_reading(self, look: CaptionLook) -> None:
        """The caption windows' reading lines, here too: pinyin above
        Chinese, its size, and every word or only the words past what the
        learner knows (369, decision 0155)."""
        style = _style_for(look)
        if style != self.engine.style:
            self._lay_out_again(style)

    def set_tone(self, look: CaptionLook) -> None:
        """The caption windows' contrast and vibrance, here too (481): the
        rows' ink soft or crisp on the window's background and "You" in its
        colour at the vibrance."""
        tone = (look.contrast, look.vibrance)
        if tone != self.tone:
            self.tone = tone
            self._formats.clear()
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

    def set_colors(self, colors: TranscriptColors) -> None:
        self.colors = colors
        self._formats.clear()
        self.update()

    # -- what shows ---------------------------------------------------------------------

    def changed(self) -> None:
        """The transcript changed: repaint, if what it shows did."""
        if self.transcript.revision != self._drawn_revision:
            self.update()

    def _placed(self) -> list[Placed[Line]]:
        return self.transcript.scroll.placed(
            self.lines, self._height, self._view_height(), self._gap()
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        with spans.span("transcript.paint"):
            self._paint()

    def _paint(self) -> None:
        colors = self.colors
        lines = self.lines
        placed = self._placed()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(colors.background))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        painter.save()
        painter.setClipRect(QRectF(0, PAD, self.width(), self._view_height()))
        ink = Ink(
            QColor(colors.text),
            QColor(colors.translation),
            QColor(colors.faint),
            1.0,
            panel=colors.background,
            contrast=self.tone[0],
        )
        width = self._width()
        self.placed, self.drawn = [], []
        for item in placed:
            line = item.line
            heading = self._heading(line)
            top = PAD + item.top
            painter.setPen(QColor(colors.faint))
            heading.layout.draw(
                painter, QPointF(PAD, top), self._heading_marks(heading)
            )
            laid = self._laid(line)
            rows_top = top + heading.height + HEADING_GAP * self._scale()
            at = QPointF(PAD, rows_top)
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
            if self.hovered_line == line.key:
                glyphs.paint(
                    painter,
                    self.save_glyph(line.key),
                    self._save_rect(line.key),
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
        rows = {row.index: row for row in laid.rows}
        for index, begin, end in spans:
            row = rows.get(index)
            if row is None:
                continue
            for rect in span_rects(row.layout, begin, end):
                painter.drawRect(rect.translated(at.x(), at.y() + row.top))

    def _paint_said_now(
        self, painter: QPainter, line: Line, laid: LaidLine, at: QPointF
    ) -> None:
        """Behind the word being read aloud, if it's in `line` (495)."""
        words = self.said_now.get(line.key)
        if not words:
            return
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(SAID_NOW)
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
            return _tr("No matches.")
        if self.saved_only:
            save = by_key(declared_line_actions(), LineActionKey.SAVE)
            key = save.shortcut.toString(QKeySequence.SequenceFormat.NativeText)
            return _tr(
                "Nothing saved yet - press {key} on a caption to save it."
            ).format(key=key)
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

    def show_line(self, key: int) -> bool:
        """Anchor the viewport at `key`, without changing the search."""
        lines = self.lines
        at = bisect.bisect_left(lines, key, key=lambda line: line.key)
        if at == len(lines) or lines[at].key != key:
            return False
        self._focus_line(key)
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

    def save_glyph(self, key: int) -> glyphs.Glyph:
        """Line `key`'s bookmark: filled while it is in Saved sentences."""
        return (
            glyphs.Glyph.SAVE_FILLED
            if key in self._saved_occurrences
            else glyphs.Glyph.SAVE
        )

    def _save_rect(self, key: int) -> QRectF:
        """The hovered transcript line's bookmark, in list coordinates."""
        side = style.px(24)
        line = next((rect for found, rect in self.placed if found.key == key), None)
        if line is None:
            return QRectF()
        return QRectF(line.right() - side, line.top(), side, side)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._press is not None:  # the left button is down: a drag selects
            far = (pos - self._press).manhattanLength()
            self._dragging = self._dragging or far >= QApplication.startDragDistance()
            if self._dragging:
                self._drag_to(pos)
            return
        line = self.line_at(pos.y())
        self.hovered_line = line.key if line is not None else None
        word = self._marked_at(pos)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if word is not None
            or (line is not None and self._save_rect(line.key).contains(pos))
            else Qt.CursorShape.ArrowCursor
        )
        self._hover(word)

    def leaveEvent(self, event: QEvent) -> None:
        self.hovered_line = None
        self._hover(None)

    def hideEvent(self, event: QHideEvent) -> None:
        """Its transcript window closed or hid: a card pinned from here goes
        too (polyglotic-hq 133)."""
        if self.card is not None:
            self.card.closed_with(self)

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
        if line is not None and self._save_rect(line.key).contains(pos):
            self.save_line(line)
            self._press = None
            event.accept()
            return
        spot = self.spot_at(pos)
        shift = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        if shift and self.anchor is not None and spot is not None:
            self.head = spot
            self.update()
            return
        self._press, self._dragging = pos, False
        self.anchor = self.head = spot
        if self.say_it is not None:  # a new selection: no more reading it
            self.say_it.stop_for(self)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._press is None:
            super().mouseReleaseEvent(event)
            return
        dragged, self._press, self._dragging = self._dragging, None, False
        if dragged:
            return
        line = self.line_at(event.position().y())
        if line is not None:
            self.line_clicked.emit(line.key)
        word = self._marked_at(event.position())
        found = self.word_at(word) if word is not None else None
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
                        index = text_line.xToCursor(pos.x() - origin.x())
                        best = ((down, across), (line.key, row.index, index))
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

    def sentence_selected(self) -> Selected | None:
        """What's selected, as a sentence to save (polyglotic-hq 459)."""
        if self.anchor is None or self.head is None:
            return None
        pieces = selected_pieces(self.lines, self.anchor, self.head)
        return selected_sentence(pieces, self._speaker)

    def _speaker(self, line: Line) -> str:
        if line.by_you:
            return self.you.name
        window = self.window()
        label = getattr(window, "label", None)
        return label.name if isinstance(label, SourceLabel) else ""

    def use_say_it(self, reading: SelectionReading | None) -> None:
        """The selection menu's Say it reads through `reading`; the word it
        says lights here (polyglotic-hq 495)."""
        if self.say_it is not None:
            self.say_it.lit.disconnect(self._said_now)
        self.say_it = reading
        if reading is not None:
            reading.lit.connect(self._said_now)

    def _said_now(self, owner: object, words: dict[int, list[Words]]) -> None:
        if owner is self and words != self.said_now:
            self.said_now = words
            self.update()

    def better_voice(self, reading: SelectionReading, language: str) -> QMessageBox:
        """Read in a basic voice (polyglotic-hq 518): how to add a better
        one, "Don't show again" for the language and Dismiss - a box over
        the transcript, which has the keyboard already (no caption window's
        to keep)."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Information)
        box.setWindowTitle(say_it_text())
        box.setText(better_voice_steps(language))
        box.setCheckBox(QCheckBox(never_again_text(language), box))
        box.addButton(dismiss_text(), QMessageBox.ButtonRole.AcceptRole)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)

        def done(_result: int) -> None:
            ticked = box.checkBox().isChecked()
            if reading.notice_for(self) is not None:
                reading.dismiss(ticked)

        box.finished.connect(done)
        box.open()
        return box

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
        for line, laid, at in self.drawn:
            rows = [(row, QPointF(at.x(), at.y() + row.top)) for row in laid.rows]
            found = char_under(rows, pos)
            if found is None:
                continue
            row, _, index = found
            return Marked.from_hit(learner, line, row, row.row.text, index)
        return None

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
        for line, laid, at in self.drawn:
            if line.key != marked.key:
                continue
            row = next((r for r in laid.rows if r.index == marked.row), None)
            if row is None:
                return None
            origin = QPointF(at.x(), at.y() + row.top)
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
            return marked.lookup_word(
                row.row.text,
                line,
                row.row,
                self.transcript.captions.caption(line.key),
                (*anchors, area),
                self.transcript.captions.fallbacks,
            )
        return None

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
        declared = declared_line_actions(saved=line.key in self._saved_occurrences)
        if self.learner is not None:
            add_to_menu(
                menu,
                by_key(declared, LineActionKey.SAVE),
                lambda: self.save_line(line),
            )
        if self.line_speaker is not None:
            utterance = original_utterance(line)
            saved = self._saved_occurrences.get(line.key)
            playing = bool(
                utterance is not None
                and self.line_speaker.playing(
                    utterance[0],
                    utterance[1],
                    str(saved[1]) if saved is not None else None,
                )
            )
            add_to_menu(
                menu,
                listen_action(playing),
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
        return menu

    def listen_line(self, line: Line) -> bool:
        """Listen: a saved line's own recorded clip first, else the original
        row in the PC's voice, through the injected Speaker port."""
        return self.line_speaker is not None and self.line_speaker.listen_line(
            line, self._saved_occurrences
        )

    def save_line(self, line: Line) -> bool:
        """Toggle one transcript occurrence in Saved sentences."""
        learner = self.learner
        if learner is None or line.key in self._saving_lines:
            return False
        # taken out first: unsaving publishes the change `learning_changed`
        # follows, while this runs
        already = self._saved_occurrences.pop(line.key, None)
        if already is not None:
            vocabulary, sentence_id = already
            vocabulary.unsave_sentence(sentence_id)
            self.saved_changed.emit()
            self.update()
            return True
        found = line_sentence(line, self._speaker, self.transcript.captions.caption)
        if found is None:
            return False

        def start() -> None:
            if line.key in self._saving_lines or line.key in self._saved_occurrences:
                return
            self._saving_lines.add(line.key)
            if self.sentence_vocabulary is None:
                keep(learner.of(found.language).vocabulary)
            else:
                self.sentence_vocabulary(found.language, keep)

        def keep(vocabulary: Vocabulary | None) -> None:
            self._saving_lines.discard(line.key)
            saved = (
                save_occurrence(vocabulary, found, line, self.line_for)
                if vocabulary is not None
                else None
            )
            if saved is None:
                retry_sentence_save(self, QCursor.pos(), start)
                return
            assert vocabulary is not None
            sentence_id, category_name = saved
            self._saved_occurrences[line.key] = (vocabulary, sentence_id)
            if isValid(self):
                self.saved_changed.emit()
                show_toast(saved_to_text(category_name), self, QCursor.pos())
                self.update()

        start()
        return line.key in self._saving_lines or line.key in self._saved_occurrences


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
    """Native window and tabs shared by live and kept transcripts."""

    def __init__(
        self,
        title: str,
        theme: style.Theme | None = None,
        *,
        owner: QWidget | None = None,
    ) -> None:
        super().__init__(owner, Qt.WindowType.Window)
        self.setObjectName("transcript_window")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.theme = theme or style.current()
        # Applying the sheet before the child tree is built avoids a repolish
        # and first-frame delay when the learner opens the window.
        self.setStyleSheet(stylesheet(self.theme))
        self.setWindowTitle(title)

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


class TranscriptWindow(TranscriptShell):
    """One app's transcript window. `choices` are what it remembers (text
    size, rail); its caption window's choices and the session's are shown
    by `follow`, and asked for through its signals."""

    changed = Signal()
    """Its choices changed (text size, rail open)."""
    language_wanted = Signal(str)
    """Its caption window's language (ORIGINAL_ONLY: none), from the strip."""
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
    ) -> None:
        """`theme`: the window theme (default: the new interface's now);
        `card`: the lookup card the caption windows share (none: no lookup);
        `panels`: what makes each of the session's panels for its rail -
        made one per turn of the event loop once the window shows
        (`_prepare_rail`), or all at once if the rail opens first;
        `save_folder`: where Save transcript as... opens (none: Documents,
        this window's last save remembered while it's open)."""
        super().__init__(_tr("{app} - Transcript").format(app=label.name), theme)
        self.key = key
        self.transcript = transcript
        self.label = label
        self.choices = choices
        self.colors = TranscriptColors.of(self.theme)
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
        self._keep_minimum()

        column = QVBoxLayout(self)
        self._column = column
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_strip())
        self.line_navigation: QWidget = None  # type: ignore[assignment]
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.list = CaptionLineCanvas(
            transcript, self.colors, learner, you, self, look=look
        )
        self.list.card = card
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

        self.popover_open = False
        """The rail floats over the list's right (narrower than 700 px)."""

        self.resize(720, 520)
        self.show_label(label, False)
        self._sync_strip()
        self.refresh()
        if self._defer_secondary_controls:
            QTimer.singleShot(
                SECONDARY_CONTROLS_DELAY_MS, self._build_secondary_controls
            )

    def _build_tabs(self) -> QWidget:
        tabs, self.transcript_tab, self.saved_tab = self._transcript_tabs(
            self._show_tab
        )
        self._sync_tabs()
        return tabs

    def _sync_tabs(self) -> None:
        count = len(self.list._saved_occurrences)
        self.saved_tab.setText(self._saved_tab_text(count))
        self.transcript_tab.setChecked(not self.list.saved_only)
        self.saved_tab.setChecked(self.list.saved_only)

    def _show_tab(self, saved: bool) -> None:
        self.list.show_saved(saved)
        self._sync_tabs()
        self.refresh()

    def _saved_line_clicked(self, key: int) -> None:
        if not self.list.saved_only:
            return
        self._show_tab(False)
        self.show_line(key)

    def _build_line_navigation(self) -> QWidget:
        """The controls shown while a saved occurrence is being inspected."""
        bar = QWidget(self)
        bar.setObjectName("transcript_window.line_navigation")
        row = QHBoxLayout(bar)
        row.setContentsMargins(12, 4, 12, 4)
        self.line_back = QPushButton(_tr("Back"), bar)
        self.line_previous = QPushButton(_tr("Previous saved line"), bar)
        self.line_next = QPushButton(_tr("Next saved line"), bar)
        self.line_find = QPushButton(_tr("Find"), bar)
        for button in (
            self.line_back,
            self.line_previous,
            self.line_next,
            self.line_find,
        ):
            row.addWidget(button)
        row.addStretch(1)
        self.line_previous.clicked.connect(lambda: self._step_saved(-1))
        self.line_next.clicked.connect(lambda: self._step_saved(1))
        self.line_find.clicked.connect(self.search.setFocus)
        self.line_back.clicked.connect(self._back_to_words)
        self._navigation_keys: tuple[int, ...] = ()
        self._return_to: tuple[str, int] | None = None
        bar.hide()
        self.line_navigation = bar
        return bar

    def _ensure_line_navigation(self) -> None:
        """Build the normally hidden saved-line controls on their first use."""
        if self.line_navigation is not None:
            return
        self._build_secondary_controls()
        self._column.insertWidget(1, self._build_line_navigation())

    def show_saved_line(
        self, key: int, saved_keys: Sequence[int], *, row_id: str = "", offset: int = 0
    ) -> bool:
        """Open and tint a live line, retaining the exact Words viewport place."""
        if not self.show_line(key):
            return False
        self._ensure_line_navigation()
        available = {line.key for line in self.transcript.lines}
        self._navigation_keys = tuple(k for k in saved_keys if k in available)
        self._return_to = (row_id, offset)
        assert self.line_navigation is not None
        self.line_navigation.show()
        self._sync_saved_marks()
        return True

    def _step_saved(self, amount: int) -> bool:
        current = self.list.focused_line
        if current is None:
            return False
        if self.line_navigation is not None and not self.line_navigation.isHidden():
            if not self._navigation_keys:
                return False
            try:
                at = self._navigation_keys.index(current)
            except ValueError:
                at = 0
            key = self._navigation_keys[(at + amount) % len(self._navigation_keys)]
            return self.list.show_line(key)

        lines = self.transcript.lines
        at = bisect.bisect_left(lines, current, key=lambda line: line.key)
        if amount > 0 and (at == len(lines) or lines[at].key != current):
            at -= 1
        learner = self.list.learner
        saved: dict[tuple[Vocabulary, str], set[int]] = {}
        for offset in range(1, len(lines) + 1):
            line = lines[(at + amount * offset) % len(lines)]
            if line.key in self.list._saved_occurrences:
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
        keys = [line.key for line in self.transcript.lines]
        positions = tuple(
            keys.index(key) for key in self._navigation_keys if key in keys
        )
        self.list.bar.setProperty("savedMarks", positions)
        self.list.bar.setAccessibleDescription(
            _tr("Saved line marks: {count}").format(count=len(positions))
        )

    def _back_to_words(self) -> None:
        if self._return_to is not None:
            self.back_wanted.emit(*self._return_to)
        assert self.line_navigation is not None
        self.line_navigation.hide()

    def show_line(self, key: int) -> bool:
        """Show one live-session caption at the top of the transcript."""
        if self.list.saved_only:
            self.list.show_saved(False)
            self._sync_tabs()
        if not self.list.show_line(key):
            return False
        if self.line_navigation is not None and not self.line_navigation.isHidden():
            self.line_navigation.hide()
            self._navigation_keys = ()
            self._sync_saved_marks()
        self.list.setFocus()
        return True

    def show_caption(self, caption_id: CaptionId) -> bool:
        """Show the line with this caption identity as `show_line` shows a key."""
        keys = {line.caption_id: line.key for line in self.transcript.lines}
        key = keys.get(caption_id)
        return key is not None and self.show_line(key)

    # -- the app strip --------------------------------------------------------------

    def _tool(
        self, name: str, text: str, tip: str = "", chip: bool = False
    ) -> QToolButton:
        button = QToolButton(self)
        button.setObjectName(f"transcript_window.{name}")
        button.setText(text)
        button.setToolTip(tip or text)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setProperty("chip", chip)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.buttons[name] = button
        return button

    def _build_strip(self) -> QWidget:
        strip = QWidget(self)
        strip.setObjectName("transcript_window.strip")
        row = QHBoxLayout(strip)
        row.setContentsMargins(12, 8, 12, 8)
        row.setSpacing(6)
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
            "smaller", "A-", hotkeys_here(_tr("Smaller text (Ctrl+wheel)"))
        )
        smaller.clicked.connect(lambda: self.step_text(-1))
        row.addWidget(smaller)
        bigger = self._tool(
            "bigger", "A+", hotkeys_here(_tr("Bigger text (Ctrl+wheel)"))
        )
        bigger.clicked.connect(lambda: self.step_text(1))
        row.addWidget(bigger)
        self._strip_row = row
        if not self._defer_secondary_controls:
            self._build_secondary_controls()
        return strip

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
        search = QShortcut(QKeySequence.StandardKey.Find, self)
        search.activated.connect(self.search.setFocus)
        # Find's line edit claims printable keys while it has focus.
        for key, direction in (("[", -1), ("]", 1)):
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(
                lambda amount=direction: self._step_saved(amount)
            )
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
        more = self._tool("more", "…", _tr("Copy all, Save transcript as…"))
        more.setAccessibleName(_tr("More: Copy all, Save transcript as…"))
        more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._more_menu_ready = False
        more.hide()
        row.addWidget(more)
        settings = self._tool("settings", "⚙ " + _tr("Settings"), _tr("Settings"))
        settings.setAccessibleName(_tr("Settings"))
        settings.setCheckable(True)
        settings.clicked.connect(self.toggle_rail)
        row.addWidget(settings)

    def show_attached(self, attached: bool) -> None:
        """Show the action that changes the transcript's window mode."""
        text = _tr("Pop out") if attached else _tr("Attach")
        tip = _tr("Pop out transcript") if attached else _tr("Attach transcript")
        self.attach.setText(text)
        self.attach.setToolTip(tip)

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

    def _fold(self) -> None:
        """Copy all and Save as… on the strip, or folded into "…" - and
        Settings its gear alone."""
        narrow = self.width() < style.px(FOLD_BELOW)
        if "more" not in self.buttons:
            return
        if narrow and not self._more_menu_ready:
            more = self.buttons["more"]
            menu = QMenu(more)
            menu.addAction(_tr("Copy all"), self._copy_all_chosen)
            menu.addAction(_tr("Save transcript as…"), self.save_as)
            more.setMenu(menu)
            self._more_menu_ready = True
        if narrow == self.buttons["more"].isVisible():
            return
        self.buttons["copy"].setVisible(not narrow)
        self.buttons["save"].setVisible(not narrow)
        self.buttons["more"].setVisible(narrow)
        self.buttons["settings"].setText("⚙" if narrow else "⚙ " + _tr("Settings"))

    # -- what it shows ----------------------------------------------------------------

    def show_label(self, label: SourceLabel, show_mic: bool) -> None:
        """The app's label (name and colour), and whether its caption
        window shows my speech."""
        if label != self.label:
            self.label = label
            self.setWindowTitle(_tr("{app} - Transcript").format(app=label.name))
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
        self.list.set_colors(self.colors)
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
        if foot.following:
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
            self.popover_open
            and event.type() == QEvent.Type.MouseButtonPress
            and not self._in_rail(watched)
            and watched is not self.buttons["settings"]
        ):
            self.close_popover()
        return False

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape and self.popover_open:
            self.close_popover()
            return
        if (
            event.key() == Qt.Key.Key_Escape
            and self.search.hasFocus()
            and self.search.text()
        ):  # Esc in the search clears it: every line again (polyglotic-hq 133)
            self.search.clear()
            return
        if (
            event.matches(QKeySequence.StandardKey.Copy)
            and not event.isAutoRepeat()
            and not isinstance(QApplication.focusWidget(), TYPING)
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
        """A line's right-click Copy: as Copy all writes it ("both"), what
        was said alone ("said") or its translation alone ("translation")."""
        line = next((ln for ln in self.transcript.lines if ln.key == key), None)
        if line is None:
            return
        captions = self.transcript.captions.captions_of([line])
        if part == "said":
            text = "\n".join(caption.original for caption in captions)
        elif part == "translation":
            languages = self.transcript.languages()
            seconds = self.transcript.seconds()
            text = "\n".join(translation_text(c, languages, seconds) for c in captions)
        else:
            text = self._export(captions, "text")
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
        self.close_popover()

    def showEvent(self, event: QShowEvent) -> None:
        if rail_inline(self.width(), style.text_scale()) and self.choices.rail_open:
            self._show_rail(True, animate=False)
        elif self._makers and not self._preparing:
            self._preparing = True
            QTimer.singleShot(0, self, self._prepare_rail)
        self.refresh()
