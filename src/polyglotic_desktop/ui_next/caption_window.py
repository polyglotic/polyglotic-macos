"""W1, the caption window: one app's captions over that app (polyglotic-hq
project 109's structure, section 2; the interaction specs 10.1-10.4).

A frameless, always-on-top, translucent window that is shown without taking
focus, but takes focus when the learner clicks its text so its in-window
hotkeys work. Its parts:
- **the canvas** (`Canvas`): the captions, newest at the bottom, painted
  from the caption layout engine; the panel behind them; the listening
  mark; the empty text;
- **the hover strip**: 28 px over the top of the canvas, shown 80 ms after
  the mouse comes over an unlocked window and gone 300 ms after it leaves.
  It is drawn over the captions - nothing moves (108's bug 4) - and covers
  whole rows: a label or row it would cut isn't drawn (113). It holds
  the source's name, dot and mic mark, the language, preset and timing
  chips, re-speak when offered, a capped plan's usage ring beside the mic
  (`usage`, polyglotic-hq 684: it stays at every step), and the lock,
  report, settings and close icons. As space runs out the name elides and the chips shorten, then
  the name becomes a dot and the chips become icons (polyglotic-hq 635).
  The gear opens the same dropdowns for chips that have overflowed.
- **the first window's set-up** (`caption_set_up`, 465): the first
  caption window on a PC asks its three language choices in it, once,
  never blocking - its first caption closes it; as a joined window's
  column too, and joining or separating doesn't end it (554);
- **the settings popover** (`settings_popover`) beside the settings
  button: Translate into (or Original only), Show my speech here, the
  timing, Text size (A- / A+), All caption settings...,
  Copy all captions, Open transcript, Join
  windows, Stop captioning - no Position: it's moved by hand (the user's
  rehearsal feedback F8, 249). Every control is one named action (`controls`) the
  strip or the popover draws;
- **copying** (polyglotic-hq 333): the settings' Copy all captions (its
  Copy the newest caption went in polyglotic-hq 339), and a right-click on a caption copies that one - finished captions, as the
  transcript's Copy writes them (time, "You" on the learner's own, what
  was said, its translation), to the clipboard and nowhere else; the
  notice line says it was copied. The window never has the keyboard, so
  there's no key for it; and **selecting** (polyglotic-hq 358, decision
  0150; `caption_selection`): a drag from a word out of its clause and
  side selects across lines, clauses and captions, kept until a click
  elsewhere or Esc, copied by a right-click on it or Ctrl+C while one of
  the app's windows has the keyboard;
- **the notice line** over the top band (under the header if both show);
  **Back to live · N new** over the bottom band while scrolled back;
- **the lookup** (`lookup_card`, one card every window shares): the word
  under the mouse - by the word split - is drawn softly behind, with its
  word links (links "On hover"); resting on it shows its lookup; a press
  on it looks it up (pinned), and a drag from it within its clause and
  side selects text for copying - a press on a
  word never moves the window (109's
  10.3).

Every edge and corner resizes, anchored to the opposite one (centred
presets symmetric); a drag anywhere else moves it, snapping to the
presets; both are clamped to the work area, and every step lays out again
in the same frame (`views.placement`). Text size changes live and the
window keeps its size; Ctrl+wheel steps it too.

A window is a stack of captions the size the learner set (the Strip, a
window whose height followed the newest caption, went in polyglotic-hq
272: "The strip toggle feels bad, probably remove that").

**Nothing moves under the mouse** (109's rule): while the mouse is on a
caption's words in an unlocked window, the view holds - so a click a
moment late still lands on the word that was under it (polyglotic-hq
145). Captions are never held for it (583, the user, 2026-11-21: "The
mouse shouldn't hold up delivery"): they come in past the view, Back to
live counts them, and the view goes live in one glide `VIEW_GRACE_SEC`
after the mouse comes off the words or leaves. Over the panel around the
text, the hover band or an edge nothing holds (polyglotic-hq 554).

After `fade_after` seconds of quiet it fades out, and comes back with the
next caption - or when the mouse rests on it (109's "fades to 0 except in
hover"). A faded window is invisible to the mouse too: Windows passes the
mouse through to what's underneath, so it hears nothing (polyglotic-hq
141). While it's faded and unlocked it looks where the mouse is instead,
every `POINT_POLL_MS`; resting on it for `POINT_REST` looks brings it back
(a mouse passing over doesn't). Locked, it stays click-through and faded.

In a joined window (`joined_window`, 109's 2a) the same window is a
column: a child widget of the joined window, with its own captions,
scroll-back, label, language, text size, my speech and strip (without
lock, which is the window's), while the place, the drags,
the notice line and the fade are the joined window's (`host`).

The window says what the learner did through its signals; `CaptionWindows`
saves its choices and passes on what concerns the session. Holds caption
text: never log it.
"""

import logging
import math
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QCursor,
    QEnterEvent,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QGuiApplication,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QStyle,
    QStyleOptionSlider,
    QToolButton,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.vocabulary import Changed, Vocabulary
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionUpdate,
    Language,
)
from polyglotic_desktop.core.listening.display import (
    LIVE_TRAIL,
    DisplayOptions,
    LanguageLabel,
    LongLines,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.core.listening.established import CORRECTION_SEC
from polyglotic_desktop.core.listening.selection import Place, Selection
from polyglotic_desktop.core.listening.sources import (
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.listening.transcript import as_text
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.core.shared.language_rules import ReadingLine, rules
from polyglotic_desktop.core.shared.open_beta import UsageMeter
from polyglotic_desktop.perf import spans, trace
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next import audio_clips, reading_lines, style
from polyglotic_desktop.ui_next import maintenance as maintenance_words
from polyglotic_desktop.ui_next.above_all import (
    CAPTION_TASKBAR,
    PASSIVE_TOOL_FLAGS,
    CaptionTopLevel,
    ScreenWorkArea,  # noqa: F401
    screen_work_areas,  # noqa: F401
    set_click_through,
    to_qrect,
    to_rect,  # noqa: F401
    work_areas,
)
from polyglotic_desktop.ui_next.above_all import (
    CAPTION_WINDOW_FLAGS as WINDOW_FLAGS,
)
from polyglotic_desktop.ui_next.caption import canvas as _caption_canvas
from polyglotic_desktop.ui_next.views.caption_window import NOTICE_EDGE

ACCENT = _caption_canvas.ACCENT
AROUND = _caption_canvas.AROUND
BAND_ALPHA = _caption_canvas.BAND_ALPHA
BAND_HEIGHT = _caption_canvas.BAND_HEIGHT
BAR_CONTRAST = _caption_canvas.BAR_CONTRAST
COVER_FADE_SEC = _caption_canvas.COVER_FADE_SEC
DOT_PX = _caption_canvas.DOT_PX
GLYPH_PX = _caption_canvas.GLYPH_PX
HIT_TESTED = _caption_canvas.HIT_TESTED
HOVERED = _caption_canvas.HOVERED
HOVER_BLOCK_PAD_X = _caption_canvas.HOVER_BLOCK_PAD_X
HOVER_BLOCK_PAD_Y = _caption_canvas.HOVER_BLOCK_PAD_Y
LABEL_CONTRAST = _caption_canvas.LABEL_CONTRAST
LINE_ACTION_BORDER = _caption_canvas.LINE_ACTION_BORDER
LINE_ACTION_MARGIN = _caption_canvas.LINE_ACTION_MARGIN
LINE_ACTION_SIDE = _caption_canvas.LINE_ACTION_SIDE
LOADING_PERIOD = _caption_canvas.LOADING_PERIOD
LOCKED_ALPHA = _caption_canvas.LOCKED_ALPHA
LOCK_SPOT_AROUND = _caption_canvas.LOCK_SPOT_AROUND
MARK_LIT_ALPHA = _caption_canvas.MARK_LIT_ALPHA
MARK_RADIUS = _caption_canvas.MARK_RADIUS
MARK_THICK = _caption_canvas.MARK_THICK
MARK_TRACK_ALPHA = _caption_canvas.MARK_TRACK_ALPHA
MIC_PX = _caption_canvas.MIC_PX
MIN_PANEL = _caption_canvas.MIN_PANEL
SELECTED = _caption_canvas.SELECTED
TEXT = _caption_canvas.TEXT
TEXT_DIM = _caption_canvas.TEXT_DIM
UNTURNED = _caption_canvas.UNTURNED
BarInk = _caption_canvas.BarInk
Canvas = _caption_canvas.Canvas
Marked = _caption_canvas.Marked
PAINT_ERROR_LOG_INTERVAL_SEC = _caption_canvas.PAINT_ERROR_LOG_INTERVAL_SEC
Page = _caption_canvas.Page
PanelInsets = _caption_canvas.PanelInsets
_row_key = _caption_canvas._row_key
_row_letters = _caption_canvas._row_letters
band_alpha = _caption_canvas.band_alpha
band_bottom_y = _caption_canvas.band_bottom_y
band_height = _caption_canvas.band_height
bar_ink = _caption_canvas.bar_ink
bookmark_reserve = _caption_canvas.bookmark_reserve
copies_exactly = _caption_canvas.copies_exactly
dot_inks = _caption_canvas.dot_inks
draw_panel = _caption_canvas.draw_panel
high_contrast = _caption_canvas.high_contrast
linked_with = _caption_canvas.linked_with
paint_dots = _caption_canvas.paint_dots
paint_loading = _caption_canvas.paint_loading
panel_insets = _caption_canvas.panel_insets
panel_picture = _caption_canvas.panel_picture
reduced_motion = _caption_canvas.reduced_motion
shade = _caption_canvas.shade
shown_links = _caption_canvas.shown_links
whose_captions = _caption_canvas.whose_captions


from polyglotic_desktop.core.listening.line_keys import LineKey
from polyglotic_desktop.core.listening.window_actions import WindowAction
from polyglotic_desktop.ui_next.caption_copy import (
    activate_caption_window,
    caption_line_text,
    copy_line_by_key,
    copy_line_with_translations,
    handle_caption_copy_key,
)
from polyglotic_desktop.ui_next.caption_delay import delay_text
from polyglotic_desktop.ui_next.caption_layout import (
    LINK_GAP_PX,
    LINK_PX,
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
    LaidRow,
)
from polyglotic_desktop.ui_next.caption_marks import CaptionMarks, Panel
from polyglotic_desktop.ui_next.caption_selection import (
    HeldSelection,
    held_rects,
    lookup_span,
    place_at,
    visible_line_rects,
)
from polyglotic_desktop.ui_next.caption_set_up import CaptionSetUp
from polyglotic_desktop.ui_next.caption_surface import PAD
from polyglotic_desktop.ui_next.copying import (
    copy_focus_is_ours,
    saved_feedback,
)
from polyglotic_desktop.ui_next.follow_trace import record_window, watch_window
from polyglotic_desktop.ui_next.glyphs import Glyph, icon, paint, text_width
from polyglotic_desktop.ui_next.languages import (
    in_sentence,
    language_name,
    shown_name,
    spoken_name,
    spoken_names,
)
from polyglotic_desktop.ui_next.line_actions import (
    UNDO_TOAST_SEC,
    LineAction,
    LineActionKey,
    LineSpeaker,
    LocalKeys,
    SavedOccurrences,
    UndoUnsave,
    actions,
    by_key,
    key_tooltip,
    listen_action,
)
from polyglotic_desktop.ui_next.line_karaoke import CanvasLineKaraoke
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.os_words import (
    hotkeys_here,
    on_a_mac,
    pc_mac_or_linux,
    pc_or_mac,
)
from polyglotic_desktop.ui_next.resize_handle import CURSORS, GRIP, PanelResizeCursor
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.sentence_card import retry_sentence_save
from polyglotic_desktop.ui_next.settings_popover import (
    COLUMN_ROWS,
    KEYBOARD_BAR_ROWS,
    LANGUAGE_ROWS,
    ROWS,
    KeyState,
    SettingsPopover,
)
from polyglotic_desktop.ui_next.strip_tips import (
    KeptNoticeBar,
    NoticeLabel,
    StripTips,
)
from polyglotic_desktop.ui_next.system_move import SystemMoveMixin
from polyglotic_desktop.ui_next.toast import show_toast
from polyglotic_desktop.ui_next.unlock_spot import UnlockSpot
from polyglotic_desktop.ui_next.usage import LOW_COLOUR, UsageRing
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.app_choices import AppChoice
from polyglotic_desktop.ui_next.views.arrivals import (
    FRAME_MS,
    effective,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    TRANSLATION_SIZES,
    CaptionLook,
    LineChoices,
    Notice,
    Notices,
    TextEdge,
    WindowChoices,
    intro_seconds,
    shows,
    stepped,
    stepped_translation,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,
    CAPTION_WINDOW_LINES,
    CaptionLines,
    Labels,
    Line,
    LineDisplay,
    line_time,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    CARD_BAR_PX,
    LINK_FADE_SEC,
    SCROLL_BAR_EDGE_PX,
    SCROLL_BAR_FADE_SEC,
    SCROLL_BAR_IDLE_SEC,
    VIEW_GRACE_SEC,
)
from polyglotic_desktop.ui_next.views.contrast import (
    minimum_panel_opacity,
    readable_on,
)
from polyglotic_desktop.ui_next.views.flow import Cut, FlowOptions
from polyglotic_desktop.ui_next.views.lab import (
    Join,
    changes_at,
    newness,
)
from polyglotic_desktop.ui_next.views.lookup import Learner, WordAt
from polyglotic_desktop.ui_next.views.placement import Edge, Preset, Rect, Size
from polyglotic_desktop.ui_next.views.respeaking import MIC_METER_WIDTH
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.sentence_playback import target_for_line
from polyglotic_desktop.ui_next.views.sentences import (
    SavedKey,
    SentenceVocabulary,
    forget_unsaved,
    line_sentence,
    save_occurrence,
    saved_key,
)
from polyglotic_desktop.ui_next.views.tone import (
    EDGE_PASSES,
    OUTLINE_SOLID,
    caption_text_colour,
    edge_colour,
    reading_weight,
    vibrant,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow

log = logging.getLogger(__name__)


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


NOTICE_GAP = 8
"""The least room between the notice line and the strip's label and
buttons either side of it; half of it between the line and the captions
under it."""
"""The corners of a word's box under the mouse and of the strip's buttons:
the interface's small radius (`style`'s small buttons and list items, the
transcript's hovered word). Both were 5 px, on no scale (polyglotic-hq
376, 403)."""
"""The hover band over the top of the canvas, in pixels at 100 % text size:
it grows with Windows' text size (`band_height`), as does all the window's
chrome - its captions keep the window's own text size (A- / A+)."""


def line_action_radius() -> int:
    """The hover Save/Copy buttons' corners: the pill's, inside its border
    and margin (`LINE_ACTION_MARGIN`)."""
    return MARK_RADIUS - LINE_ACTION_BORDER - LINE_ACTION_MARGIN


def least_size(least: Size) -> Size:
    """A window's minimum (`MIN_PANEL`) at the text size now:
    wide enough for its hover band."""
    return Size(style.px(least.width), least.height)


STRIP = ("links", "lock", "report", "settings") + (
    ("minimise", "stop") if CAPTION_TASKBAR else ("stop",)
)
"""The hover strip's buttons at its right.
Word links opens its class legend on hover (polyglotic-hq 731).
Report a problem is shown for alpha testers (275)."""
DESTINATIONS = ("transcript", "saved_sentences")
"""The strip's single way out, after Word links: never folded
away, so the window's least width has room for it. A joined window shows it
once, on its first column: its last holds the window's own lock and settings,
about as wide, so the joined window is no wider for it - at 200 % three
columns with one in every column outgrew a 1920 px screen
(`test_no_column_is_narrower_than_its_strip_needs`)."""
STRIP_BUTTONS = (STRIP[0], *DESTINATIONS, *STRIP[1:])
"""The strip's buttons left to right: Word links, the way out, then
lock, report, settings and close - close stays at the far right."""
BAND_IN_MS = 80
BAND_OUT_MS = 300
STILL_OVER_MS = 250
"""While the mouse is over a window, how often it checks the mouse is
still there: Windows can lose the leave (after locking and unlocking it,
polyglotic-hq 272). The idle timers' floor (`perf.budgets.IDLE_TIMER`)."""
"""Normal hover bar opacity (0–1). Its controls can need more on a clear panel."""
"""At 100 % text size: the width holds the hover band, so it grows with
the text size (`least_size`); the height holds captions, at their own."""
FADE_SEC = 0.375
POINT_POLL_MS = 100
"""How often a faded window looks whether the mouse is on it."""
POINT_REST = 2
"""Looks in a row the mouse is on a faded window before it comes back
(100-200 ms): resting on it, not passing over."""
"""The listening mark's reference thickness at 100% text size."""
"""The dots' faint and lit alpha, in the window's original colour."""
LOCKED_SEC = 4.0
FIRST_LOCKED_SEC = 12.0
"""How long the first lock says at length how to unlock (Linux, 570)."""
"""How long a window says how to unlock it, on locking; then only its
corner says the hotkey, faintly (F10, 249)."""
"""The locked corner's words: faint, to be seen when looked for."""
"""How far past the locked corner's lock and hotkey resting the mouse
offers Unlock (`UnlockSpot`, polyglotic-hq 398)."""
FEW_ROWS = 3
"""At this many text rows or fewer, A+ says how to get more."""
"""The band's icons' and the label's mic's sizes at 100 % text size
(`glyphs`: drawn, the sizes Windows' icon font had there)."""
ACCENT_TEXT = "#0d1220"
CORRECTION = "#f0a070"
"""A quiet correction's words (polyglotic-hq 494, decision 0228): warm, as
487's mock-up had them, and readable on the look's panel - held a moment,
then eased back into the row's own colour over `CORRECTION_SEC`."""
"""How far around a line's rows what's drawn with it reaches: a hovered
word's highlight, a dotted mark under its last row."""
"""Behind the word under the mouse (today's), on a dark panel - on a light
one (Paper's) the same in black (`shade`): white there was invisible."""
"""Horizontal padding of the soft tint around a hovered caption block, in px."""
"""Vertical padding of the soft tint around a hovered caption block, in px."""
"""Side length of each hover Save/Copy icon button at 100% text size, in px."""
"""The hover Save/Copy pill's border and its margin around the buttons, in
px. The buttons' corners are the pill's (`MARK_RADIUS`) less both, so the
curves run together: 3 px, on the interface's scale. They were 4, off it
(the UI lab's design check, polyglotic-hq 999)."""
QUIET_HOVERED = 14
"""The quiet view's word under the mouse and its partner (477): under a
third of `HOVERED`'s tint - lit quietly, and a blue word still reads on it
(at 24, 4.2:1 in the UI lab)."""
"""Behind a phrase being dragged across."""
"""Under an unlocked window's panel, to its square corners: Windows passes
the mouse through a translucent window's pixels that have no alpha at all,
and the panel's rounded corners left a third of each corner's resize zone
(`placement.CORNER_ZONE`) bare - a press on a window's very corner reached
the app underneath instead (the user, 2026-11-16, polyglotic-hq 398:
"sometimes I can't modify caption window size"; measured on a private
desktop). One step of alpha is too little to see."""
COPIED_SEC = 1.5
"""How long the notice line says what was copied (polyglotic-hq 333)."""


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("CaptionWindow", text, None, n)


def live_tip(keys: str) -> str:
    """Back to live's tip, with its binding when one is configured."""
    text = _tr("Back to the newest captions")
    return f"{text} ({keys})" if keys else text


class LivePill(QPushButton):
    """Back to live's words and its quieter, optional keycap.

    The labels are laid out once rather than assembled during paint. Keeping
    the key separate lets it lose the pill's accent weight and disappear
    independently when room is tight (polyglotic-hq 1022). The pill is as
    wide as what it shows, measured in its styled fonts: where the window is
    too narrow it says less in steps - the key goes first, then the count,
    and only then are the words cut with "…" - and never clips. Its full
    words and key stay its accessible name, and are in its tip whenever it
    says less.
    """

    KEY_INK_ALPHA = 220
    """The keycap's ink opacity, as an alpha from 0 to 255 (useful range
    220-255). Quieter than the words' full ink, but 220 keeps the key at
    least 4.5:1 on the accent, the UI lab's contrast floor: 5.05:1 on the
    caption window's pill, where 1022's 170 was 3.51:1 (the 0.1.14 train's
    languages run, 2026-11-29)."""
    KEY_TEXT_PX = 12
    """The keycap's text size, in px at 100 % (`style.px`): the type scale's
    smallest step (`tools.ui_lab.design.TYPE_SCALE`, 12-28), as the words'
    own. 11 drew 14 px at Normal, off the scale (polyglotic-hq 1097); the
    key stays quieter by its weight (400 to the words' 600) and its ink
    (`KEY_INK_ALPHA`), not by size."""
    KEY_RADIUS_PX = 3
    """The keycap's corner radius, in px: the stylesheet's scale (`tools.
    ui_lab.design.RADII`: 2, 3, 6, 8, 9, 10, 12). 4 was off it (polyglotic-hq
    1097); 3, the nearest step, keeps a key's squarer corners inside the
    rounder pill (9 px here, 10 in the transcript)."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._text = ""
        self._short = ""
        self._key = ""
        self._tip = ""
        self._available = 1 << 20
        row = QHBoxLayout(self)
        self._row = row
        row.setContentsMargins(14, 3, 14, 3)
        row.setSpacing(7)
        self.words = QLabel(self)
        self.words.setObjectName("live_pill.words")
        self.keycap = QLabel(self)
        self.keycap.setObjectName("live_pill.keycap")
        for label in (self.words, self.keycap):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(label)
        self.keycap.hide()

    def setText(self, text: str, short: str = "") -> None:
        """The pill's words, and the shorter ones without the count that it
        says where the window is too narrow for `text`."""
        self._text = text
        self._short = short or text
        self._refit()

    def text(self) -> str:
        return self._text

    def set_key(self, key: str) -> None:
        """Cache the OS-written key when the binding changes, never at paint."""
        self._key = key
        self.keycap.setText(key)
        self._refit()

    def setToolTip(self, tip: str) -> None:
        self._tip = tip
        self._refit()

    def name(self) -> str:
        """What a screen reader says: the full words, and the key if any."""
        return f"{self._text} ({self._key})" if self._key else self._text

    def sizeHint(self) -> QSize:
        """As wide as what it shows (QPushButton's own hint is for its text,
        which is always empty here); as tall as `_height`, whatever shows, so
        the room the captions leave it never changes with the key."""
        return QSize(self.minimumWidth(), self._height())

    def _height(self) -> int:
        """Room for the words and, while a key is bound, its keycap - shown
        or dropped - inside the row's margins; never less than the button's
        own hint. That hint is for its empty text in the button's own font
        (17 px in the caption window, whose style sheet sizes only the
        labels), and with its width fixed its minimum height stays 0: the
        pill was a strip, its words and key cut and its corners square
        (polyglotic-hq 1100). The words' line height, not their hint: they
        are empty until the pill first shows, and the captions are held to
        this room before then."""
        self.ensurePolished()
        margins = self._row.contentsMargins()
        tallest = self.words.fontMetrics().height()
        if self._key:
            tallest = max(tallest, self.keycap.sizeHint().height())
        needs = margins.top() + tallest + margins.bottom()
        return max(super().sizeHint().height(), needs)

    def fit(self, available_width: int) -> None:
        """Say what fits in `available_width`: drop the keycap before the
        useful words, then the count, and cut the words only at the last."""
        self._available = max(0, available_width)
        self._refit()

    def _refit(self) -> None:
        self.ensurePolished()  # measured in the style sheet's fonts, not the default
        margins = self._row.contentsMargins()
        edges = margins.left() + margins.right()
        spacing = self._row.spacing()
        key_width = self.keycap.sizeHint().width() if self._key else 0
        room = self._available - edges

        metrics = self.words.fontMetrics()

        def needs(words: str) -> int:  # at least the label's own size hint
            drawn = metrics.boundingRect(QRect(0, 0, 4000, 4000), 0, words).width()
            return max(metrics.horizontalAdvance(words), drawn) + 2

        steps = [(self._text, True), (self._text, False), (self._short, False)]
        if not self._key:
            steps = [step for step in steps if not step[1]]
        shown, with_key = self._short, False
        for words, keyed in steps:
            if needs(words) + (spacing + key_width if keyed else 0) <= room:
                shown, with_key = words, keyed
                break
        else:
            shown = metrics.elidedText(
                self._short, Qt.TextElideMode.ElideRight, max(0, room - 2)
            )
        self.words.setText(shown)
        self.words.setFixedWidth(needs(shown))
        self.keycap.setVisible(with_key)
        width = edges + needs(shown) + (spacing + key_width if with_key else 0)
        self.setFixedSize(width, self._height())
        self._row.invalidate()
        name = self.name()
        if self.accessibleName() != name:
            self.setAccessibleName(name)
        said_less = shown != self._text or (bool(self._key) and not with_key)
        tip = f"{name}\n{self._tip}" if said_less and self._tip else self._tip
        if said_less and not self._tip:
            tip = name
        if self.toolTip() != tip:
            super().setToolTip(tip)


def mic_button_tip(on: bool) -> str:
    return _tr("Show my speech here: on") if on else _tr("Show my speech here: off")


def quiet_tip() -> str:
    """The quiet view's button's words on hover (477)."""
    return _tr(
        "Quiet view: captions in grey and gold, only your chosen words in blue, no "
        "underlines. Point at a word to see the word it's linked to"
    )


"""Seconds for the listening mark's dots to light up in turn once (284)."""
"""A dot's radius at 100 % text size."""


"""A label's colour against the look's panel at least: WCAG's 7:1 for small
type, so it still clears 4.5:1 drawn a little faint over a panel that
isn't quite solid (Paper's: 94 %) - 261."""


def one_layout(
    look: CaptionLook, long_lines: LongLines = LongLines.GROUPED
) -> FlowOptions:
    """The one layout's options for `look` (polyglotic-hq 340).

    Every caption-window mode uses the composer.  In particular, the
    translation must be split into composed rows just like the original;
    falling back to Qt's old clause-row pour lets a long translation wrap
    inside one painted row.
    """
    if long_lines is LongLines.DISPLAY_NEW_LINES:
        return FlowOptions(
            Cut.PAIRED,
            share=True,
            split=True,
            join=Join.SPACE,
            show_original=look.show_original,
        )
    return FlowOptions(show_original=look.show_original)


def caption_style(
    look: CaptionLook,
    translation_size: float | None = None,
    mine_only: bool = False,
    long_lines: LongLines = LongLines.GROUPED,
) -> CaptionStyle:
    """The caption layout's style for `look`: its font, and a word link's
    underline - with room under each row while links are underlined (F14) -
    and how your own speech looks (305). A window's own `translation_size` (655): its
    translation's independent scale (None: follow the caption's size).
    `mine_only`: the window captions the mic alone - your speech on the right
    there would be every line, like a chat with no one, so it stays on the
    left."""
    links = shown_links(look)
    style = CaptionStyle(
        family=look.font,
        faces=look.faces,
        weight=QFont.Weight(look.thickness),
        reading_weight=QFont.Weight(reading_weight(look.thickness)),
        link_px=LINK_PX[look.link_line],
        link_gap=LINK_GAP_PX[look.link_gap],
        link_room=look.show_original and links in (WordLinks.COLOURS, WordLinks.ARROWS),
        arrows=look.show_original and links is WordLinks.ARROWS,
        translation_size=translation_size,
        own_right=not mine_only,
        own_bar=True,
        flow=one_layout(look, long_lines),
        reading_lines=frozenset(look.reading_lines),
        reading_share=reading_lines.SHARES[look.reading_size],
        reading_past=look.reading_past,
        respelling_past=look.respelling_past,
        reading_system=look.reading_system,
        japanese_reading=look.japanese_reading,
    )

    return style


def marks_panel(look: CaptionLook) -> Panel:
    """What the supported link and deck marks are drawn on."""
    return Panel(
        look.background,
        look.original,
        look.translation,
        opacity=look.text_opacity,
        vibrance=look.vibrance,
    )


def unfinished_ink(ink: Ink) -> Ink:
    """`ink` with text still being spoken at its own faintness: a
    provisional line dim, a live caption a little dim (the Lab's Text
    still being spoken as it shipped, 284)."""
    return replace(
        ink,
        provisional_alpha=Ink.provisional_alpha,
        live_alpha=Ink.live_alpha,
        unfinished=None,
    )


def look_ink(ink: Ink, look: CaptionLook) -> Ink:
    """`ink` as the look draws it: text still being spoken at its own
    faintness (`unfinished_ink`), pinyin in the colour chosen and linked
    words in their link's colour, readable on the panel (polyglotic-hq
    395). Its contrast and vibrance (481) are applied by `toned`."""
    return toned(
        replace(
            unfinished_ink(ink),
            reading_colour=look.reading_colour,
            reading=QColor(look.reading_custom),
            said_in_link_colours=look.said_in_link_colours,
            translation_in_link_colours=look.translation_in_link_colours,
            readings_in_link_colours=look.readings_in_link_colours,
            panel=look.background,
            panel_opacity=look.text_opacity,
        ),
        look,
    )


def toned(ink: Ink, look: CaptionLook) -> Ink:
    """`ink` at the look's contrast and vibrance (`views.tone`; 481): its
    colours - what was said, the translation (the quiet view's gold), a
    reading's picked colour, text still being spoken's - at the vibrance;
    the contrast for the layout to draw every line's ink at
    (`caption_layout.drawn_ink`). Word links' colours keep theirs: no
    vibrance keeps every two told apart (`caption_marks.LINK_COLORS`)."""
    edge = look.edge
    if edge is TextEdge.NONE and look.text_opacity < minimum_panel_opacity(
        look.background, ink.original.name(), ink.translation.name()
    ):
        edge = TextEdge.OUTLINE
    if (look.contrast, look.vibrance, edge) == (0, 0, TextEdge.NONE):
        return ink

    def vivid(colour: QColor | None) -> QColor | None:
        if colour is None:
            return None
        return QColor(vibrant(colour.name(), look.vibrance))

    def row(colour: QColor) -> QColor:
        return QColor(
            caption_text_colour(colour.name(), look.background, look.vibrance)
        )

    return replace(
        ink,
        original=row(ink.original),
        translation=row(ink.translation),
        reading=vivid(ink.reading),
        unfinished=vivid(ink.unfinished),
        contrast=look.contrast,
        vibrance=look.vibrance,
        edge=edge,
    )


def spoken_in(heard: Sequence[str]) -> str:
    """What a caption's line says was spoken: "Mandarin + English" (`Labels.
    spoken`). One function, not a new lambda each time: labels made again
    from an unchanged look compare equal, and the view keeps its lines - a
    new lambda each time rebuilt every caption's line on each step of a
    look drag (polyglotic-hq 367)."""
    return spoken_names(str(language) for language in heard)


def reading_hint(language: str = "zh") -> str:
    """Said once, on a finished caption with Chinese or Japanese in it, to
    a learner with its dictionary and its reading line off (369, decision
    0155; 511) - under Readings, its own section since 470."""
    if rules(language).reading is ReadingLine.FURIGANA:
        return _tr("Furigana above Japanese: turn it on in Settings, under Readings")
    return _tr("Pinyin above Chinese: turn it on in Settings, under Readings")


HINTED_LINES = (ReadingLine.PINYIN, ReadingLine.FURIGANA)
"""The reading lines the one-time hint tells of (`reading_hint`)."""


READING_HINT_SEC = 10.0
"""How long the pinyin hint shows."""


def word_hint() -> str:
    """Said once, on the first finished caption a window shows, until the
    learner's first lookup (polyglotic-hq 160: people didn't find that the
    words are clickable; 176)."""
    return _tr("Click any word to look it up")


def save_hint() -> str:
    return _tr("Hover a caption and click the bookmark to save it")


def panel_hint() -> str:
    return _tr("Saved. Open the side panel to see it.")


def notice_text(notice: Notice, retry_in: int | None) -> str:
    """The notice line's wording (087 section 5.5) - the same words on
    every caption window, the joined window, a transcript and Home's
    banner. A busy time: the server slows live updates (`pace`), so
    "slowed" where 087 drew "paused", and "busy time" for any hour.
    Stopped says what to do, in Home's words (polyglotic-hq 235); so do
    Not signed in (Home has Sign in) and Update needed (Home says which
    step, as the update goes - polyglotic-hq 237)."""
    if notice is Notice.RECONNECTING and retry_in:
        return _tr("Reconnecting - trying again in {n} s").format(n=retry_in)
    if notice in _COUNTED and retry_in:
        return _COUNTED[notice]().format(n=retry_in)
    if notice is Notice.MAINTENANCE:  # until when, as Home's title (563)
        until = maintenance_words.notice_until()
        if until is not None:
            return until
    return {
        Notice.PAUSED: _tr("Paused"),
        Notice.RECONNECTING: _tr("Reconnecting"),
        Notice.SERVER_BUSY: _tr("Polyglotic is busy - trying again soon"),
        Notice.NOT_SIGNED_IN: _tr("Not signed in - sign in on Home"),
        Notice.UPDATE_NEEDED: _tr("Update needed - captions paused; see Home"),
        Notice.STOPPED: pc_mac_or_linux(
            _tr("Stopped - quit from the tray and start again"),
            _tr("Stopped - quit from the menu bar and start again"),
            # Linux: GNOME has no tray without an extension (571)
            _tr("Stopped - quit Polyglotic and start it again"),
        ),
        Notice.PLUS_ENDED: _tr("Plus has ended - captions stopped; see Home"),
        Notice.ALLOWANCE_EXHAUSTED: _tr("You’ve used your listening allowance"),
        Notice.CROSS_BORDER_CONSENT_REQUIRED: _tr(
            "Consent is needed to start listening"
        ),
        Notice.MINUTES_USED: _tr("Today's free minutes are used - more at midnight"),
        Notice.FAILING: _tr("Some captions failed - still trying"),
        Notice.UNSTABLE: _tr("Connection unstable - captions may come late"),
        Notice.BUSY: _tr("Busy time - live updates slowed; captions continue"),
        Notice.OFFLINE: _tr("Offline - trying to reconnect"),
        Notice.CANT_REACH: _tr("Can't connect to Polyglotic"),
        Notice.SERVER_RESTARTING: _tr("Polyglotic's server is restarting"),
        Notice.SERVER_PROBLEM: _tr("Polyglotic's server reported an error"),
        Notice.BLOCKED: _tr("Connection blocked by this network - see Home"),
        Notice.NOT_SECURE: _tr("Can't connect securely - see Home"),
        Notice.CLOCK: pc_or_mac(
            _tr("Check this PC's date and time - see Home"),
            _tr("Check this Mac's date and time - see Home"),
        ),
        Notice.TOO_MANY_SESSIONS: pc_or_mac(
            _tr("Open on too many of your PCs - see Home"),
            _tr("Open on too many of your computers - see Home"),
        ),
        Notice.TOO_MANY_TRIES: _tr("Too many sign-in tries"),
        Notice.MAINTENANCE: _tr(
            "Planned maintenance - captions come back by themselves"
        ),
    }[notice]


_COUNTED: dict[Notice, Callable[[], str]] = {
    Notice.OFFLINE: lambda: _tr("Offline - trying again in {n} s"),
    Notice.CANT_REACH: lambda: _tr(
        "Can't connect to Polyglotic - trying again in {n} s"
    ),
    Notice.SERVER_RESTARTING: lambda: _tr(
        "Polyglotic's server is restarting - trying again in {n} s"
    ),
    Notice.SERVER_PROBLEM: lambda: _tr(
        "Polyglotic's server reported an error - trying again in {n} s"
    ),
    Notice.TOO_MANY_TRIES: lambda: _tr(
        "Too many sign-in tries - trying again in {n} s"
    ),
}
"""Why the server can't be reached, counting down to the next try
(polyglotic-hq 251)."""


def locked_text(keys: str) -> str:
    """What a window says when it's locked: how to unlock it - with the
    hotkey as it is now, or where else to, if the hotkey doesn't work here
    (another app has it, or none was registered: the user's rehearsal
    feedback F10, 249; polyglotic-hq 398)."""
    if keys:
        return _tr("Locked - {keys} to unlock").format(keys=keys)
    return pc_mac_or_linux(
        _tr("Locked - unlock on Home or from the tray"),
        _tr("Locked - unlock on Home or from the menu bar"),
        _tr("Locked - unlock on Home"),  # Linux: Home is always there (571)
    )


def first_locked_text(keys: str) -> str:
    """What the first lock on Linux says (polyglotic-hq 546, 570): how to
    unlock again, at more length - the lock in the corner, where resting
    the mouse offers Unlock, and the hotkey where it works; or Home, which
    the app launcher always opens (some Linux desktops have no tray)."""
    if keys:
        return _tr(
            "Locked: clicks now pass through. To unlock, press {keys} or rest the"
            " mouse on the lock in this corner"
        ).format(keys=keys)
    return _tr(
        "Locked: clicks now pass through. To unlock, rest the mouse on the lock"
        " in this corner, or use Home"
    )


def lock_tip(keys: str) -> str:
    """The strip's lock button's tip (a caption window's and a joined
    window's): its hotkey, Ctrl+Alt+L, while that works; without it, how
    to unlock again - read before locking (polyglotic-hq 398)."""
    if keys:
        return _tr("Lock - clicks pass through to what's underneath, {keys}").format(
            keys=hotkeys_here(keys)
        )
    return pc_mac_or_linux(
        _tr(
            "Lock - clicks pass through to what's underneath. To unlock, rest the"
            " mouse on the lock in the corner, or use Home or the tray"
        ),
        _tr(
            "Lock - clicks pass through to what's underneath. To unlock, rest the mouse"
            " on the lock in the corner, or use Home or the menu bar"
        ),
        _tr(
            "Lock - clicks pass through to what's underneath. To unlock, rest the mouse"
            " on the lock in the corner, or use Home"
        ),
    )


def preset_name(preset: Preset) -> str:
    return {
        Preset.BOTTOM_LEFT: _tr("Bottom left"),
        Preset.BOTTOM_CENTRE: _tr("Bottom centre"),
        Preset.TOP_CENTRE: _tr("Top centre"),
        Preset.CUSTOM: _tr("Where I put it"),
    }[preset]


def restore_minimised(window: QWidget) -> Callable[[], None]:
    """What brings back a caption or joined window Windows minimised: out of
    the minimised state, and shown, still without activating it."""

    def restore() -> None:
        if window.isMinimized() and window.isVisible():
            # hidden and shown again, as Ctrl+Alt+H twice: shown without
            # activating it - Qt's restore (setWindowState) activated it, on
            # a real window (272), which a full-screen game can lose to
            window.hide()
            window.setWindowState(
                window.windowState() & ~Qt.WindowState.WindowMinimized
            )
            window.show()

    return restore


@dataclass(frozen=True, slots=True)
class _PointerHit:
    canvas_pos: QPointF
    divider: int | None
    edges: Edge
    over_band: bool
    character: _caption_canvas.CharacterHit | None


@dataclass
class _Selecting:
    """A press on text: a word click looks it up; a drag within its clause
    and side selects a phrase from it, a drag beyond (`across`) selects
    across lines, clauses and captions (358) - character by character,
    never snapped to words (polyglotic-hq 395). `anchor`: the character
    pressed on; `press`: where; `moved`: whether the mouse has gone
    `QApplication.startDragDistance()` from there (till then, a click)."""

    word: Marked
    anchor: int
    press: QPointF = field(default_factory=QPointF)
    across: bool = False
    moved: bool = False
    lookup: bool = True


def drag_distance() -> int:
    """How far the mouse goes from a press before it's a drag, not a
    click: the platform's own (`QApplication.startDragDistance`)."""
    return QApplication.startDragDistance()


@dataclass
class _Drag:
    """A press being dragged: resizing `edges` (none: moving) from `start`
    (the window's place then) at the mouse's `origin`."""

    edges: Edge
    origin: QPointF
    start: Rect
    snapped: Preset = Preset.CUSTOM
    moved: bool = False


def say_resized(window: str, drag: _Drag, place: Rect, least: Size) -> None:
    """A resize drag's outcome in the log - sizes and edges only, no caption
    or app (polyglotic-hq 586: the user's "Conversation mode can't even be
    resized" wasn't seen on a private desktop, so the next try says what
    happened): the edges dragged, the size before and after, and the
    least it may be."""
    start = drag.start
    log.info(
        "%s resized at %s: %d x %d to %d x %d (least %d x %d)%s",
        window,
        drag.edges.name,
        start.width,
        start.height,
        place.width,
        place.height,
        least.width,
        least.height,
        " - unchanged"
        if (start.width, start.height) == (place.width, place.height)
        else "",
    )


def language_chip_label(spoken: str | None, target: Language | None) -> str:
    """The bar's language chip (465): what its app speaks - Detect, or
    the language named - and what it's translated into."""
    #: Short, on a caption window's bar: the language heard (or "Detect")
    #: and the one its captions are translated into
    return _tr("{spoken} → {translation}").format(
        spoken=spoken_name(spoken) if spoken else _tr("Detect"),
        translation=language_name(str(target)) if target else _tr("Original only"),
    )


def chip_text(spoken: str | None, target: Language | None, open_: bool = False) -> str:
    return dropdown_label(language_chip_label(spoken, target) + " ", open_)


def dropdown_label(label: str, open_: bool) -> str:
    label = style.button_text(label)
    return f"{label} {'▴' if open_ else '▾'}"


STRIP_GAP_PX = 3
"""Pixels between adjacent strip items, at least 0. Matches the button gaps."""
SHORT_SOURCE_PX = 40
"""Source-name text to keep before changing tier, at 100% text size.
From 0 px (dot alone) to the natural name width. Leaves a readable prefix."""


class StripLabels(StrEnum):
    FULL = "full"
    SHORT = "short"
    ICONS = "icons"


class _CaptionAction(QAction):
    """A Caption action owns its optional strip presentation.

    The strip's button uses its glyph when it is an icon. The popover
    shows the action's text.
    """

    def __init__(self, text: str, parent: QWidget, glyph: Glyph | None) -> None:
        super().__init__(text, parent)
        self.glyph = glyph
        self.button: QToolButton | None = None


class SourceTag(QWidget):
    """The source's dot and name, quiet-view theme and mic mark.

    The name shortens first, then only the dot and mic mark fit.
    """

    NOTE_MIN = 40
    """The label is shortened to no less than this before the note goes."""
    DOT_WIDTH = 14
    """Pixels for the 8 px dot and its inset, at least 10 px so it fits."""
    END_PAD = 4
    """Pixels after the source tag's content, at least 0."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.label = SourceLabel("", ACCENT)
        self.mic = False
        self.note = ""
        self.dot_only = False
        self.ink = bar_ink(CaptionLook().background)
        """Its words' colours, on its window's panel."""
        self._font = style.ui_font()
        self._font.setWeight(QFont.Weight.DemiBold)
        self._note_font = style.ui_font()
        self.restyle()

    def restyle(self) -> None:
        """Its fonts at the text size now."""
        self._font.setPixelSize(style.px(12))
        self._note_font.setPixelSize(style.px(12))  # never under 12 px (the UI lab)
        self.updateGeometry()
        self.update()

    def show_label(self, label: SourceLabel, mic: bool, note: str = "") -> None:
        if (label, mic, note) == (self.label, self.mic, self.note):
            return
        self.label, self.mic, self.note = label, mic, note
        self.setToolTip(f"{label.name} - {note}" if note else label.name)
        self.setAccessibleName(label.name)
        self.updateGeometry()
        self.update()

    def show_dot(self, dot_only: bool) -> None:
        if self.dot_only != dot_only:
            self.dot_only = dot_only
            self.updateGeometry()
            self.update()

    @property
    def dot_width(self) -> int:
        return self.DOT_WIDTH + self.END_PAD

    @property
    def name_width(self) -> int:
        return QFontMetrics(self._font).horizontalAdvance(self.label.name)

    @property
    def mic_width(self) -> int:
        return style.px(18) if self.mic else 0

    def short_width(self) -> int:
        return self.icon_width() + min(self.name_width, style.px(SHORT_SOURCE_PX))

    def whole_width(self) -> int:
        """Room for its dot, mic mark and whole name; its note, the first
        to go, left out."""
        return self.icon_width() + self.name_width

    def icon_width(self) -> int:
        return self.dot_width + self.mic_width

    def tip_at(self, at: QPoint) -> str:
        """What its hover label says at `at`: on the mic mark, that my speech
        is shown here (polyglotic-hq 395); elsewhere the source's label."""
        if self.mic and at.x() >= self.width() - self.mic_width:
            return _tr(
                "Your speech is shown here: your mic is sent for your captions "
                "only while this is on"
            )
        return self.toolTip()

    def _note_width(self) -> int:
        if not self.note:
            return 0
        return 10 + QFontMetrics(self._note_font).horizontalAdvance(self.note)

    def sizeHint(self) -> QSize:
        width = self.icon_width()
        if not self.dot_only:
            width += self.name_width + self._note_width()
        return QSize(width, style.px(22))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.label.color))
        painter.drawEllipse(QRectF(2, self.height() / 2 - 4, 8, 8))
        if self.dot_only and not self.mic:
            painter.end()
            return
        mic = self.mic_width
        room = self.width() - self.dot_width - mic
        note = 0 if self.dot_only else self._note_width()
        metrics = QFontMetrics(self._font)
        if note and room - note < min(
            self.NOTE_MIN, metrics.horizontalAdvance(self.label.name)
        ):
            note = 0  # too narrow for both: the label alone
        painter.setPen(QColor(self.ink.text))
        painter.setFont(self._font)
        name = metrics.elidedText(
            "" if self.dot_only else self.label.name,
            Qt.TextElideMode.ElideRight,
            room - note,
        )
        painter.drawText(
            QRectF(self.DOT_WIDTH, 0, room - note, self.height()),
            Qt.AlignmentFlag.AlignVCenter,
            name,
        )
        if note:
            painter.setPen(QColor(self.ink.dim))
            painter.setFont(self._note_font)
            painter.drawText(
                QRectF(
                    self.DOT_WIDTH + metrics.horizontalAdvance(name) + 10,
                    0,
                    note,
                    self.height(),
                ),
                Qt.AlignmentFlag.AlignVCenter,
                self.note,
            )
        if self.mic:
            side = style.px(MIC_PX)
            area = QRectF(self.width() - mic, 0, mic - 2, self.height())
            box = QRectF(0, 0, side, side)
            box.moveCenter(area.center())
            paint(painter, Glyph.MIC, box, QColor(self.ink.accent))
        painter.end()


def notice_style() -> str:
    """The notice line's look, at the text size now."""
    return (
        f"background: rgba(25,29,36,0.92); color: {TEXT}; border: 1px solid #262b34;"
        f" border-radius: 9px; padding: 2px 12px; font-size: {style.px(12)}px;"
    )


def fit_notice(notice: QLabel, width: int) -> None:
    """`notice` sized for a window `width` px wide: on one line where that
    keeps NOTICE_EDGE free each side, else wrapped to that room (1893: a
    dated reset ran Get Plus past a narrow window's edge). Measured only
    when its words, font or room change: it's placed at every caption."""
    room = max(1, width - 2 * style.px(NOTICE_EDGE.value))
    key = notice.key() if isinstance(notice, NoticeLabel) else ""
    fitted = f"{room}|{notice.styleSheet()}|{notice.font().key()}|{notice.text()}|{key}"
    if notice.property("fitted") == fitted:
        return
    notice.setProperty("fitted", fitted)
    if notice.wordWrap():
        notice.setWordWrap(False)  # its one line, measured again
    size = notice.sizeHint()
    if size.width() > room:
        notice.setWordWrap(True)
        size = QSize(room, max(notice.heightForWidth(room), size.height()))
    if notice.size() != size:
        notice.resize(size)


def laid_width(widget: QWidget) -> int:
    """How wide the strip's layout makes `widget`: its size hint, or its
    least width where that's more (`fit_glyph`'s buttons: 10 px more at
    100 %, so the strip's sums came short - polyglotic-hq 593)."""
    return max(widget.sizeHint().width(), widget.minimumWidth())


def fit_glyph(button: QToolButton, side: int) -> None:
    """`button`'s icon `side` pixels square, the button as wide as Windows'
    icon font made it (its words' size, `px(12)`), so the band keeps its
    layout."""
    button.setIconSize(QSize(side, side))
    button.setMinimumWidth(0)
    margins = button.sizeHint().width() - side
    button.setMinimumWidth(margins + text_width(style.px(12)))


"""The top bar's words and icons against the panel's colour at least: WCAG's
4.5:1 for text, so its icons clear 1.4.11's 3:1 with room for the game
showing through a panel that isn't quite solid (polyglotic-hq 272: white
icons on Paper's cream were 1.05:1, "impossible to see")."""


def _paint_glyph(
    painter: QPainter,
    glyph: Glyph,
    box: QRectF,
    colour: QColor,
    edge: TextEdge,
) -> None:
    """Paint `glyph` inside `box` with the caption text's edge/halo."""
    if edge is not TextEdge.NONE:
        halo = QColor(edge_colour(colour.name()))
        scale = max(1.0, box.height() / 21.0)
        ink = colour.alphaF()
        if edge is TextEdge.OUTLINE:
            ink = min(1.0, ink / OUTLINE_SOLID)
        device = painter.device()
        dpr = device.devicePixelRatioF() if device is not None else 1.0
        step = 1.0 / dpr if dpr > 0 else 1.0
        for dx, dy, share in EDGE_PASSES[edge]:
            ox = round(dx * scale * dpr) * step
            oy = round(dy * scale * dpr) * step
            halo.setAlphaF(share * ink)
            paint(painter, glyph, box.translated(ox, oy), halo)
    paint(painter, glyph, box, colour)


class MicButton(QToolButton):
    """The bar's own-speech switch: lit with a live level meter while on,
    dim with a slash while off."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("caption_window.band.mic")
        self.setProperty("mic", True)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.level: float | None = None
        self._side = style.px(GLYPH_PX)
        self._pad = style.px(4)
        self._gap = style.px(2)
        self._track = style.px(MIC_METER_WIDTH.value)
        self._width = self._pad * 2 + self._side + self._gap + self._track

    def set_ink(self, ink: BarInk, side: int) -> None:
        self._side = side
        self._pad = style.px(4)
        self._gap = style.px(2)
        self._track = style.px(MIC_METER_WIDTH.value)
        self._width = self._pad * 2 + side + self._gap + self._track
        self.setFixedWidth(self._width)
        self._on = icon(Glyph.MIC, ink.accent, side)
        self._off = icon(Glyph.MIC_OFF, ink.dim, side)
        self._accent = QColor(ink.accent)
        self._dim = QColor(ink.disabled)
        self._track_idle = QColor(ink.disabled)
        self._track_idle.setAlphaF(0.35)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._width, super().sizeHint().height())

    def show_level(self, level: float | None) -> None:
        shown = level if self.isChecked() else None
        if shown != self.level:
            self.level = shown
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        top = (self.height() - self._side) // 2
        if self.isChecked():
            left = self._pad
            self._on.paint(painter, QRect(left, top, self._side, self._side))
            meter_x = left + self._side + self._gap
            speaking = self.level is not None and self.level > 0.0
            painter.fillRect(
                meter_x,
                top,
                self._track,
                self._side,
                self._dim if speaking else self._track_idle,
            )
            if speaking and self.level is not None:
                fill = max(1, round(self.level * self._side))
                painter.fillRect(
                    meter_x, top + self._side - fill, self._track, fill, self._accent
                )
        else:
            left = (self.width() - self._side) // 2
            self._off.paint(painter, QRect(left, top, self._side, self._side))
        painter.end()


def band_style(ink: BarInk | None = None) -> str:
    """The hover band's buttons' look, at the text size now, in `ink` (the
    default panel's if None)."""
    ink = ink or bar_ink(CaptionLook().background)
    base = (
        f"QToolButton {{ background: transparent; color: {ink.text}; border: 1px solid transparent;\n"
        f"  border-radius: {MARK_RADIUS}px; padding: 0 6px; font-size: {style.px(12)}px;\n"
        f"  min-height: {style.px(20)}px; }}\n"
        f"QToolButton:focus {{ border-color: {ink.text}; }}\n"
    )
    if ink.light:
        return (
            f"\n{base}"
            "QToolButton:hover:enabled { background: rgba(20,24,32,0.07); border-color: rgba(20,24,32,0.12); }\n"
            "QToolButton:pressed:enabled { background: rgba(20,24,32,0.12); border-color: rgba(20,24,32,0.18); }\n"
            "QToolButton:checked { background: rgba(255,255,255,0.82); border-color: rgba(20,24,32,0.20); }\n"
            "QToolButton:checked:hover:enabled { background: rgba(255,255,255,0.94); border-color: rgba(20,24,32,0.28); }\n"
            'QToolButton[mic="true"]:checked { background: rgba(255,255,255,0.78); border-color: rgba(20,24,32,0.18); }\n'
            'QToolButton[mic="true"]:checked:hover:enabled { background: rgba(255,255,255,0.92); border-color: rgba(20,24,32,0.26); }\n'
            'QToolButton[mic="true"]:checked:pressed:enabled { background: rgba(20,24,32,0.10); border-color: rgba(20,24,32,0.24); }\n'
            f'QToolButton[record="true"]:checked {{ color: {ink.danger}; background: rgba(255,244,244,0.92); border-color: rgba(180,35,24,0.34); }}\n'
            'QToolButton[record="true"]:checked:hover:enabled { background: rgba(254,234,234,0.96); border-color: rgba(180,35,24,0.48); }\n'
            "QToolButton:checked:disabled { background: rgba(20,24,32,0.05); border-color: rgba(20,24,32,0.10); }\n"
            "QToolButton::menu-indicator { image: none; width: 0; }\n"
        )
    shade = ink.shade
    return (
        f"\n{base}"
        f"QToolButton:hover:enabled {{ background: rgba({shade},0.16); }}\n"
        f"QToolButton:pressed:enabled {{ background: rgba({shade},0.28); }}\n"
        f"QToolButton:checked {{ background: rgba({shade},0.24); }}\n"
        f'QToolButton[mic="true"]:checked {{ background: rgba({shade},0.12); }}\n'
        f'QToolButton[mic="true"]:checked:hover:enabled {{ background: rgba({shade},0.20); }}\n'
        f'QToolButton[mic="true"]:checked:pressed:enabled {{ background: rgba({shade},0.28); }}\n'
        f'QToolButton[record="true"]:checked {{ color: {ink.danger}; }}\n'
        f"QToolButton:checked:disabled {{ background: rgba({shade},0.08); }}\n"
        "QToolButton::menu-indicator { image: none; width: 0; }\n"
    )


"""A row that waited for room fades in where it stays over this long, in
seconds (0.1-1): quick enough to keep up, slow enough not to flash."""


def card_bar_style(ink: BarInk | None = None) -> str:
    ink = ink or bar_ink(CaptionLook().background)
    bar_w = max(2, round(CARD_BAR_PX.value))
    radius = max(1, bar_w // 2)
    return (
        f"QScrollBar:vertical {{ background: transparent; width: {bar_w}px; margin: 0; }}"
        f"QScrollBar::handle:vertical {{ background: rgba({ink.shade},0.36);"
        f" border-radius: {radius}px; min-height: 24px; }}"
        f"QScrollBar::handle:vertical:hover {{ background: rgba({ink.shade},0.58); }}"
        "QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page,"
        " QScrollBar::sub-page { background: transparent; height: 0; }"
    )


class _OverlayScrollBar(QScrollBar):
    """Thin theme-coloured overlay scrollbar that paints over captions with
    smooth fade opacity while preserving native QScrollBar dragging and track paging."""

    def __init__(self, ink: BarInk, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self._ink = ink
        self._opacity = 1.0
        self._transparent_panel = False
        self.setMouseTracking(True)
        self.setStyleSheet(card_bar_style(ink))

    @property
    def opacity(self) -> float:
        return self._opacity

    def set_opacity(self, opacity: float) -> None:
        clamped = max(0.0, min(1.0, opacity))
        if abs(clamped - self._opacity) > 0.001:
            self._opacity = clamped
            self.update()

    def set_ink(self, ink: BarInk, *, transparent_panel: bool = False) -> None:
        changed = ink != self._ink or transparent_panel != self._transparent_panel
        self._ink = ink
        self._transparent_panel = transparent_panel
        if changed:
            self.setStyleSheet(card_bar_style(ink))
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._opacity <= 0.001 or self.maximum() <= self.minimum():
            return
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar,
            opt,
            QStyle.SubControl.SC_ScrollBarSlider,
            self,
        )
        if handle.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(self._opacity)
        radius = self.width() / 2.0
        if self.underMouse() or self.isSliderDown():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade(self._ink, 26))
            painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        if self.isSliderDown():
            fill = QColor(self._ink.accent)
            fill.setAlpha(215)
        elif self.underMouse():
            fill = shade(self._ink, 155)
        else:
            fill = shade(self._ink, 100)
        handle_rect = QRectF(handle)
        if self._transparent_panel:
            outline = (
                QColor(0, 0, 0, 110)
                if self._ink.shade == "255,255,255"
                else QColor(255, 255, 255, 110)
            )
            painter.setPen(QPen(outline, 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(
                handle_rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius
            )
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawRoundedRect(handle_rect, radius, radius)
        painter.end()


def pill_style() -> str:
    """Back to live's look, at the text size now."""
    ink = QColor(ACCENT_TEXT)
    red, green, blue = ink.red(), ink.green(), ink.blue()
    key_ink = f"{red},{green},{blue}"
    return (
        f"QPushButton {{ background: {ACCENT}; border: none; border-radius: 9px; }}"
        f" QLabel#live_pill\\.words {{ color: {ACCENT_TEXT}; background: transparent;"
        f" font-size: {style.px(12)}px; font-weight: 600; }}"
        f" QLabel#live_pill\\.keycap {{ color: rgba({key_ink},{LivePill.KEY_INK_ALPHA});"
        f" background: rgba({key_ink},24); border: 1px solid rgba({key_ink},95);"
        f" border-radius: {LivePill.KEY_RADIUS_PX}px; padding: 0px 4px;"
        f" font-size: {style.px(LivePill.KEY_TEXT_PX)}px;"
        " font-weight: 400; }"
    )


class CaptionWindow(SystemMoveMixin, CaptionTopLevel):
    """One app's caption window. `choices` are what it remembers; `look`,
    the timing, second languages, labels, paused, the notice and the
    listening mark are the session's, set by `CaptionWindows`."""

    changed = Signal()
    language_size_wanted = Signal(str, float)
    size_languages_changed = Signal()
    """Its choices changed (place, text size, mode, language, my speech)."""
    language_changed = Signal()
    mic_changed = Signal()
    lock_wanted = Signal()
    unlock_wanted = Signal()
    """Its Unlock, shown while locked when the mouse rests on its lock
    (`unlock_spot`, polyglotic-hq 398): every window unlocks."""
    hide_wanted = Signal()
    stop_wanted = Signal()
    report_wanted = Signal()
    """An alpha tester's "Report a problem" (polyglotic-hq 275)."""
    """Close: stop captioning this app (= untick it)."""
    transcript_wanted = Signal()
    transcript_line_wanted = Signal(object)
    """Open this app's transcript at one caption from the live session."""
    edit_line_wanted = Signal(object)
    """Open the inline editor for one caption from the live session."""
    saved_sentences_wanted = Signal()
    saved_sentence_wanted = Signal(str, str)
    """The Saved toast's "Open in Polyglotic" (1744): Words at that sentence
    (the language it was spoken in, its id)."""
    line_saved = Signal()
    geometry_changed = Signal(QRect)
    hidden = Signal()
    all_settings_wanted = Signal()
    """All caption settings...: Settings > Captions in the main window."""
    links_wanted = Signal(bool, tuple)
    """The strip's word links button: on or off, for every window (F9) -
    the whole learning view, with the reading lines of this window's
    languages (`readings`; 446)."""
    panel_wanted = Signal(str)
    opacity_wanted = Signal(float)
    """Panel opacity (0 to 1) for this caption window."""
    join_wanted = Signal()
    """Join windows: every caption window into one, a column each (109's 2a)."""
    app_wanted = Signal(str)
    """An app's name, from its settings: caption it here instead (F12, 249)."""
    second_wanted = Signal(str, str)
    """Its settings' "When they already speak ...": a translation language
    and the language its lines already in it are shown in ("": left as they
    are) - by translation language, so for every window with it (263)."""
    start_like_this_wanted = Signal(bool)
    """Its languages' "Start new windows like this", on or off (465)."""
    lyrics_wanted = Signal(bool)
    """A music player's "Lyrics" switch, on or off: songs mode for every
    music player heard on Detect (polyglotic-hq 595, decision 0287)."""
    ask_set_up_wanted = Signal(bool)
    """Its languages' "Ask when a window opens", on or off: the set-up
    again on every window that opens, or never (478)."""
    set_up_done = Signal(bool)
    """Its set-up went: Start captions, or its first caption came (465) -
    with "Use as my default" chosen in it, or not (478)."""
    long_lines_wanted = Signal(str)
    """The settings popover's long lines choice (a `LongLines`' value)."""
    upgrade_wanted = Signal()
    """Get Plus on the notice line (1893)."""

    def __init__(
        self,
        key: str,
        source: SourceId,
        choices: WindowChoices,
        label: SourceLabel,
        look: CaptionLook | None = None,
        index: int = 0,
        mic: SourceId | None = None,
        areas: Callable[[], list[Rect]] = work_areas,
        keys: KeyState | None = None,
        learner: Learner | None = None,
        card: LookupCard | None = None,
        *,
        recording_available: bool = False,
        saved_occurrences: SavedOccurrences | None = None,
        local_keys: LocalKeys | None = None,
    ) -> None:
        """`keys`: whether Esc or a mouse button is held anywhere (from
        `platform`, by way of `main`), for closing the settings popover;
        `learner`: the learning tools (highlights, the words under the
        mouse); `card`: the lookup card every window shares."""
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        # on a Mac a tool window hides while the app isn't active - and the
        # app is never active while the learner is in another (polyglotic-hq 429)
        self.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
        self.setObjectName(f"caption_window.{index}")
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setFont(style.ui_font())  # its own words, painted or not
        self.setMouseTracking(True)
        self.key, self.source, self.index = key, source, index
        watch_window(self)
        self.choices = choices
        self.language_sizes: dict[Language, float] | None = None
        self._size_languages: tuple[Language, ...] = ()
        self._wheel_zoom_ratio: float | None = None
        """Keep the ratio through successive steps, which save whole percentages."""
        self.label = label
        self._batching_settings = False
        self.look = look or CaptionLook()
        self.mic = mic
        self.second_languages: Mapping[Language, Language] = {}
        self.spoken_fallback = False
        """Its spoken language can't be used as it is: the server takes one
        for every window (one from before 2026-11-09), and another window
        names a different one - so its app is heard as Detect (263)."""
        self.music_player = False
        """Its app is a known music player (`CaptionWindows.music_player`):
        its settings offer the Lyrics switch while it hears Detect (595)."""
        # A language heading is useful at the start of a stream and when the
        # detected language changes, but repeating it over every caption is
        # visual noise.  The explicit show-language switch still controls
        # whether it is present at all.
        self.labels = Labels(language_once=True)
        self.local_keys = local_keys or LocalKeys()
        self._bookmarks = saved_occurrences or SavedOccurrences()
        self._saved_occurrences = self._bookmarks.entries
        self._panel_word_count = 0
        self._bookmarks.changed.connect(self._bookmarks_changed)
        self._unsaved_occurrences: set[tuple[int, str, int]] = set()
        """Durable caption references checked since Learning last changed."""
        self._undo_unsave = UndoUnsave()
        self._line_speaker: LineSpeaker | None = None
        self.line_for: Callable[[object], LineRef | None] = lambda _key: None
        self._line_karaoke = CanvasLineKaraoke(
            self,
            lines=lambda: self.view.lines,
            saved=self._saved_occurrences,
            line_for=lambda: self.line_for,
            links_active=lambda: self.look.word_links is not WordLinks.OFF,
            apply_words=self._set_karaoke_words,
        )
        self.sentence_vocabulary: SentenceVocabulary | None = None
        self._saving_lines = self._bookmarks.pending
        """In-flight saves: a line heard is one
        bookmark; kept up to date by `learning_changed`."""
        self.windows = 1  # caption windows there are (for Join windows)
        self.host: JoinedWindow | None = None
        """The joined window it's a column of, or None: a window of its own."""
        self.locked = False
        self.reporting = False
        """Whether the strip offers "Report a problem" (an alpha tester's, 275)."""
        self.unlock_keys = "Ctrl+Alt+L"
        """The hotkey that unlocks, as it is now ("" if another app has it):
        said on locking (`set_locked`), and faintly while locked."""
        self.app_choices: Callable[[], list[AppChoice]] = list
        """The apps this window can caption instead (`views.app_choices`):
        none for a window that isn't one app's (everything, the mic)."""
        self.recent_spoken: Callable[[], tuple[str, ...]] = tuple
        """The spoken languages the learner named last, newest first
        (`CaptionWindows.recent_spoken`): first in its settings' list."""
        self.hovered = False  # the mouse over it, unlocked
        self.band_shown = False
        self.always_shown = False  # never fades, nothing slides (the lab)
        self.clock: Callable[[], float] = time.perf_counter
        """The arrivals' clock (the lab steps it to photograph frames).
        On Windows / Python 3.12, monotonic() advances in 15.625-ms ticks:
        successive paints could get the same position and then a double step."""
        self._corrections: dict[int, tuple[object, float]] = {}
        """Lines showing a quiet correction (decision 0228): what it
        recolours and since when (`clock`)."""
        self._corrected = False
        """A correction showed at the last frame: the next paints it gone."""
        self._arrived: dict[int, float | None] | None = None
        """When each caption in view arrived as text (`clock`), by its key -
        a preview line from when it became its finished caption; None for
        the ones it opened with. How new each is (the Lab's New for)."""
        self._newness_drawn: tuple[tuple[int, float], ...] = ()
        self.listening = False  # speech heard, its caption not here yet
        self.capture_message = ""
        self.speaking = False
        """Speech under way now (the session's listening mark): an arrival
        while it is slides quicker - the next caption is on its way."""
        self.notices = Notices()
        self._areas = areas
        self.keys = keys
        self.learner = learner
        self.card = card
        self._selecting: _Selecting | None = None
        self.popover: SettingsPopover | None = None
        self.bar_controls: SettingsPopover | None = None
        self.languages: SettingsPopover | None = None
        self.line_choices = LineChoices()
        """Long lines and Video's lines shown, as `main` last said
        (`set_line_choices`)."""
        """What the bar's language chip opens (465; made when first opened)."""
        self.set_up: CaptionSetUp | None = None
        """The first window's set-up while it's asked (465)."""
        self.resize_hint: PanelResizeCursor | None = None
        self._drag: _Drag | None = None
        self._seen = -1  # the newest line's key when last following
        self._alpha = 1.0
        self._last_activity = 0.0
        self._intro_until: float | None = None
        """When its first seconds end (`introduce`); None once over."""
        self._last_tick = time.monotonic()
        self.pointer: Callable[[], QPoint] = QCursor.pos
        """Where the mouse is on the screen (a test's own)."""
        self.unlock_spot = UnlockSpot(
            self,
            self._lock_spot,
            lambda: self.pointer(),
            self.unlock_wanted.emit,
            pill_style,
            PASSIVE_TOOL_FLAGS,
        )
        """Locked, the mouse resting on its lock shows Unlock there (398)."""
        self.pointed = False
        """The mouse rests on it while it's faded, or shown for that."""
        self._holding = False
        self._hold_timer = QTimer(self, singleShot=True)
        self._hold_timer.timeout.connect(lambda: self.let_in(animate=True))
        self._mouse_anchor: Anchor | None = None
        """The scroll held where the view stood for the mouse."""
        self._mouse_hold_needs_reentry = False
        self._pointed_looks = 0
        self.setWindowTitle(_tr("{app} captions").format(app=label.name))

        view = CaptionLines(
            self._sources(),
            choices.target,
            keep=CAPTION_WINDOW_LINES,
            second=self._second(),
            options=self._options(),
            yours=(mic,) if mic else (),
            text_size=choices.text_size,
            sizes=CAPTION_TEXT_SIZES,
        )
        self.say_it: SelectionReading | None = None
        """The app-wide reader retained for saved sentences and word feedback."""
        self.held = HeldSelection(
            self,
            lambda: self.view.lines,
            keys,
            lambda: (
                self.card is not None
                and self.card.pinned
                and not self.card.selection.empty
            ),
            self._held_changed,
        )
        """What's selected across its captions, and kept (358)."""
        self._hovered_line: int | None = None
        """The caption block currently hovered (polyglotic-hq 950)."""
        self._clicked_line: int | None = None
        self.canvas = Canvas(self, view, motion_reduced=lambda: reduced_motion())
        self._readings = reading_lines.sources(learner) if learner else None
        """Where its rows' reading lines come from (369): every word's, or
        only those past what the learner knows."""
        self.canvas.engine = self._engine(
            caption_style(self.look, choices.translation_size, self._mine_only())
        )
        self.canvas.ink = self._ink()
        self.marks = CaptionMarks(learner)
        self._link_fades: dict[tuple[int, int, int], float] = {}
        """First fully-visible time for each link in the retained captions."""
        self._link_fades_pending: set[tuple[int, int, int]] = set()
        """Links needing another frame, including their exact finished frame."""
        self.marks.set_look(
            shown_links(self.look),
            marks_panel(self.look),
            coverage=self.look.word_link_coverage,
        )
        self.canvas.marks = self.marks
        self._build_controls()
        self._build_band(recording_available=recording_available)
        self._build_line_actions()
        # The panel is not part of the first frame.  Building it on the event
        # loop's first turn delayed that frame even though the panel was
        # hidden; the Saved sentences destination is opened on demand.
        self.pill = LivePill(self)
        self.pill.setObjectName("caption_window.back_to_live")
        self.pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.pill.setStyleSheet(pill_style())
        self.pill.clicked.connect(self.go_live)
        self.pill.setToolTip(live_tip(""))
        self._live_text = ""
        self._live_short = ""
        """Back to live's words without the count, for a narrow window."""
        self.pill.hide()
        self.scroll_bar = _OverlayScrollBar(self.bar, self)
        """Overlay scroll bar in the theme's colours: reveals on scroll or
        right-edge hover and fades after idle (951)."""
        self.scroll_bar.setObjectName("caption_window.scrollbar")
        self.scroll_bar.setCursor(Qt.CursorShape.ArrowCursor)
        self.scroll_bar.set_ink(self.bar, transparent_panel=self.look.opacity < 0.25)
        self.scroll_bar.valueChanged.connect(self._bar_moved)
        self.scroll_bar.sliderPressed.connect(self._on_bar_pressed)
        self.scroll_bar.sliderReleased.connect(self._on_bar_released)
        self.scroll_bar.installEventFilter(self)
        self.scroll_bar.set_opacity(0.0)
        self.scroll_bar.hide()
        self._bar_syncing = False
        self._bar_hovered = False
        self._bar_edge_hovered = False
        self._bar_idle_until: float | None = None
        self._bar_fade_start: float | None = None
        self._bar_idle_timer = QTimer(self, singleShot=True)
        self._bar_idle_timer.timeout.connect(self._on_bar_idle)
        self.notice = NoticeLabel(self)
        self.notice.setObjectName("caption_window.notice")
        self.notice.setStyleSheet(notice_style())
        self.notice.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.notice.hide()
        self.kept_notice = KeptNoticeBar(
            self,
            "caption_window",
            pc_or_mac(
                _tr(
                    "Sessions and their audio are kept on this PC until you delete them."
                ),
                _tr(
                    "Sessions and their audio are kept on this Mac until you delete them."
                ),
            ),
            _tr("Change"),
            _tr("OK"),
            notice_style(),
            self._answer_kept_notice,
        )
        self.kept_change = self.kept_notice.change
        self.kept_ok = self.kept_notice.ok
        self._kept_notice_answer: Callable[[bool], None] | None = None
        self._band_was_shown_before_kept_notice = False
        self.hint_reserved = False
        self._hint_measurement: tuple[int, str, str, str, int] | None = None
        self._notice_foot = 0.0
        """Where the captions were last told to start, under the notice."""
        self._band_in = QTimer(self, singleShot=True, interval=BAND_IN_MS)
        self._band_in.timeout.connect(lambda: self._show_band(True))
        self._band_out = QTimer(self, singleShot=True, interval=BAND_OUT_MS)
        self._band_out.timeout.connect(self._band_left)
        self._last_pointer_at: QPoint | None = None
        self._still_over = QTimer(self, interval=STILL_OVER_MS)
        self._still_over.timeout.connect(self._check_still_over)
        # the fade, the notice and the listening mark: a frame timer while any
        # of them moves, stopped when nothing does; woken when one is due
        self._tick_timer = QTimer(self, interval=FRAME_MS)
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick_timer.timeout.connect(self._tick)
        self._wake_timer = QTimer(self, singleShot=True)
        self._wake_timer.timeout.connect(self._wake)
        self._point_timer = QTimer(self, interval=POINT_POLL_MS)
        self._point_timer.timeout.connect(self._look_for_pointer)

        self.setGeometry(to_qrect(self._start_place()))
        self._configure_view()
        self._refresh()
        self.introduce()

    # -- what it shows ------------------------------------------------------------------

    @property
    def view(self) -> CaptionLines:
        return self.canvas.view

    @property
    def alpha(self) -> float:
        """How faded it is: 1.0 shown, 0.0 faded out (a joined window shows
        while any column does)."""
        return self._alpha

    def introduce(self) -> None:
        """Shows itself for the fade-after time from now, then fades as an
        idle window does (polyglotic-hq DECISIONS.md #56): when Reset
        position (or joining, or separating) puts it somewhere new, so the
        learner sees that it's there and where. With nothing to read yet it
        shows anyway, waiting for audio (`views.caption_window.shows`)."""
        now = time.monotonic()
        self._intro_until = now + intro_seconds(self.look.fade_after)
        self._last_activity = now
        self.canvas.update()
        self._wake()

    @property
    def mark_showing(self) -> bool:
        """The listening mark: speech heard and its finished caption not
        here yet (in every timing: polyglotic-hq 260), while following
        live."""
        return self.listening and self.view.scroll.following

    def _sources(self) -> tuple[SourceId, ...]:
        if self.choices.show_mic and self.mic is not None:
            return (self.source, self.mic)
        return (self.source,)

    def readings(self) -> tuple[str, ...]:
        """The reading lines the one click turns on for its languages - "zh"
        for a Chinese window: its spoken language chosen, heard in what it
        shows, its translation's or its second language's (446: the one
        click puts pinyin over a Chinese window's words) - only those it
        turns on (`reading_lines.ONE_CLICK`; 511)."""
        choices = self.choices
        named = (choices.spoken_language, choices.target, self._second())
        heard = (each for line in self.canvas.lines_in_view() for each in line.heard)
        found = {reading_lines.language_of(each) for each in (*named, *heard)}
        return tuple(sorted(each for each in found if reading_lines.one_click(each)))

    def _second(self) -> Language | None:
        target = self.choices.target
        return self.second_languages.get(target) if target else None

    def _options(self) -> DisplayOptions:
        look = self.look
        return DisplayOptions(
            look.show_original,
            shown_links(look),
            look.link_detail,
            preview=look.preview,
            trail=True,
        )

    def _ink(self) -> Ink:
        look = self.look
        label = readable_on(Ink().label.name(), look.background, LABEL_CONTRAST)
        ink = Ink(QColor(look.original), QColor(look.translation), QColor(label))
        return look_ink(ink, look)

    @contextmanager
    def batch_settings(self) -> Iterator[None]:
        """Apply all line and layout choices together before the next paint."""
        outer = self._batching_settings
        self._batching_settings = True
        try:
            yield
        finally:
            self._batching_settings = outer
            if not outer:
                self._configure_view()
                self._refresh()

    def _configure_view(self) -> None:
        if self._batching_settings:
            return

        # each app's colour, readable on the panel: they're picked for dark
        # panels, and Paper's is cream (261)
        panel = self.look.background

        def readable(label: SourceLabel) -> SourceLabel:
            return replace(label, color=readable_on(label.color, panel, LABEL_CONTRAST))

        labels = self.labels
        display = LineDisplay(
            self.choices.target,
            self._second(),
            self._options(),
            replace(
                labels,
                sources={key: readable(each) for key, each in labels.sources.items()},
                you=readable(labels.you),
                own_source=self.source,
                show_source=self.look.show_source,
                show_language=(
                    self.look.show_language
                    and self.look.language_label != LanguageLabel.NEVER
                ),
                language_once=self.look.language_label == LanguageLabel.ON_CHANGE,
                show_time=False,
                spoken=spoken_in,
                delay=delay_text if self.look.show_delay else None,
                #: on a caption the learner said again for the other person (567)
                respoken=_tr("re-spoken"),
            ),
            models=self.canvas.engine.style.flow is not None,
        )
        self.view.set_display(display)

    @contextmanager
    def _atomic_caption_paint(self) -> Iterator[None]:
        """Keep an update off the caption canvas until it is fully laid out.

        Suppress delivery rather than delaying the update: enabling the canvases
        schedules one paint of the completed state, layout and glide settled.
        """
        canvases = [c for c in (self.canvas,) if c.updatesEnabled()]
        for canvas in canvases:
            canvas.setUpdatesEnabled(False)
        try:
            yield
        finally:
            for canvas in canvases:
                canvas.setUpdatesEnabled(True)

    def receive(self, update: CaptionUpdate) -> bool:
        """A caption update: into the window now - never kept for the
        mouse; while it's on the words the view holds instead (`_hold`).
        True if it changed what shows now."""
        if update.source_id not in self.view.sources:
            return False
        with self._atomic_caption_paint():
            if not self._into_view(update):
                return False
            self.apply_changed(new_caption=True)
            return True

    def _into_view(self, update: CaptionUpdate) -> bool:
        """`update` into the window's view - True if what shows changed -
        and marked in the caption timelines: it shows at the next paint
        (perf.trace). A transcript's lines collect it too, unseen: only a
        window marks it."""
        if update.times is not None and update.source_id in self.view.sources:
            trace.tracer().windowed(update.times.seq)
        if update.source_id not in self.view.sources:
            return self.view.apply(update)
        if update.replaces:
            self.canvas.note_replacements(update)
        return self.view.apply(update)

    def _bar_pinned(self) -> bool:
        """The pointer is over the bar or right edge, or dragging the thumb."""
        return (
            self._bar_hovered
            or self._bar_edge_hovered
            or self.scroll_bar.isSliderDown()
        )

    def _hide_scroll_bar(self) -> None:
        self._bar_idle_timer.stop()
        self._bar_idle_until = None
        self._bar_fade_start = None
        self.scroll_bar.set_opacity(0.0)
        if not self.scroll_bar.isHidden():
            self.scroll_bar.hide()

    def _reveal_scroll_bar(self) -> None:
        """Show the overlay scroll bar and schedule its idle fade-out."""
        if self.scroll_bar.isHidden() and not self.locked:
            self._sync_bar(revealing=True)
        if self.locked or self.scroll_bar.maximum() <= 0:
            self._hide_scroll_bar()
            return
        self._bar_fade_start = None
        self.scroll_bar.set_opacity(1.0)
        if self.scroll_bar.isHidden():
            self._place_bar()
            self.scroll_bar.show()
            self.scroll_bar.raise_()
        if self._bar_pinned():
            self._bar_idle_timer.stop()
            self._bar_idle_until = None
        else:
            idle = SCROLL_BAR_IDLE_SEC.value
            self._bar_idle_until = self.clock() + idle
            self._bar_idle_timer.start(max(1, round(idle * 1000)))

    def _schedule_bar_idle(self) -> None:
        if self.scroll_bar.isHidden() or self._bar_pinned():
            return
        idle = SCROLL_BAR_IDLE_SEC.value
        self._bar_fade_start = None
        self._bar_idle_until = self.clock() + idle
        self._bar_idle_timer.start(max(1, round(idle * 1000)))

    def _on_bar_idle(self) -> None:
        if self.scroll_bar.isHidden() or self._bar_pinned():
            self._bar_idle_until = None
            self._bar_fade_start = None
            return
        self._bar_idle_until = None
        fade = SCROLL_BAR_FADE_SEC.value
        if reduced_motion() or fade <= 0.0:
            self._hide_scroll_bar()
            return
        self._bar_fade_start = self.clock()
        self._wake()

    def _step_bar_fade(self, now: float) -> bool:
        """Advance scroll bar fade-out; return True while still fading."""
        if self.scroll_bar.isHidden():
            self._bar_fade_start = None
            return False
        if self.locked or self.scroll_bar.maximum() <= 0:
            self._hide_scroll_bar()
            return False
        if self._bar_pinned():
            self._bar_idle_timer.stop()
            self._bar_idle_until = None
            self._bar_fade_start = None
            self.scroll_bar.set_opacity(1.0)
            return False
        if self._bar_idle_until is not None and now >= self._bar_idle_until:
            self._bar_idle_timer.stop()
            start = self._bar_idle_until
            self._bar_idle_until = None
            if reduced_motion() or SCROLL_BAR_FADE_SEC.value <= 0.0:
                self._hide_scroll_bar()
                return False
            self._bar_fade_start = start
        if self._bar_fade_start is not None:
            fade = SCROLL_BAR_FADE_SEC.value
            elapsed = max(0.0, now - self._bar_fade_start)
            alpha = max(0.0, 1.0 - elapsed / fade) if fade > 0.0 else 0.0
            if alpha <= 0.001:
                self._hide_scroll_bar()
                return False
            self.scroll_bar.set_opacity(alpha)
            return True
        return False

    def _on_bar_pressed(self) -> None:
        self._reveal_scroll_bar()

    def _on_bar_released(self) -> None:
        if self._bar_pinned():
            self._reveal_scroll_bar()
        else:
            self._schedule_bar_idle()

    def _update_bar_edge_hover(self, pos: QPointF) -> None:
        in_edge = (
            not self.locked
            and self._drag is None
            and self._selecting is None
            and pos.x() >= self.caption_rect().right() + 1 - SCROLL_BAR_EDGE_PX.value
            and self.caption_rect().top() <= pos.y() <= self.caption_rect().bottom()
        )
        if in_edge != self._bar_edge_hovered:
            self._bar_edge_hovered = in_edge
            if in_edge:
                self._reveal_scroll_bar()
            else:
                self._schedule_bar_idle()
        elif in_edge and self.scroll_bar.isHidden():
            self._reveal_scroll_bar()

    def _sync_bar(self, *, revealing: bool = False) -> None:
        """Keep the overlay scroll bar's range, position and visibility in step."""
        bar = self.scroll_bar
        # Measuring a hidden overlay would lay out captions on every arrival.
        # Its first wheel or edge event measures the current page before showing it.
        if bar.isHidden() and not revealing:
            return
        maximum, value, page = self.canvas.scroll_bar_metrics()
        if (bar.maximum(), bar.value(), bar.pageStep()) != (maximum, value, page):
            self._bar_syncing = True
            bar.setRange(0, maximum)
            bar.setPageStep(page)
            bar.setValue(value)
            self._bar_syncing = False
        idle = (
            not bar.isHidden()
            and not self._bar_pinned()
            and self._bar_idle_until is None
            and self._bar_fade_start is None
        )
        if maximum <= 0 or self.locked or idle:
            self._hide_scroll_bar()

    def _bar_moved(self, value: int) -> None:
        if self._bar_syncing:
            return
        lines = self.canvas.lines_in_view()
        scroll = self.view.scroll
        self._hold_timer.stop()
        self._mouse_anchor = None
        self.canvas.finish_glide()
        if value >= self.scroll_bar.maximum() or not lines:
            scroll.follow()
        else:
            index = max(0, min(len(lines) - 1, value))
            self.canvas.scroll_to(lines[index].key)
        self._mouse_hold_needs_reentry |= scroll.following
        self._refresh()
        self._reveal_scroll_bar()

    def _panel_insets(self) -> PanelInsets:
        inner_left, inner_right = self.inner_sides()
        return panel_insets(
            self.look.background, inner_left=inner_left, inner_right=inner_right
        )

    def _place_bar(self) -> None:
        insets = self._panel_insets()
        top = (
            band_bottom_y(self.look.background) + 2
            if self.band_shown
            else insets.top + 4
        )
        bar_w = max(2, round(CARD_BAR_PX.value))
        caption = self.caption_rect()
        self.scroll_bar.setGeometry(
            caption.right() - insets.right - bar_w - 1,
            caption.y() + top,
            bar_w,
            max(0, caption.height() - top - insets.bottom - 4),
        )
        if self.scroll_bar.isVisible():
            self.scroll_bar.raise_()

    def _hold_on_words(self, on_words: bool) -> None:
        """The mouse moved: on a caption's words - or selecting
        some - new captions wait (`_hold`); anywhere else they come in at
        once (polyglotic-hq 554, DECISIONS #242's C). The panel around the
        text, the hover band and the edges never held them: a mouse
        crossing the window on its way somewhere held a tester's captions
        for up to 20 s under 4 s after its last move anywhere on it."""
        if self._drag is not None or (self.host is not None and self.host.dragging):
            on_words = False  # the window moves with the mouse: nothing to aim at
        else:
            on_words = self._selecting is not None or on_words
        if not on_words:
            self._mouse_hold_needs_reentry = False
            if self._holding:
                self.let_go()
            return
        self._hold()

    def _over_band(self, pos: QPointF) -> bool:
        return self.band.isVisible() and self.band.geometry().contains(pos.toPoint())

    def _canvas_position(self, pos: QPointF) -> QPointF:
        """Map a window event position to the shifted caption canvas."""
        # Keep the sub-pixel position: character boundaries are fractional at
        # several text scales, and QPoint/mapFrom would round before hit-testing.
        return pos - QPointF(self.canvas.pos())

    def _hold(self) -> None:
        """The mouse moves over a caption's words: the view holds - nothing
        on it moves, new captions come in past it and Back to live counts
        them (583) - and a caption still sliding into place is there at
        once, whole: a slide stopped where it was left its last rows below
        the window's edge while the mouse stayed (polyglotic-hq 291)."""
        # Back-to-live re-entry rule: pointer jitter after live cannot re-hold
        # until leaving and returning expresses a new intent to hold.
        if self.locked or self._mouse_hold_needs_reentry:
            return
        self._holding = True
        self._hold_timer.stop()  # on the words again: not letting go
        if self.view.scroll.following and not self._view_holding():
            self._hold_view()
        self._stop_glide()

    def _stop_glide(self) -> None:
        self.canvas.finish_glide()

    def _view_holding(self) -> bool:
        return self._mouse_anchor is not None

    def _hold_view(self) -> None:
        """Hold the current scroll anchor while the mouse is over the words."""
        canvas, scroll = self.canvas, self.view.scroll
        lines = canvas.lines_in_view()
        if not lines:
            return
        placed = canvas.place_lines(lines)
        if placed:
            self._mouse_anchor = Anchor(placed[0].line.key, placed[0].top)
            scroll.anchor = self._mouse_anchor
            scroll.sticky = True

    def let_go(self) -> None:
        """The mouse came off the words or left: the view goes live after
        `VIEW_GRACE_SEC`, unless it comes back to them first."""
        self._holding = False
        self._mouse_hold_needs_reentry = False
        if self._view_holding():
            self._hold_timer.start(round(VIEW_GRACE_SEC.value * 1000))

    def let_in(self, *, animate: bool = False) -> None:
        """Release a mouse hold, unless the learner scrolled back.

        The reading grace ends with the same scroll as Back to live.
        Hiding, locking and changing hosts release the hold immediately.
        """
        self._holding = False
        self._hold_timer.stop()
        anchor, self._mouse_anchor = self._mouse_anchor, None
        if anchor is not None:
            self._mouse_hold_needs_reentry = True
            scroll = self.view.scroll
            if scroll.anchor == anchor:  # still where the mouse held it
                if animate:
                    self.go_live()
                else:
                    self._follow_live()
                scroll.sticky = False
        self._wake()

    def apply_changed(self, new_caption: bool) -> None:
        """The view's captions changed (`CaptionWindows` applied an update)."""
        with self._atomic_caption_paint():
            if new_caption:
                self._last_activity = time.monotonic()
                self.set_up_heard()
            self._sync_size_languages()
            self._refresh()
            self._note_arrivals()
            self._note_corrections()
            self._wake()

    # -- a quiet correction (polyglotic-hq 494, decision 0228) --------------------

    def _note_corrections(self) -> None:
        """The lines whose words a quiet correction recolours, and since
        when: from when their caption's update came, once each."""
        if not self._corrections and not self.view.has_corrected:
            return
        now = self.clock()
        noted: dict[int, tuple[object, float]] = {}
        for line in self.view.lines:
            what = tuple(
                (row.text, row.corrected) for row in line.rows if row.corrected
            )
            if not what:
                continue
            before = self._corrections.get(line.key)
            noted[line.key] = (
                before if before is not None and before[0] == what else (what, now)
            )
        self._corrections = noted

    def correction_colour(self, key: int, now: float, row: QColor) -> QColor | None:
        """The colour line `key`'s corrected words are drawn in `now` - None
        once its moment is over (or it has none): `CORRECTION` held for the
        first half of `CORRECTION_SEC`, then eased into the `row`'s own."""
        found = self._corrections.get(key)
        if found is None:
            return None
        age = now - found[1]
        if not 0.0 <= age < CORRECTION_SEC:
            return None
        warm = QColor(readable_on(CORRECTION, self.look.background))
        share = min(1.0, max(0.0, 2.0 * (1.0 - age / CORRECTION_SEC)))
        return QColor.fromRgbF(
            row.redF() + (warm.redF() - row.redF()) * share,
            row.greenF() + (warm.greenF() - row.greenF()) * share,
            row.blueF() + (warm.blueF() - row.blueF()) * share,
            row.alphaF(),
        )

    def _correcting(self, now: float) -> bool:
        """Whether a quiet correction shows now."""
        return any(
            0.0 <= now - since < CORRECTION_SEC
            for _, since in self._corrections.values()
        )

    @property
    def sliding(self) -> bool:
        """Whether arrivals slide here now: step and slide, with Windows'
        animation effects on, following the newest, and not the lab's
        photographs. Otherwise they step (`views.arrivals`)."""
        return (
            effective(self.look.arrival, reduced_motion()).slides
            and self.view.scroll.following
            and not self.always_shown
        )

    def age_of(self, key: int, now: float) -> float | None:
        """How long ago (`clock`) caption `key` arrived as text - None for
        one the window opened with, or not shown."""
        arrived = (self._arrived or {}).get(key)
        return None if arrived is None else now - arrived

    def _note_text(self) -> None:
        """When each caption in view arrived as text: a preview line when
        its finished caption came (284's New for)."""
        keys = [line.key for line in self.view.lines if not line.provisional]
        known, now = self._arrived, self.clock()
        if known is None:
            self._arrived = dict.fromkeys(keys)
            return
        self._arrived = {key: known.get(key, now) for key in keys}

    def _newness(self, now: float) -> tuple[bool, float | None]:
        """Whether a caption is fading back now (a frame each tick), and in
        how many seconds one next steps back or starts to (`NEW_FOR_SEC`);
        a repaint when what's new changed since the last."""
        if self._arrived is None:
            return False, None
        state, fading, due = [], False, None
        for key, arrived in self._arrived.items():
            if arrived is None:
                continue
            age = now - arrived
            new = newness(age)
            if new > 0.0:
                state.append((key, round(new, 3)))
            fading = fading or 0.0 < new < 1.0
            soon = changes_at(age)
            if soon is not None:
                due = soon if due is None else min(due, soon)
        drawn = tuple(state)
        if drawn != self._newness_drawn:
            # only the lines whose newness changed: a fade is a frame each
            # tick, and the whole window each tick cost every paint while
            # captions arrived (polyglotic-hq 821)
            before, after = dict(self._newness_drawn), dict(drawn)
            self._newness_drawn = drawn
            for key in sorted(set(before) | set(after)):
                if before.get(key) == after.get(key):
                    continue
                area = self.canvas.line_area(key)
                if area is None:  # not drawn where it was: all of it, to be sure
                    self.canvas.update()
                    break
                self.canvas.update(area)
        return fading, due

    def _note_arrivals(self) -> None:
        """Note caption age and let the Canvas place the changed rows."""
        self._note_text()
        self.canvas.note_arrivals()

    @property
    def arriving(self) -> bool:
        return self.canvas.arriving

    @property
    def bar(self) -> BarInk:
        """Its chrome's colours, on its panel's (`bar_ink`)."""
        return bar_ink(self.look.background)

    def restyle(self) -> None:
        """Its chrome at the text size now - Windows' changed while it was
        open - and in its panel's colours; its captions keep the window's
        own size."""
        self.band.setStyleSheet(band_style(self.bar))
        self.tag.ink = self.bar
        self.notice.setStyleSheet(notice_style())
        self.pill.setStyleSheet(pill_style())
        self.scroll_bar.set_ink(self.bar, transparent_panel=self.look.opacity < 0.25)
        self._draw_glyphs()
        self._style_line_actions()
        self._draw_line_action_glyphs()
        self.tag.restyle()
        self._fit_band()
        self._keep_wide_enough()
        self._place_overlays()  # its notice and Back to live, measured again
        self.canvas.update()

    def _engine(self, style: CaptionStyle) -> CaptionLayout:
        """A caption layout for `style`, its reading lines from the
        learner's dictionary (369)."""
        readings = (
            self._readings(
                style.reading_past, style.respelling_past, style.japanese_reading
            )
            if self._readings
            else None
        )
        return CaptionLayout(style, lines_kept=self.view.keep, readings=readings)

    def reads(self, language: str | None) -> bool:
        """Whether a row in `language` can have a reading line here now:
        its dictionary is on this PC and read (369)."""
        found = reading_lines.reader(self.learner, language) if self.learner else None
        return found is not None and found.ready

    def dictionary_ready(self) -> None:
        """The dictionary's word split is read: rows laid out before it
        without their reading lines are laid out again with them (369) -
        and marks waiting on it drawn."""
        readings = self.canvas.engine.style.reading_lines and self._readings is not None
        if readings:
            self.canvas.engine = self._engine(self.canvas.engine.style)
        if readings:
            self._refresh()
        self.canvas.update()

    def set_look(self, look: CaptionLook) -> None:
        if look == self.look:
            return
        previous = self.look
        self.look = look
        style = self._style(look)
        if style != self.canvas.engine.style:  # laid out again: a font, link room
            self.canvas.engine = self._engine(style)
        self.canvas.ink = self._ink()
        self.marks.set_look(
            shown_links(look), marks_panel(look), coverage=look.word_link_coverage
        )
        if look.background != previous.background:
            self.restyle()
        elif look.opacity != previous.opacity:
            # Opacity changes the panel and hover pill. The toolbar's icons,
            # fonts and geometry depend on its background colour and UI size.
            self.scroll_bar.set_ink(self.bar, transparent_panel=look.opacity < 0.25)
            self._style_line_actions()
        self._refresh_popovers()
        self._show_links()
        self._configure_view()
        self._refresh()
        self._wake()

    def set_labels(self, labels: Mapping[SourceId, SourceLabel], you: str) -> None:
        """Each source's name and colour; `you`: what the mic is called."""
        own = labels.get(self.source)
        if own is not None and own != self.label:
            self.label = own
            self.setWindowTitle(_tr("{app} captions").format(app=own.name))
        mic = labels.get(self.mic) if self.mic else None
        self.labels = Labels(
            dict(labels),
            you=mic or SourceLabel(you, self.labels.you.color),
            language_once=True,
        )
        self._configure_view()
        self._sync_controls()  # the title, the tag, "Stop captioning ..."
        self._refresh()

    def _style(self, look: CaptionLook | None = None) -> CaptionStyle:
        """The canvas's style for `look` (the window's)."""
        look = self.look if look is None else look
        translation = (
            None
            if self.choices.translation_size == self.choices.text_size
            else self.choices.translation_size
        )
        style = caption_style(
            look, translation, self._mine_only(), self.line_choices.long_lines
        )
        if self.language_sizes is not None:
            style = replace(
                style,
                language_sizes=tuple(self.language_sizes.items()),
                translation_size=None,
            )
        return style

    def placed(self) -> list[tuple[Line, LaidLine, QRectF]]:
        """Every caption drawn and where, in the window's coordinates."""
        return self.canvas.placed

    def entry_changed(self, entry_id: EntryId, texts: tuple[str, ...]) -> None:
        """A Learning action changed one entry (`texts`: its forms): the
        captions holding it repaint - only those, and nothing is laid out."""
        forgotten = self.marks.forget(entry_id, texts)
        for line, _, rect in self.placed():
            if line.key in forgotten:
                self.canvas.update(rect.toAlignedRect().adjusted(-4, -4, 4, 6))

    def learning_changed(self, what: str) -> None:
        """Learning changed (a word saved, known, added to the deck): the
        marks showing are drawn again - nothing is laid out. A sentence
        unsaved elsewhere (the Words page, the transcript): its caption's
        bookmark empty again."""
        if what == Changed.SENTENCES.value:
            self._unsaved_occurrences.clear()
            if forget_unsaved(self._saved_occurrences):
                self._bookmarks.changed.emit()
        if self.marks.learning_changed(what):
            style = self.canvas.engine.style
            if style.follows_known:
                # a word known now or new again: its pinyin goes or comes
                self.canvas.engine = self._engine(style)
                self._refresh()
            self.canvas.update()

    def set_second_languages(self, seconds: Mapping[Language, Language]) -> None:
        self.second_languages = dict(seconds)
        self._configure_view()
        self._sync_size_languages()
        self._refresh()
        self._refresh_popovers()  # its "When they already speak ..." row

    def set_spoken_fallback(self, fallback: bool) -> None:
        """Whether its app is heard as Detect, not as its spoken language
        (`spoken_fallback`)."""
        if fallback != self.spoken_fallback:
            self.spoken_fallback = fallback
            self._refresh_popovers()

    def set_capture_message(self, message: str) -> None:
        if message != self.capture_message:
            self.capture_message = message
            self.canvas.update()

    def set_listening(self, listening: bool) -> None:
        if listening != self.listening:
            self.listening = listening
            # speech heard, or its mark gone: not quiet - a still mark
            # (reduced motion) doesn't keep the frame timer counting
            self._last_activity = time.monotonic()
            self.canvas.update()
            self._wake()

    def set_paused(self, paused: bool) -> None:
        self.notices.paused = paused
        self._wake()

    def set_minutes_used(self, used: bool) -> None:
        """Today's free minutes used: said on its notice line until there
        are more (after Paused; before the connection's state)."""
        self.notices.minutes_used = used
        self._wake()

    def set_failing(self, failing: bool) -> None:
        """Captions failing on the server: said on its notice line until a
        caption arrives again (after today's free minutes used)."""
        self.notices.failing = failing
        self._wake()

    def set_unstable(self, unstable: bool) -> None:
        """The connection keeps dropping: said on its notice line while it
        listens, until the connection has held again."""
        self.notices.unstable = unstable
        self._wake()

    def set_connection(self, notice: Notice | None, retry_in: float | None) -> None:
        self.notices.state = notice
        now = time.monotonic()
        self.notices.retry_at = now + retry_in if retry_in is not None else None
        self._wake()

    def set_hint(self, text: str | None, key: str = "") -> None:
        """A hint on its notice line while nothing else is said there
        (`Notices.hint`); None: gone."""
        hint_key = key if text is not None else ""
        if text == self.notices.hint and hint_key == self.notices.hint_key:
            return
        if text is not None:
            self.hint_reserved = True
        self.notices.hint = text
        self.notices.hint_key = hint_key
        self._show_notice(time.monotonic())
        self._wake()

    def show_notice(self, text: str, seconds: float | None = None) -> None:
        """A brief notice (a server notice; a preset's name on snapping)."""
        now = time.monotonic()
        if seconds is None:
            self.notices.brief(text, now)
        else:
            self.notices.brief(text, now, seconds)
        self._show_notice(now)
        self._wake()

    def show_notice_in_window(self, text: str, seconds: float) -> bool:
        """Show a notice and report whether the learner can see it."""
        # a column's notices are said on the joined window's one line
        host = self.host
        notice_window = host.columns[0] if host is not None and host.columns else self
        notice_window.show_notice(text, seconds)
        line = notice_window._notice_line()
        return line is not None and line.isVisible() and line.text() == text

    def show_kept_notice(self, answer: Callable[[bool], None]) -> None:
        """Use the bar's line for the first-kept notice, without moving captions."""
        self._kept_notice_answer = answer
        self._band_was_shown_before_kept_notice = self.band_shown
        self._show_band(True)
        # The notice replaces the bar rather than competing with its menus.
        # ``band_shown`` stays true, so painting already keeps caption ink out
        # of this line and no caption rectangle is re-laid out.
        self.band.hide()
        self.kept_notice.show()
        self._show_notice(time.monotonic())

    def _place_kept_notice(self) -> None:
        self.kept_notice.place_in(self.caption_rect())

    def dismiss_kept_notice(self) -> None:
        if self._kept_notice_answer is None:
            return
        self._kept_notice_answer = None
        self.kept_notice.hide()
        if self._band_was_shown_before_kept_notice:
            self.band.show()
        else:
            self._show_band(False)
        self._show_notice(time.monotonic())

    def _answer_kept_notice(self, change: bool) -> None:
        answer = self._kept_notice_answer
        self.dismiss_kept_notice()
        if answer is not None:
            answer(change)

    # -- the learner's choices ---------------------------------------------------------

    def heard_language(self) -> Language | None:
        return next(
            (
                line.heard[0]
                for line in reversed(self.view.lines)
                if line.source == self.source and line.heard
            ),
            None,
        )

    def size_languages(self) -> tuple[Language, ...]:
        """The current original and translation languages, in display order."""
        spoken = self.choices.spoken or self.heard_language()
        target = self.choices.target
        if spoken == target:
            target = self._second()
        return tuple(dict.fromkeys(code for code in (spoken, target) if code))

    def _sync_size_languages(self) -> None:
        if self.language_sizes is None:
            return
        languages = self.size_languages()
        if languages == self._size_languages:
            return
        self._size_languages = languages
        self._sync_translation_size()
        self._refresh_popovers()
        self.size_languages_changed.emit()

    def set_language_sizes(self, sizes: Mapping[Language, float]) -> None:
        if sizes == self.language_sizes:
            return
        self.language_sizes = dict(sizes)
        self.canvas.engine = self._engine(self._style())
        self._sync_size_languages()
        self._sync_translation_size()
        self._refresh_popovers()
        self._refresh()

    def choose_size(self, index: int, size: float) -> None:
        """Change the language in the named control, or the legacy role."""
        if self.language_sizes is not None:
            codes = self.size_languages()
            if index < len(codes):
                self.language_size_wanted.emit(str(codes[index]), size)
        elif index == 0:
            self.set_text_size(size)
        else:
            self.set_translation_size(size)

    def set_text_size(self, size: float) -> None:
        """Caption size (original text only): live; the window keeps its size
        and translation size stays untouched (655)."""
        with spans.span("caption_window.text_size"):
            self._set_text_sizes(size, self.choices.translation_size)

    def step_text(self, steps: int) -> None:
        size = self.size_readout(0, self.view.text_size)
        self.choose_size(0, stepped(size, steps, CAPTION_TEXT_SIZES))

    def size_readout(self, index: int, fallback: float) -> float:
        if self.language_sizes is None:
            return fallback
        codes = self.size_languages()
        return self.language_sizes.get(codes[index], 1.0) if index < len(codes) else 1.0

    def set_translation_size(self, size: float) -> None:
        """Translation size (independent of caption size, TRANSLATION_SIZES):
        live, laid out again; the window keeps its size and caption size stays
        untouched (655)."""
        with spans.span("caption_window.translation_size"):
            self._set_text_sizes(self.choices.text_size, size)

    def _set_text_sizes(
        self, caption: float, translation: float, *, zoom_ratio: float | None = None
    ) -> None:
        """Lay out both rows and publish their saved choices together."""
        self.view.set_text_size(caption)
        caption = self.view.text_size
        translation = stepped_translation(translation, 0)
        if (caption, translation) == (
            self.choices.text_size,
            self.choices.translation_size,
        ):
            return
        self._wheel_zoom_ratio = zoom_ratio
        self.choices = replace(
            self.choices, text_size=caption, translation_size=translation
        )
        style = self._style()
        if style != self.canvas.engine.style:
            self.canvas.engine = self._engine(style)
        self._sync_translation_size()
        self._refresh()
        self.canvas.repaint()
        self._tip_text_size()
        if self.popover is not None and self.popover.isVisible():
            self.popover.refresh()
        self.changed.emit()

    def _step_text_sizes(self, step: int) -> None:
        """Scale both rows by the caption's A-/A+ step within both rows' limits."""
        if self.language_sizes is not None:
            codes = self.size_languages()
            if self._view_holding() and (placed := self.placed()):
                # Incoming speech can switch languages while the learner
                # is still looking at an older caption.
                held = next(
                    (line for line, _, _ in placed if line.key == self._hovered_line),
                    placed[-1][0],
                )
                codes = (
                    tuple(
                        dict.fromkeys(row.language for row in held.rows if row.language)
                    )
                    or codes
                )
            if codes:
                sizes = [self.language_sizes.get(code, 1.0) for code in codes]
                low, high = CAPTION_TEXT_SIZES
                factor = stepped(sizes[0], step, CAPTION_TEXT_SIZES) / sizes[0]
                factor = max(low / min(sizes), min(high / max(sizes), factor))
                for code, size in zip(codes, sizes, strict=True):
                    self.language_size_wanted.emit(str(code), size * factor)
            return
        caption = self.choices.text_size
        ratio = self._wheel_zoom_ratio or self.choices.translation_size / caption
        low, high = CAPTION_TEXT_SIZES  # both rows share these limits
        target = stepped(caption, step, CAPTION_TEXT_SIZES)
        smallest = max(low, low / ratio)
        largest = min(high, high / ratio)
        caption = min(largest, max(smallest, target))
        with spans.span("caption_window.text_size"):
            self._set_text_sizes(caption, caption * ratio, zoom_ratio=ratio)

    def match_translation_size(self) -> None:
        """Set the translation size equal to the caption size (655)."""
        self.set_translation_size(self.choices.text_size)

    def _mine_only(self) -> bool:
        """It captions the mic alone: all its lines are yours."""
        return bool(self.mic) and self.source == self.mic

    def step_translation(self, steps: int) -> None:
        self.choose_size(
            1,
            stepped_translation(
                self.size_readout(1, self.choices.translation_size), steps
            ),
        )

    def _sync_translation_size(self) -> None:
        """Keep caption and translation A-/A+ within bounds, and Match
        enabled only when the two sizes differ (655)."""
        cap_low, cap_high = CAPTION_TEXT_SIZES
        cap = self.size_readout(0, self.choices.text_size)
        self.controls["smaller"].setEnabled(cap > cap_low)
        self.controls["bigger"].setEnabled(cap < cap_high)
        low, high = TRANSLATION_SIZES
        size = self.size_readout(1, self.choices.translation_size)
        self.controls["translation_smaller"].setEnabled(size > low)
        self.controls["translation_bigger"].setEnabled(size < high)
        self.controls["translation_same"].setEnabled(size != cap)

    save_preset_language: Callable[[str, str], None] | None = None

    def choose_bar_language(self, field: str, code: str) -> None:
        """A choice from the language chip or its folded gear menu."""
        current = getattr(self.choices, field) or ""
        if code == current:
            return
        if self.save_preset_language is not None:
            self.save_preset_language(field, code)
        elif field == "spoken_language":
            self.set_spoken_language(code or None)
        else:
            self.set_language(code)

    def set_language(self, code: str) -> None:
        """This window's translation language; ORIGINAL_ONLY for none."""
        if code == self.choices.translate_into:
            return
        with spans.span("caption_window.language"):
            self.choices = replace(self.choices, translate_into=code)
            self._configure_view()
            self._sync_size_languages()
            self._refresh()
            if not self._batching_settings:
                self.canvas.repaint()
        self._sync_controls()
        self.changed.emit()
        self.language_changed.emit()

    def set_spoken_language(self, code: str | None) -> None:
        """The language its app's speech is in (one of SPOKEN_LANGUAGES);
        None: Detect."""
        if (code or None) == self.choices.spoken_language:
            return
        self.choices = replace(self.choices, spoken_language=code or None)
        self._sync_size_languages()
        self._sync_controls()
        self.changed.emit()
        self.language_changed.emit()

    def set_second(self, second: str) -> None:
        """Its lines already in its translation language: shown in `second`
        ("": left as they are) - asked of the app, which keeps it by
        language (`second_wanted`)."""
        target = self.choices.target
        if target is not None and second != (self._second() or ""):
            self.second_wanted.emit(str(target), second)

    def set_show_mic(self, on: bool) -> None:
        if on == self.choices.show_mic:
            return
        self.choices = replace(self.choices, show_mic=on)
        self.view.show_sources(self._sources())
        self._sync_controls()
        if self.host is not None:
            self.host.columns[0]._count_side_panel()
            self.host.strips_changed()
        else:
            self._count_side_panel()
        self.changed.emit()
        self.mic_changed.emit()
        self._trace_follow("source_filter_changed")

    def set_preset(self, preset: Preset) -> None:
        """At a preset's place; the size kept."""
        area = self._area()
        caption = self.caption_rect()
        size = Size(caption.width(), caption.height())
        rect = placement.slot(preset, area, size)
        self.choices = replace(self.choices, preset=preset, geometry=rect)
        self._set_place(rect)
        self.changed.emit()

    def reset_position(self) -> None:
        """Its default slot and size, at Bottom centre."""
        area = self._primary()
        rect = placement.slot(
            Preset.BOTTOM_CENTRE, area, placement.default_size(area), self.index
        )
        self.choices = replace(self.choices, preset=Preset.BOTTOM_CENTRE, geometry=None)
        self._set_place(rect)
        self.introduce()  # shown where it now is (DECISIONS.md #56)
        self.changed.emit()

    def text_px(self) -> float:
        """Its captions' text in pixels at 100 % text size."""
        return float(self.canvas.engine.style.text_px)

    def set_locked(self, locked: bool, at_length: bool = False) -> None:
        """Locked: clicks pass through; no band, no hover, no resizing.
        `at_length`: it says how to unlock at more length (the first lock on
        Linux, 570)."""
        if locked == self.locked:
            return
        self.locked = locked
        if self.isWindow():  # a column passes clicks through with its window
            set_click_through(self, locked)  # re-mapped, never live (550)
        if locked:
            self.unsetCursor()
            if self.resize_hint is not None:
                self.resize_hint.hide()
            self.hovered = False
            self._clicked_line = None
            self._bar_hovered = False
            self._bar_edge_hovered = False
            self._hide_scroll_bar()
            self.let_in()
            self._stop_looking_for_pointer()
            self._let_go_of_word()
            self._show_band(False)
            self.go_live()
            if at_length:
                self.show_notice(first_locked_text(self.unlock_keys), FIRST_LOCKED_SEC)
            else:
                self.show_notice(locked_text(self.unlock_keys), LOCKED_SEC)
        self.unlock_spot.watch(locked and self.isVisible())
        self._show_set_up()  # not over a locked window: clicks pass through it
        self.canvas.update()
        self._wake()

    def set_unlock_keys(self, keys: str) -> None:
        """The hotkey that unlocks now ("" if it doesn't work here)."""
        if keys != self.unlock_keys:
            self.unlock_keys = keys
            self.controls["lock"].setToolTip(lock_tip(keys))
            self.canvas.update()

    def _lock_spot(self) -> QRect | None:
        """The lock in its corner, on the screen, while it shows one: where
        resting the mouse offers Unlock (`unlock_spot`) - None unlocked,
        hidden, or a joined window's column but the last."""
        if not self.locked or not self.isVisible():
            return None
        spot = self.canvas.lock_spot()
        if spot is None:
            return None
        return QRect(self.canvas.mapToGlobal(spot.topLeft()), spot.size())

    def go_live(self) -> None:
        self.canvas.start_live_return()
        self._follow_live()

    def _follow_live(self) -> None:
        # Returning live ends the current hover gesture.  Keep it ended until
        # the pointer is seen off the words again: during the glide home, words
        # can otherwise move underneath a stationary pointer and recreate the
        # hold from the line that was just released.
        self._mouse_hold_needs_reentry |= self._view_holding()
        self._hold_timer.stop()
        self._mouse_anchor = None
        self.view.scroll.follow()
        self._refresh()
        self._trace_follow("back_to_live")

    def go_to_oldest(self) -> None:
        """Jump to the oldest caption kept in this window."""
        self._hold_timer.stop()
        self._mouse_anchor = None
        lines = self.canvas.lines_in_view()
        if not lines:
            return
        self.canvas.glide.stop()
        self.canvas.scroll_to(lines[0].key)
        self._refresh()
        self._reveal_scroll_bar()

    def _navigation_key(self, event: QKeyEvent) -> bool:
        """Window-level Home / Ctrl+Home (first caption) and End / Ctrl+End (live)."""
        if self.locked:
            return False
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        ctrl = Qt.KeyboardModifier.ControlModifier
        allowed = (
            (Qt.KeyboardModifier.NoModifier, ctrl, Qt.KeyboardModifier.MetaModifier)
            if on_a_mac()
            else (Qt.KeyboardModifier.NoModifier, ctrl)
        )
        if mods not in allowed:
            return False
        key = event.key()
        if key == Qt.Key.Key_Home:
            self.go_to_oldest()
            event.accept()
            return True
        if key == Qt.Key.Key_End:
            self.go_live()
            event.accept()
            return True
        return False

    def set_live_keys(self, keys: str) -> None:
        """Cache Back to live's OS-written key for its pill and tip."""
        self.pill.set_key(keys)
        self.pill.setToolTip(live_tip(keys))
        self._fit_live_pill()

    def _fit_live_pill(self) -> None:
        self.pill.setText(self._live_text, self._live_short)
        self.pill.fit(self.caption_rect().width() - 12)

    # -- in a joined window -------------------------------------------------------------

    def set_host(self, host: "JoinedWindow | None", *, notify: bool = True) -> None:
        """A column of `host` - a child widget, with no window of its own -
        or a window of its own again, at its own place, in its own mode. Not
        shown: the caller shows it. Its captions, scroll-back and layouts
        are the same either way."""
        if host is self.host:
            return
        self.leave_study()
        self.close_settings()
        self._let_go_of_word()
        if self.popover is not None:  # its rows differ: made again when next opened
            self.popover.deleteLater()
            self.popover = None
        if self.set_up is not None:  # still asked: over it again where it shows (554)
            self.set_up.hide()
        self._show_band(False)
        self.hovered = False
        self.let_in()
        self.close_side_panel()
        self.host = host
        if host is not None:
            self.setParent(host)
        else:
            flags = WINDOW_FLAGS
            if self.locked:
                flags |= Qt.WindowType.WindowTransparentForInput
            self.setParent(None, flags)
            self.setWindowOpacity(self._alpha)
            self.setGeometry(to_qrect(self._start_place()))
        if notify:
            self.host_changed()
        self.introduce()  # joined, or back at its own place: shown there

    def host_changed(self) -> None:
        """Its joined window's columns or mode changed: its strip fitted
        again, and drawn; its notices where they now show."""
        self._count_side_panel()
        self._fit_band()
        self._refresh()
        self._wake()

    def inner_sides(self) -> tuple[bool, bool]:
        """Whether another column of its joined window is beyond its left
        edge, and beyond its right."""
        host = self.host
        if host is None or self not in host.columns:
            return False, False
        index = host.columns.index(self)
        return index > 0, index < len(host.columns) - 1

    def show_band(self, shown: bool) -> None:
        """Its strip shown or gone: a joined window shows its columns' together."""
        self._show_band(shown)

    def set_hovered(self, hovered: bool) -> None:
        """The mouse over its joined window: the whole panel is drawn. New
        captions wait only while it's on a column's words (`_hold_on_words`)."""
        hovered = hovered and not self.locked
        if not hovered:
            self.let_go()
        if hovered != self.hovered:
            self.hovered = hovered
            self.canvas.update()
            self._wake()

    # -- the controls -------------------------------------------------------------------

    def _action(
        self,
        name: str,
        text: str,
        tip: str = "",
        slot: Callable[[], object] | None = None,
        glyph: Glyph | None = None,
        checkable: bool = False,
    ) -> QAction:
        action = _CaptionAction(text, self, glyph)
        action.setObjectName(f"caption_window.{name}")
        action.setToolTip(tip or text)
        action.setCheckable(checkable)
        if slot is not None:
            action.triggered.connect(slot)
        self.controls[name] = action
        return action

    def _strip_button(self, name: str) -> QToolButton:
        button = self.controls[name].button
        assert button is not None
        return button

    @property
    def buttons(self) -> dict[str, QToolButton]:
        """Strip buttons in display order."""
        return dict(self._strip_buttons())

    def _strip_buttons(self) -> Iterator[tuple[str, QToolButton]]:
        return ((name, self._strip_button(name)) for name in STRIP_BUTTONS)

    def _build_controls(self) -> None:
        """Every control of the window, once each, as a named action
        (`controls`): the hover strip draws those named in STRIP, the
        settings popover the rest (`settings_popover.ROWS`)."""
        self.controls: dict[str, _CaptionAction] = {}
        self._action(
            "links",
            _tr("Word links"),
            _tr("Word links"),
            glyph=Glyph.LINKS,
            checkable=True,
        ).triggered.connect(
            lambda on: self.links_wanted.emit(bool(on), self.readings())
        )
        self._action(
            "smaller",
            "A-",
            hotkeys_here(_tr("Smaller captions (Ctrl+wheel)")),
            lambda: self.step_text(-1),
        )
        self._action(
            "bigger",
            "A+",
            hotkeys_here(_tr("Bigger captions (Ctrl+wheel)")),
            lambda: self.step_text(1),
        )
        self._action(
            "translation_smaller",
            "A-",
            _tr("Smaller translation"),
            lambda: self.step_translation(-1),
        )
        self._action(
            "translation_bigger",
            "A+",
            _tr("Bigger translation"),
            lambda: self.step_translation(1),
        )
        self._action(
            "translation_same",
            _tr("Match"),
            _tr("Set the translation size equal to the caption size"),
            self.match_translation_size,
        )
        self._sync_translation_size()
        self._action(
            "lock",
            _tr("Lock all caption windows"),
            lock_tip(self.unlock_keys),
            self.lock_wanted.emit,
            glyph=Glyph.LOCK,
        )
        self._action(
            "settings",
            _tr("Settings"),
            _tr("Settings"),
            self.toggle_settings,
            glyph=Glyph.SETTINGS,
        )
        self._action(
            "minimise",
            _tr("Minimise"),
            slot=self.showMinimized,
            glyph=Glyph.MINIMISE,
        )
        self._action("stop", "", slot=self.stop_wanted.emit, glyph=Glyph.CLOSE)
        self._action(
            "report",
            _tr("Report a problem"),
            _tr("Report a problem"),
            self.report_wanted.emit,
            glyph=Glyph.REPORT,
        )
        self._action(
            "start_like_this",
            _tr("Start new windows with these languages"),
            _tr(
                "New caption windows take this one's languages - what they "
                "speak too, not Detect"
            ),
            checkable=True,
        ).triggered.connect(lambda on: self.start_like_this_wanted.emit(bool(on)))
        self._action(
            "ask_set_up",
            _tr("Ask when a window opens"),
            _tr(
                "Each new caption window asks what its app speaks and what to "
                "translate into, until you choose Use as my default"
            ),
            checkable=True,
        ).triggered.connect(lambda on: self.ask_set_up_wanted.emit(bool(on)))
        self._action(
            "lyrics",
            _tr("Lyrics"),
            _tr(
                "Captions singing in music players whose spoken language is "
                "Detect. Their sound is sent even without speech, a few seconds at "
                "a time. Off: only speech is sent"
            ),
            checkable=True,
        ).triggered.connect(lambda on: self.lyrics_wanted.emit(bool(on)))
        self._action(
            "show_mic",
            _tr("Show my speech here"),
            _tr("Your mic is sent for your captions only while this is on"),
            checkable=True,
        ).triggered.connect(lambda on: self.set_show_mic(bool(on)))
        self._action(
            "all_settings",
            _tr("All caption settings…"),
            _tr(
                "Colours, font, word links and the rest - for every window, in Settings"
            ),
            self.all_settings_wanted.emit,
        )
        self._action(
            "copy_all",
            _tr("Copy all captions"),
            _tr("Every caption this window holds, with its time and translation"),
            self.copy_all,
        )
        self._action(
            "transcript",
            _tr("Side panel"),
            key_tooltip(
                _tr("Side panel"),
                self.local_keys.window_key_label(WindowAction.SIDE_PANEL),
            ),
            self.transcript_wanted.emit,
            glyph=Glyph.SIDE_PANEL,
        )
        self._action(
            "saved_sentences",
            _tr("Open in Polyglotic"),
            key_tooltip(
                _tr("Open in Polyglotic"),
                self.local_keys.window_key_label(WindowAction.OPEN),
            ),
            (self.saved_sentences_wanted.emit),
            glyph=Glyph.SHOW_IN_TRANSCRIPT,
        )
        self._action(
            "join",
            _tr("Join windows"),
            _tr("Every caption window side by side in one window"),
            self.join_wanted.emit,
        )

    def _build_band(self, *, recording_available: bool) -> None:
        band = self.band = QWidget(self)
        band.setObjectName("caption_window.band")
        band.setMouseTracking(True)  # the band's gaps pass the mouse to the window
        band.setStyleSheet(band_style(self.bar))
        row = QHBoxLayout(band)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(STRIP_GAP_PX)
        self.tag = SourceTag(band)
        self.tag.ink = self.bar
        self.tag.setMouseTracking(True)
        # the label takes what it needs, and is what shortens when it's narrow
        self.tag.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        row.addWidget(self.tag)
        chip = self.chip = QToolButton(band)
        chip.setObjectName("caption_window.band.languages")
        chip.setProperty("chip", True)
        chip.setCursor(Qt.CursorShape.PointingHandCursor)
        chip.setMouseTracking(True)
        chip.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        chip.clicked.connect(self.toggle_languages)
        row.addWidget(chip)
        self.record_button = audio_clips.RecordButton(band)
        self.record_button.label_changed.connect(self._fit_band)
        self.record_button.toggled.connect(lambda _: self.canvas.update())
        self.record_button.toggled.connect(self._wake)
        row.addWidget(self.record_button)
        self.record_button.setVisible(recording_available)
        row.addStretch(1)
        self.strip_labels = StripLabels.FULL
        # A hidden button measures the same style as the chip it sizes,
        # without changing any visible button's contents or focus.
        self._chip_probe = QToolButton(band)
        self._chip_probe.setProperty("chip", True)
        self._chip_probe.hide()
        self._chip_widths: dict[str, int] = {}
        self.mic_button = MicButton(band)
        self.mic_button.clicked.connect(lambda on: self.set_show_mic(bool(on)))
        row.addWidget(self.mic_button)
        # a capped plan's allowance left (684): hidden on an unlimited plan
        self.usage_ring = UsageRing(band)
        row.addWidget(self.usage_ring)
        for name in STRIP_BUTTONS:
            action = self.controls[name]
            button = QToolButton(band)
            button.setObjectName(f"caption_window.band.{name}")
            button.setDefaultAction(action)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setMouseTracking(True)
            button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            action.button = button
            row.addWidget(button)
        # the window is never active, so Qt never shows their tooltips (395)
        self.tips = StripTips(self)
        self.tips.watch(self.tag, self.tag.tip_at)
        for _, button in self._strip_buttons():
            self.tips.watch(button)
        self.tips.watch(self.chip)
        self.tips.watch(self.mic_button)
        self.tips.watch(self.usage_ring)
        self.tips.watch(self.record_button)
        self._draw_glyphs()
        band.hide()
        self._configure_view()
        self._refresh_popovers()
        self._sync_controls()

    def _draw_glyphs(self) -> None:
        """The strip's icon buttons' icons, at the text size now and in its
        panel's colours, each as wide as its glyph was (`glyphs.text_width`)."""
        side = style.px(GLYPH_PX)
        ink = self.bar
        for action in self.controls.values():
            if (glyph := action.glyph) is not None:
                action.setIcon(icon(glyph, ink.text, side, disabled=ink.disabled))
                if action.button is not None:
                    fit_glyph(action.button, side)
        self._count_side_panel()
        self.chip.setIcon(icon(Glyph.LANGUAGES, ink.text, side, disabled=ink.disabled))
        self.chip.setIconSize(QSize(side, side))
        probe = self._chip_probe
        probe.setIcon(self.chip.icon())
        probe.setIconSize(self.chip.iconSize())
        probe.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        probe.ensurePolished()
        self._icon_chip_width = probe.sizeHint().width()
        self._chip_widths.clear()
        self.mic_button.set_ink(ink, side)
        self.usage_ring.set_ink(
            ink.text,
            ink.disabled,
            readable_on(LOW_COLOUR, self.look.background, BAR_CONTRAST),
            side,
        )
        if hasattr(self, "line_save_button"):
            self._draw_line_action_glyphs()

    def _build_line_actions(self) -> None:
        """Overlay Save, Listen and Copy on a hovered caption's margin
        (polyglotic-hq 950, 1017): never take focus and never shift layout.
        Each tooltip names its bound key."""
        box = self.line_actions = QWidget(self)
        box.setObjectName("caption_window.line_actions")
        box.setAccessibleName(_tr("Caption actions"))
        box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        box.setMouseTracking(True)
        row = QHBoxLayout(box)
        row.setContentsMargins(*(LINE_ACTION_MARGIN,) * 4)
        row.setSpacing(2)
        buttons: list[QToolButton] = []
        for key, invoke in (
            (LineActionKey.SAVE, self._save_hovered_line),
            (LineActionKey.LISTEN, self._listen_hovered_line),
            (LineActionKey.EDIT, self._edit_hovered_line),
            (LineActionKey.COPY, self._copy_hovered_line),
        ):
            button = QToolButton(box)
            button.setObjectName(f"caption_window.line_actions.{key.value}")
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setMouseTracking(True)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.clicked.connect(invoke)
            row.addWidget(button)
            buttons.append(button)
        (
            self.line_save_button,
            self.line_listen_button,
            self.line_edit_button,
            self.line_copy_button,
        ) = buttons
        self.line_listen_button.setEnabled(self.line_speaker is not None)
        self.line_edit_button.setEnabled(self.learner is not None)
        self.tips.watch(self.line_save_button, near=True)
        self.tips.watch(self.line_listen_button, near=True)
        self.tips.watch(self.line_edit_button, near=True)
        self.tips.watch(self.line_copy_button, near=True)
        self._style_line_actions()
        self._draw_line_action_glyphs()
        box.installEventFilter(self)
        box.hide()

    def _style_line_actions(self) -> None:
        """Style the hover Save/Copy pill in the panel's own colours."""
        if not hasattr(self, "line_actions"):
            return
        ink = self.bar
        bg = QColor(self.look.background)
        alpha = max(self.look.opacity, 0.88)
        button_side = style.px(LINE_ACTION_SIDE)
        hover_bg = "rgba(20,24,32,0.08)" if ink.light else f"rgba({ink.shade},0.18)"
        pressed_bg = "rgba(20,24,32,0.14)" if ink.light else f"rgba({ink.shade},0.28)"
        sheet = f"""
QWidget#caption_window\\.line_actions {{
  background: rgba({bg.red()},{bg.green()},{bg.blue()},{alpha:.2f});
  border: {LINE_ACTION_BORDER}px solid rgba({ink.shade},0.18);
  border-radius: {MARK_RADIUS}px;
}}
QToolButton {{
  background: transparent; color: {ink.text}; border: 1px solid transparent;
  border-radius: {line_action_radius()}px; padding: 0;
  min-width: {button_side}px; min-height: {button_side}px;
  max-width: {button_side}px; max-height: {button_side}px;
}}
QToolButton:hover:enabled {{ background: {hover_bg}; }}
QToolButton:pressed:enabled {{ background: {pressed_bg}; }}
QToolButton:focus {{ border-color: {ink.text}; }}
"""
        if self.line_actions.styleSheet() != sheet:
            self.line_actions.setStyleSheet(sheet)

    def _bookmarks_changed(self) -> None:
        self._count_side_panel()
        self._draw_line_action_glyphs()
        self.canvas.update()

    def _count_side_panel(self) -> None:
        columns = self.host.columns if self.host is not None else (self,)
        sources = {source for column in columns for source in column._sources()}
        count = sum(source in sources for source, _ in self._saved_occurrences)
        count += self._panel_word_count
        button = self._strip_button("transcript")
        count_text = str(count) if count else ""
        changed = button.text() != count_text
        button.setText(count_text)
        button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            if count
            else Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        if count:
            button.setFixedWidth(button.sizeHint().width())
        else:
            fit_glyph(button, style.px(GLYPH_PX))
        if changed and hasattr(self, "_icon_chip_width"):
            self._fit_band()

    def set_panel_word_count(self, count: int) -> None:
        if count != self._panel_word_count:
            self._panel_word_count = count
            self._count_side_panel()

    def _draw_line_action_glyphs(self) -> None:
        side = style.px(GLYPH_PX)
        ink = self.bar
        button_side = style.px(LINE_ACTION_SIDE)
        for button, action in self._sync_line_action_labels():
            button.setIcon(icon(action.icon, ink.text, side, disabled=ink.disabled))
            button.setIconSize(QSize(side, side))
            button.setFixedSize(button_side, button_side)
        self.line_actions.adjustSize()
        if layout := self.line_actions.layout():
            layout.activate()

    def _sync_line_action_labels(self) -> list[tuple[QToolButton, LineAction]]:
        labelled = []
        for button, key, action in (
            (self.line_save_button, LineKey.SAVE, self._line_save_action()),
            (self.line_listen_button, LineKey.LISTEN, self._line_listen_action()),
            (
                self.line_edit_button,
                LineKey.EDIT,
                by_key(actions(), LineActionKey.EDIT),
            ),
            (
                self.line_copy_button,
                LineKey.COPY,
                by_key(actions(), LineActionKey.COPY),
            ),
        ):
            button.setToolTip(action.tooltip_for(self.local_keys.line_key_label(key)))
            button.setAccessibleName(action.name)
            labelled.append((button, action))
        return labelled

    def sync_line_shortcuts(self) -> None:
        self._sync_line_action_labels()
        self.controls["transcript"].setToolTip(
            key_tooltip(
                self.controls["transcript"].text(),
                self.local_keys.window_key_label(WindowAction.SIDE_PANEL),
            )
        )
        self.controls["saved_sentences"].setToolTip(
            key_tooltip(
                self.controls["saved_sentences"].text(),
                self.local_keys.window_key_label(WindowAction.OPEN),
            )
        )

    def _line_save_action(self) -> LineAction:
        key = getattr(self, "_hovered_line", None)
        saved = key is not None and self._saved_line(key)
        return by_key(actions(saved=saved), LineActionKey.SAVE)

    @property
    def line_speaker(self) -> LineSpeaker | None:
        return self._line_speaker

    @line_speaker.setter
    def line_speaker(self, speaker: LineSpeaker | None) -> None:
        self._line_speaker = speaker
        self._line_karaoke.bind(speaker, self.sync_line_listen)
        if hasattr(self, "line_listen_button"):
            self.sync_line_listen()

    def _set_karaoke_words(self, words: dict[int, list[Words]]) -> None:
        if words != self.canvas.said_now:
            self.canvas.said_now = words
            self.canvas.update()

    def _line_listen_action(self) -> LineAction:
        line = (
            self._line_by_key(self._hovered_line)
            if self._hovered_line is not None
            else None
        )
        target = (
            target_for_line(line, self._saved_occurrences, self.line_for)
            if line is not None
            else None
        )
        playing = bool(
            target is not None
            and self.line_speaker is not None
            and self.line_speaker.playing_target(target)
        )
        recording = bool(
            target is not None
            and self.line_speaker is not None
            and self.line_speaker.has_recording(target)
        )
        return listen_action(playing, recording=recording)

    def sync_line_listen(self) -> None:
        self.line_listen_button.setEnabled(self.line_speaker is not None)
        self._draw_line_action_glyphs()

    def _line_save_glyph(self) -> Glyph:
        key = getattr(self, "_hovered_line", None)
        return (
            Glyph.SAVE_FILLED
            if key is not None and self._saved_line(key)
            else Glyph.SAVE
        )

    def _sync_controls(self) -> None:
        """The controls show the window's choices."""
        on = self.choices.show_mic
        self.controls["show_mic"].setChecked(on)
        self.mic_button.setChecked(on)
        tip = mic_button_tip(on)
        self.mic_button.setToolTip(tip)
        self.mic_button.setAccessibleName(_tr("Show my speech here"))
        self.mic_button.setAccessibleDescription(tip)
        if not on:
            self.mic_button.show_level(None)
        self._show_links()
        stop = _tr("Stop captioning {app}").format(app=self.label.name)
        self.controls["stop"].setText(style.button_text(stop))
        self.controls["stop"].setToolTip(stop)
        self.record_button.set_source(self.label.name)
        # A screen reader says the action's words for each of the strip's
        # buttons, including the icons.
        for name, button in self._strip_buttons():
            button.setAccessibleName(self.controls[name].text())
        self._fit_band()
        self._refresh_popovers()

    def _refresh_popovers(self) -> None:
        """Every popover of its that shows says its choices as they are now."""
        for each in (*self._strip_popovers(), self.set_up):
            if each is not None and each.isVisible():
                each.refresh()

    def _show_links(self) -> None:
        """The strip's word links button: on or off. With what was said
        hidden it can change nothing - a link joins a word of what was said
        to its translation - so it's off to clicks and says why, in Look's
        words (249's F9; polyglotic-hq 258)."""
        links = self.controls["links"]
        links.setChecked(self.look.word_links is not WordLinks.OFF)
        links.setEnabled(self.look.show_original)
        links.setToolTip(
            _tr("Word links")
            if self.look.show_original
            else _tr(
                "Word links need what was said: turn on “Show the original above "
                "the translation” in Settings"
            )
        )

    def set_reporting(self, on: bool) -> None:
        """Show "Report a problem" on the strip: an alpha tester's (275)."""
        if on != self.reporting:
            self.reporting = on
            self._fit_band()
            if self.host is not None:
                self.host.strips_changed()

    def _strip_visibility(self) -> dict[str, bool]:
        """Destinations appear in separate windows or a joined first column."""
        host = self.host
        separate = host is None
        destinations = host is None or not host.columns or host.columns[0] is self
        return {
            # A column uses the joined window's lock at the right of the last.
            "lock": separate,
            **dict.fromkeys(DESTINATIONS, destinations),
            **({"minimise": separate} if CAPTION_TASKBAR else {}),
            "report": self.reporting,
        }

    def _fit_band(self) -> None:
        action = self.controls["saved_sentences"]
        if (self.host or self).in_study:
            from polyglotic_desktop.ui_next.study_page import study_text

            destination = study_text("Pop out captions")
        else:
            destination = _tr("Open in Polyglotic")
        if action.text() != destination:
            action.setText(destination)
            self._strip_button("saved_sentences").setAccessibleName(destination)
            self.sync_line_shortcuts()
        for name, visible in self._strip_visibility().items():
            self._strip_button(name).setVisible(visible)
        insets = self._panel_insets()
        left_pad = placement.CORNER_ZONE + insets.left
        right_pad = placement.CORNER_ZONE + insets.right
        room = self.host.controls_width(self) if self.host is not None else 0
        width = max(0, self.canvas.width() - left_pad - right_pad - room)
        target = self.choices.target
        languages = language_chip_label(self.choices.spoken_language, target)
        name = in_sentence(_tr("Languages: {languages}"), languages=languages)
        label = languages + " "
        chip_width = self._chip_width(label)
        self.mic_button.setVisible(self.mic_offered())
        chip_room = width - self._strip_buttons_width()
        self.tag.show_label(self.label, False, self.theme_words())
        tag_room = self.tag.short_width()
        tag_whole = self.tag.whole_width()
        self.strip_labels = StripLabels.FULL
        if chip_room - chip_width < tag_whole:
            # The source's name says what's captioned, so it gives way last
            # (polyglotic-hq 1097): the language chip steps down to its code;
            # only then is the name cut, and then the chip becomes an icon.
            #: Caption bar at a narrow width: only the translation language's code.
            short_language = (
                _tr("→ {code}").format(code=target.upper())
                if target
                else _tr("Original only")
            )
            label = short_language + " "
            chip_width = self._chip_width(label)
            self.strip_labels = StripLabels.SHORT
            if chip_room - chip_width < tag_room:
                self.strip_labels = StripLabels.ICONS
                chip_width = self._icon_chip_width
        icons = self.strip_labels is StripLabels.ICONS
        self.tag.show_dot(icons)
        self.tag.setMinimumWidth(self.tag.icon_width() if icons else tag_room)
        chip = self.chip
        popover = self.languages
        visible = not icons or chip_room - self.tag.icon_width() >= chip_width
        if chip.accessibleName() != name:
            chip.setAccessibleName(name)
            chip.setToolTip(name)
        chip.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonIconOnly
            if icons
            else Qt.ToolButtonStyle.ToolButtonTextOnly
        )
        chip.setText(
            ""
            if icons
            else dropdown_label(label, popover is not None and popover.isVisible())
        )
        chip.setFixedWidth(chip_width)
        overflow_changed = chip.isHidden() == visible
        chip.setVisible(visible)
        # inside the corner zones and panel shadow insets, so every edge still resizes
        self.band.setGeometry(
            self.canvas.x() + left_pad,
            self.canvas.y() + insets.top + placement.EDGE_ZONE - 1,
            width,
            band_height() - placement.EDGE_ZONE,
        )
        layout = self.band.layout()
        assert layout is not None
        layout.activate()
        if popover is not None and popover.isVisible():
            popover.follow_anchor(self._chip_anchor(chip))
        for popover in (self.popover, self.bar_controls):
            if popover is not None and popover.isVisible():
                popover.follow_anchor(self._chip_anchor(self._strip_button("settings")))
                if overflow_changed:
                    popover.refresh()
        if self.band_shown:
            self._place_overlays()

    def _strip_buttons_width(self) -> int:
        """Room for the fixed buttons and chip gaps. A joined window measures
        each column before it fits, using destinations for its current host."""
        visible = self._strip_visibility()
        return STRIP_GAP_PX + sum(
            laid_width(button) + STRIP_GAP_PX
            for name, button in (
                *self._strip_buttons(),
                ("mic", self.mic_button),
                ("usage", self.usage_ring),
                ("record", self.record_button),
            )
            if visible.get(name, not button.isHidden())
        )

    def _chip_width(self, label: str) -> int:
        if label not in self._chip_widths:
            probe = self._chip_probe
            probe.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            widths = []
            for opened in (False, True):
                probe.setText(dropdown_label(label, opened))
                widths.append(probe.sizeHint().width())
            self._chip_widths[label] = max(widths)
        return self._chip_widths[label]

    def _chip_anchor(self, chip: QToolButton) -> QRect:
        if chip.isHidden():
            chip = self._strip_button("settings")
        return QRect(chip.mapToGlobal(QPoint()), chip.size())

    # -- the settings popover ----------------------------------------------------------

    @property
    def settings_open(self) -> bool:
        """Its settings popover or its languages' is open."""
        return any(
            each is not None and each.isVisible() for each in self._strip_popovers()
        )

    def _strip_popovers(self) -> tuple[SettingsPopover | None, ...]:
        return (
            self.popover,
            self.bar_controls,
            self.languages,
        )

    @property
    def keyboard_bar_open(self) -> bool:
        return any(
            each is not None and each.keyboard and each.isVisible()
            for each in self._strip_popovers()
        )

    def toggle_settings(self, *, keyboard: bool = False) -> None:
        """The settings popover, beside the settings button - or closed."""
        if self.popover is not None and self.popover.isVisible():
            self.close_settings()
            return
        self.close_settings()
        if self.locked or not self.isVisible():
            return
        with spans.span("caption_window.settings"):
            if self.popover is None:
                rows = COLUMN_ROWS if self.host is not None else ROWS
                self.popover = SettingsPopover(self, self.keys, rows)
            self.popover.open_beside(
                self._chip_anchor(self._strip_button("settings")), keyboard=keyboard
            )

    def open_bar_controls(self) -> None:
        """The bar's dropdowns and own-speech switch, reached through an explicit keyboard shortcut."""
        if self.locked or not self.isVisible():
            return
        self.close_settings()
        self._show_band(True)
        if self.bar_controls is None:
            self.bar_controls = SettingsPopover(self, self.keys, KEYBOARD_BAR_ROWS)
        self.bar_controls.open_beside(
            self._chip_anchor(self._strip_button("settings")), keyboard=True
        )
        if not self.hovered:
            self._band_out.start()

    def theme_words(self) -> str:
        """No theme words: the Quiet selection was retired."""
        return ""

    def _on_label(self, event: QMouseEvent) -> bool:
        """A click on the strip's label (the app's name)."""
        if not self.band_shown:
            return False
        at = self.tag.mapFrom(self, event.position().toPoint())
        return self.tag.rect().contains(at)

    def pick_app(self) -> None:
        """Its settings, with the apps it can caption open (F12, 249): what
        a click on the strip's label opens - a window of one app's only."""
        if not self.app_choices():
            return
        if not self.settings_open:
            self.toggle_settings()
        popover = self.popover
        if popover is not None and popover.isVisible() and popover.apps.isHidden():
            popover._toggle_apps()

    def close_settings(self) -> None:
        for each in self._strip_popovers():
            if each is not None:
                each.close()

    def toggle_languages(self, *, keyboard: bool = False) -> None:
        """The bar's language chip: its three language choices and Start
        new windows like this, under the chip - or closed (465)."""
        if self.languages is not None and self.languages.isVisible():
            self.close_settings()
            self._fit_band()
            return
        self.close_settings()
        if self.locked or not self.isVisible():
            return
        if self.languages is None:
            self.languages = SettingsPopover(self, self.keys, LANGUAGE_ROWS)
            self.languages.setObjectName("caption_window.languages")
        self.languages.open_beside(self._chip_anchor(self.chip), keyboard=keyboard)
        self._fit_band()  # its arrow turned up

    def mic_offered(self) -> bool:
        """Its bar offers the own-speech switch (every window but a mic-only one)."""
        return self.mic is not None and not self._mine_only()

    def set_usage(self, meter: UsageMeter | None) -> None:
        """A capped plan's allowance left, on the bar's ring beside the mic;
        None (an unlimited plan, or signed out) shows none (684)."""
        shown = not self.usage_ring.isHidden()
        self.usage_ring.show_meter(meter)
        if shown != (meter is not None):
            self._fit_band()  # the ring takes room the labels had, or gives it back

    def set_mic_level(self, level: float | None) -> None:
        """Live mic meter on the bar's own-speech switch while it is on."""
        self.mic_button.show_level(level if self.choices.show_mic else None)

    def languages_text(self, open_: bool = False) -> str:
        """Its languages on one line, as the bar's language chip says them -
        "Detect → English ▾" - for the gear menu's row (593)."""
        return chip_text(self.choices.spoken_language, self.choices.target, open_)

    def set_line_choices(self, choices: LineChoices) -> None:
        """Its long lines and Video's lines shown, as chosen (`main`'s, by
        way of `CaptionWindows`)."""
        if choices == self.line_choices:
            return
        overflow_changed = choices.long_lines is not self.line_choices.long_lines
        self.line_choices = choices
        if overflow_changed:  # laid out again
            style = self._style()
            if style != self.canvas.engine.style:
                self.canvas.engine = self._engine(style)
            self._refresh()
        self._refresh_popovers()

    # -- the first window's set-up (465) ------------------------------------------------

    def band_bottom(self) -> int:
        """Where its captions start under the hover band (the set-up's top)."""
        return band_bottom_y(self.look.background)

    def ask_set_up(self) -> None:
        """Its three language choices asked in it (`caption_set_up`):
        shown now if it is, else when it shows."""
        if self.set_up is None:
            self.set_up = CaptionSetUp(self)
            self.set_up.done.connect(self.finish_set_up)
        self._show_set_up()

    def _show_set_up(self) -> None:
        """Over it while it shows, unlocked - a window of its own or a
        joined window's column alike: windows start joined, and a column
        once ended its set-up, so a second app opening during the first
        window's question took it away (polyglotic-hq 554)."""
        if self.set_up is None:
            return
        if self.isVisible() and not self.locked:  # a column locks with its window
            self.set_up.open_over()
        else:
            self.set_up.hide()

    def set_up_heard(self) -> None:
        """A caption came: captions start, the set-up goes - unless the
        learner is at it (the next caption after, then)."""
        if self.set_up is not None and not self.set_up.busy():
            self.finish_set_up()

    def finish_set_up(self) -> None:
        """The set-up goes, its answers this window's - and, with "Use as
        my default" chosen in it, how new windows start (478)."""
        set_up, self.set_up = self.set_up, None
        if set_up is None:
            return
        as_default = set_up.as_default.isChecked()
        set_up.close()
        set_up.deleteLater()
        self.set_up_done.emit(as_default)
        self._wake()

    def set_start_like_this(self, on: bool) -> None:
        """Whether new windows start like the last one, the spoken language
        too (the session's: `CaptionWindows`)."""
        self.controls["start_like_this"].setChecked(on)

    def set_lyrics(self, on: bool) -> None:
        """Whether music players are heard in songs mode (the learner's
        Lyrics setting, from `CaptionWindows`; decision 0287)."""
        self.controls["lyrics"].setChecked(on)

    @property
    def offers_lyrics(self) -> bool:
        """Whether its settings offer the Lyrics switch: its app is a known
        music player (`music_player`) and it hears Detect (DECISIONS.md
        #248: songs mode is kept to Detect)."""
        return self.music_player and self.choices.spoken is None

    def set_asks_set_up(self, on: bool) -> None:
        """Whether a window that opens asks its languages (the session's:
        `CaptionWindows`; 478)."""
        self.controls["ask_set_up"].setChecked(on)

    def _show_band(self, shown: bool) -> None:
        shown = shown and not self.locked
        if shown == self.band_shown:
            return
        self.band_shown = shown
        if shown:
            self._fit_band()  # the theme as it is now
        self.band.setVisible(shown)
        if self.kept_notice.isVisible() or (
            self.host is not None and self.host.kept_notice.isVisible()
        ):
            self.band.hide()
        if shown:
            self.band.raise_()
            self._tip_text_size()
        else:
            self.close_settings()
        self._place_overlays()
        if self.band.isVisible() and not self._pressed():
            point = QPointF(self.mapFromGlobal(self.pointer()))
            if self._over_band(point):
                self._hover(point)
        self.canvas.update()
        self._wake()

    def _band_left(self) -> None:
        if self.settings_open:  # the strip stays while its popover is open
            self._band_out.start()
            return
        if self.chip.isVisible():
            self._fit_band()  # its arrow down again
        self.hovered = False
        self._show_band(False)

    def _tip_text_size(self) -> None:
        few = self.canvas.rows_that_fit() <= FEW_ROWS
        self.controls["bigger"].setToolTip(
            _tr("Drag the top edge for more lines")
            if few
            else hotkeys_here(_tr("Bigger captions (Ctrl+wheel)"))
        )

    def showEvent(self, event: QShowEvent) -> None:
        self._wake()  # faded when it was hidden: it looks for the mouse again
        self.unlock_spot.watch(self.locked)
        if self.set_up is not None:  # over it once it's on the screen
            QTimer.singleShot(0, self, self._show_set_up)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (
            not CAPTION_TASKBAR
            and event.type() is QEvent.Type.WindowStateChange
            and self.isMinimized()
        ):
            # Windows minimised it ("show desktop", another app): it has no
            # taskbar button to come back from, so it's back at once
            # (polyglotic-hq 272: "the caption window will minimize")
            log.info("caption window %d minimised by Windows: restored", self.index)
            QTimer.singleShot(0, self, restore_minimised(self))

    def hideEvent(self, event: QHideEvent) -> None:
        self.hidden.emit()
        self.canvas.finish_glide()
        self.let_in()
        self._stop_looking_for_pointer()
        self.unlock_spot.watch(False)
        self.close_settings()  # hidden (Ctrl+Alt+H) or closed: so is its popover
        if self.set_up is not None:  # asked again when it shows
            self.set_up.hide()
        self._let_go_of_word()
        self.canvas.forget_panel()  # its memory: a window's size, four times over
        if self.card is not None:
            self.card.closed_with(self)  # and a card pinned from it

    # -- where it is --------------------------------------------------------------------

    def _start_place(self) -> Rect:
        area = self._primary()
        choices = self.choices
        preset = (
            choices.preset
            if choices.preset is not Preset.CUSTOM
            else Preset.BOTTOM_CENTRE
        )
        default = placement.slot(preset, area, placement.default_size(area), self.index)
        return placement.at_start(
            choices.geometry, choices.preset, self._areas(), default
        )

    def _set_place(self, rect: Rect) -> None:
        if self.host is not None:  # a column: the joined window has the place
            return
        super()._set_place(self._wide_enough(rect))

    def _wide_enough(self, rect: Rect) -> Rect:
        """`rect` at least the window's least width at the text size now
        (`_minimum`), kept on its work area. A place kept from a smaller
        text size - a window saved at 320 px, Windows' Text size since
        raised to 200 % - squashed the hover band's buttons over each other
        (its layout needed 394 px of 300; polyglotic-hq 999). A drag already
        stops at the least width."""
        least = self._minimum().width
        if rect.width >= least:
            return rect
        return placement.clamped(replace(rect, width=least), self._area(rect))

    def _keep_wide_enough(self) -> None:
        """Widened to its least width, if a new text size made it narrower."""
        if self.host is None and self.caption_rect().width() < self._minimum().width:
            self._set_place(self._place())

    def _minimum(self) -> Size:
        """Room for the captions and the strip's icons."""
        least = least_size(MIN_PANEL)
        return Size(max(least.width, self.strip_least()), least.height)

    def strip_least(self) -> int:
        """Room for the dot, all chip icons and fixed buttons, and the corners."""
        insets = self._panel_insets()
        return (
            self.tag.icon_width()
            + self._strip_buttons_width()
            + self._icon_chip_width
            + 2 * placement.CORNER_ZONE
            + insets.left
            + insets.right
        )

    # -- keeping it in step -------------------------------------------------------------

    def _refresh(self) -> None:
        """After the view changed: Back to live, a repaint."""
        if self._batching_settings:
            return
        pill_was_visible = self.pill.isVisible()
        lines = self.view.lines
        if self._link_fades:
            retained = {line.key for line in lines}
            self._link_fades = {
                key: since
                for key, since in self._link_fades.items()
                if key[0] in retained
            }
            self._link_fades_pending.intersection_update(self._link_fades)
        if self.view.scroll.following or not lines:
            self._seen = lines[-1].key if lines else -1
            self.pill.hide()
        else:
            new = sum(1 for line in lines if line.key > self._seen)
            self._live_text = (
                _tr("Back to live · {n} new").format(n=new)
                if new
                else _tr("Back to live")
            )
            self.pill.show()
        if not self._live_short:
            self._live_short = _tr("Back to live")  # after the count's: the .ts order
        self._place_overlays()
        self._sync_bar()
        self.canvas.update()
        if pill_was_visible != self.pill.isVisible():
            self._trace_follow("pill_shown" if self.pill.isVisible() else "pill_hidden")

    def _trace_follow(self, action: str) -> None:
        record_window(self, action)

    def _place_overlays(self) -> None:
        self._place_bar()
        caption = self.caption_rect()
        if self.pill.isVisible():
            self._fit_live_pill()
            self.pill.adjustSize()
            self.pill.move(
                caption.x() + (caption.width() - self.pill.width()) // 2,
                caption.bottom() - self.pill.height() - 5,
            )
            self.pill.raise_()
        if self.host is not None:
            self.host.place_notice()
        else:
            if self.notice.isVisible():
                fit_notice(self.notice, caption.width())
                at = self._notice_place()
                if at != self.notice.pos():
                    self.notice.move(at)
                self.notice.raise_()
            self.sync_notice_foot()
        if self._hovered_line is not None or self.line_actions.isVisible():
            self._place_line_actions()
        if self.kept_notice.isVisible():
            self._place_kept_notice()

    def _notice_place(self) -> QPoint:
        """Keep the notice in the strip's gap at the same place on and off
        hover (109). If the gap cannot hold it, keep it centred and show it
        below the strip while the strip is visible (376, 403)."""
        notice = self.notice
        caption = self.caption_rect()
        left = caption.x() + (caption.width() - notice.width()) // 2
        foot = band_bottom_y(self.look.background)
        if self.hint_showing():
            return QPoint(left, caption.y() + foot + NOTICE_GAP // 2)
        band = self.band.geometry()
        top = max(
            caption.y() + self._panel_insets().top + 2,
            band.center().y() - notice.height() // 2,
        )
        free_from, free_to = self._band_gap()
        if (
            free_from + notice.width() <= free_to
            and top + notice.height() <= caption.y() + foot
        ):
            return QPoint(min(max(left, free_from), free_to - notice.width()), top)
        return QPoint(left, caption.y() + foot + 4 if self.band_shown else top)

    def _band_gap(self) -> tuple[int, int]:
        """Horizontal space between the source/language and the right-hand controls."""
        band = self.band.geometry()
        if (layout := self.band.layout()) is not None:
            layout.activate()
            if not self.band.isVisible():
                # Qt defers the hidden band's resize until it shows.
                layout.setGeometry(self.band.rect())
        # The language chip always stays on the left of the stretch (3124).
        left: list[QWidget] = [self.tag]
        for widget in (self.chip, self.record_button):
            if not widget.isHidden():
                left.append(widget)
        ends = [widget.x() + widget.width() for widget in left]
        right: list[QWidget] = [b for _, b in self._strip_buttons() if not b.isHidden()]
        for chip in (self.mic_button, self.usage_ring):
            if not chip.isHidden():
                right.append(chip)
        first = min((b.x() for b in right), default=band.width())
        return band.x() + max(ends) + NOTICE_GAP, band.x() + first - NOTICE_GAP

    def sync_notice_foot(self) -> None:
        foot = self.notice_foot()
        if self._notice_foot != foot:
            self._notice_foot = foot
            self.canvas.update()

    def hint_showing(self) -> bool:
        line = self._notice_line()
        return (
            line is not None
            and self.notices.hint is not None
            and line.text() == self.notices.hint
        )

    def _hint_height(self, width: int) -> int:
        """Reserve enough room for all three hints, including wrapped drafts."""
        sheet = notice_style()
        save_key = self.local_keys.line_key_label(LineKey.SAVE)
        panel_key = self.local_keys.window_key_label(WindowAction.SIDE_PANEL)
        cached = self._hint_measurement
        if cached is not None and cached[:4] == (width, sheet, save_key, panel_key):
            return cached[4]
        measure = NoticeLabel()
        measure.setFont(self.notice.font())
        measure.setStyleSheet(sheet)
        measure.ensurePolished()
        height = 0
        for text, key in (
            (word_hint(), ""),
            (save_hint(), save_key),
            (panel_hint(), panel_key),
        ):
            measure.setText(text)
            measure.set_key(key)
            fit_notice(measure, width)
            height = max(height, measure.height())
        measure.deleteLater()
        self._hint_measurement = (width, sheet, save_key, panel_key, height)
        return height

    def notice_foot(self) -> float:
        """Where captions start below a notice over this column."""
        host = self.host
        notice = host.notice if host is not None else self.notice
        owner = host.columns[0] if host is not None and host.columns else self
        top = self.y() if host is not None else self.canvas.y()
        reserved = 0.0
        if owner.hint_reserved:
            caption = host.caption_rect() if host is not None else self.caption_rect()
            reserved = (
                caption.y()
                - top
                + band_bottom_y(owner.look.background)
                + NOTICE_GAP // 2
                + owner._hint_height(caption.width())
                + NOTICE_GAP / 2
            )
        if not notice.isVisible():
            return reserved
        area = notice.geometry()
        if host is not None and not area.intersects(self.geometry()):
            return reserved
        return max(reserved, area.bottom() - top + 1 + NOTICE_GAP / 2)

    def _notice_line(self) -> QLabel | None:
        """Where its notices show: its own line - or, in a joined window,
        the window's one line, which its first column speaks for (every
        window hears the same notices)."""
        host = self.host
        if host is None:
            return self.notice
        return host.notice if host.columns and host.columns[0] is self else None

    def _show_notice(self, now: float) -> None:
        notice, text = self.notices.showing(now)
        if notice is not None:
            text = notice_text(notice, self.notices.retry_in(now))
        if text == self.notices.hint and (
            self.kept_notice.isVisible()
            or (self.host is not None and self.host.kept_notice.isVisible())
        ):
            text = None
        line = self._notice_line()
        if line is not self.notice:
            self.notice.hide()
        if line is None:
            return
        if text is None:
            line.hide()
            self._place_overlays()  # its rows come back
            return
        key = (
            self.notices.hint_key
            if notice is None and text == self.notices.hint
            else ""
        )
        if text != line.text():
            line.setText(text)
        if isinstance(line, NoticeLabel):
            line.set_key(key)
        line.setAccessibleName(key_tooltip(text, key) if key else text)
        # a notice with a link in it - Get Plus (1893) - takes the click
        # on its link; every other lets the mouse through to the captions under it
        linked = 'href="' in text
        line.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not linked)
        if linked and not line.property("steps"):
            line.setProperty("steps", True)
            line.setCursor(Qt.CursorShape.PointingHandCursor)
            line.linkActivated.connect(self._notice_link)
        line.show()
        self._place_overlays()

    def _notice_link(self, href: str) -> None:
        """A link on the notice line: Get Plus asks for Upgrade (1893)."""
        if href == "upgrade":
            self.upgrade_wanted.emit()

    def _wake(self) -> None:
        if not self._tick_timer.isActive():
            self._wake_timer.stop()
            self._last_tick = time.monotonic()
            self._tick_timer.start()

    def link_fades(self, line: Line) -> dict[tuple[int, int], float] | None:
        """Progress for links whose two complete words have reached the view."""
        if shown_links(self.look) not in (WordLinks.COLOURS, WordLinks.ARROWS):
            return None
        duration = float(LINK_FADE_SEC.value)
        instant = duration <= 0.0 or reduced_motion()
        ends: dict[tuple[int, int], set[RowKind]] = {}
        for row in line.rows:
            visible = len(row.text.removesuffix(LIVE_TRAIL))
            for linked in row.links:
                if linked.end <= visible:
                    ends.setdefault((row.clause, linked.link), set()).add(row.kind)
        now = self.clock()
        result: dict[tuple[int, int], float] = {}
        started = False
        for identity, kinds in ends.items():
            if kinds != {RowKind.ORIGINAL, RowKind.TRANSLATION}:
                continue
            key = (line.key, *identity)
            since = self._link_fades.get(key)
            if since is None:
                since = now - duration if instant else now
                self._link_fades[key] = since
                if not instant:
                    pending = getattr(self, "_link_fades_pending", None)
                    if pending is not None:
                        pending.add(key)
                started = not instant
            result[identity] = (
                1.0 if instant else min(1.0, max(0.0, (now - since) / duration))
            )
        if started:
            self._wake()
        return result or None

    def _links_fading(self, now: float) -> bool:
        duration = float(LINK_FADE_SEC.value)
        return (
            duration > 0.0 and not reduced_motion() and bool(self._link_fades_pending)
        )

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.1, max(0.0, now - self._last_tick))
        self._last_tick = now
        moving = False
        if self._links_fading(self.clock()):
            link_now = self.clock()
            duration = float(LINK_FADE_SEC.value)
            pending = self._link_fades_pending.copy()
            active: dict[int, set[tuple[int, int]]] = {}
            for line_key, clause, link in pending:
                active.setdefault(line_key, set()).add((clause, link))
            for key, links in active.items():
                dirty_area = self.canvas.link_area(key, links)
                if dirty_area is not None:
                    self.canvas.update(dirty_area)
            self._link_fades_pending.difference_update(
                identity
                for identity in pending
                if link_now - self._link_fades[identity] >= duration
            )
            moving = bool(self._link_fades_pending)
        if self.mark_showing:
            self._last_activity = now  # speech heard: not quiet
            if not reduced_motion():
                moving = True  # the bar sweeps; still, it needs no frames
                if self.canvas.mark_rect is not None:
                    self.canvas.update(self.canvas.mark_rect)
        moving = self.canvas.update_arrival_frame() or moving
        correcting = self._correcting(self.clock())  # a quiet correction (494)
        if correcting or self._corrected:  # and one frame more, drawn as usual
            self.canvas.update()
        self._corrected = correcting
        moving = moving or correcting
        fading, new_due = self._newness(self.clock())  # the Lab's New for
        moving = moving or fading
        moving = moving or self._step_bar_fade(self.clock())
        self._show_notice(now)
        fade_after = self.look.fade_after
        line = self._notice_line()
        awake = (
            self.always_shown
            or self.record_button.isChecked()
            or (line is not None and line.isVisible())
            or self.band_shown
            or self.hovered
            or self.pointed
            or not self.view.scroll.following
            or self.mark_showing
            or self.notices.paused
            or self.set_up is not None
        )
        quiet = now - self._last_activity
        intro = self._intro_until
        introducing = intro is not None and now < intro
        target = (
            1.0
            if shows(
                awake=awake,
                introducing=introducing,
                empty=not self.view.lines,
                quiet=quiet,
                fade_after=fade_after,
            )
            else 0.0
        )
        if self._alpha != target:
            step = dt / FADE_SEC
            if abs(target - self._alpha) <= max(step, 0.001):
                self._alpha = target
            else:
                self._alpha += step if target > self._alpha else -step
            if self.host is not None:
                self.host.follow_alpha()  # it fades when every column would
            else:
                self.setWindowOpacity(self._alpha)
            if self._alpha == 0.0 and fade_after is None:  # gone, fading off
                log.info(
                    "caption window %d faded out with fading off: %s",
                    self.index,
                    "nothing to read" if not self.view.lines else "unexpected",
                )
            moving = moving or self._alpha != target
        if intro is not None and not introducing and self._alpha == 0.0:
            self._intro_until = None  # its first seconds are over
            self.canvas.update()
        if moving:
            return
        self._tick_timer.stop()  # still: woken when the next thing is due
        faded = self._alpha < 1.0 and not self.locked and self.isVisible()
        if faded and not self._point_timer.isActive():  # it looks for the mouse
            self._pointed_looks = 0
            self._point_timer.start()
        due = []
        upcoming = self.notices.next_change(now)
        if upcoming is not None:
            due.append(upcoming)
        if fade_after and self._alpha > 0.0 and not awake:
            due.append(self._last_activity + fade_after)
        if intro is not None and introducing and not awake:
            due.append(intro)
        if new_due is not None:  # a caption steps back, or starts to
            due.append(now + new_due + 0.001)
        later = [at - now for at in due if at > now]
        if later:
            self._wake_timer.start(max(1, math.ceil(min(later) * 1000)))

    def _look_for_pointer(self) -> None:
        """Faded - or shown because the mouse rests on it - whether the
        mouse is on it now: Windows passes the mouse through a faded window,
        so it hears nothing of it. Resting `POINT_REST` looks brings it
        back; leaving lets it fade again."""
        if self.locked or not self.isVisible():
            self._stop_looking_for_pointer()
            return
        on = self.window().geometry().contains(self.pointer())
        self._pointed_looks = self._pointed_looks + 1 if on else 0
        pointed = self._pointed_looks >= POINT_REST
        if pointed != self.pointed:
            self.pointed = pointed
            self._wake()
        if not pointed and self._alpha >= 1.0:
            self._point_timer.stop()  # shown for something else: Qt hears the mouse

    def _stop_looking_for_pointer(self) -> None:
        self._point_timer.stop()
        self._pointed_looks = 0
        self.pointed = False

    # -- events -------------------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        self.canvas.setGeometry(self.caption_rect())
        self._fit_band()
        self._place_overlays()
        if self.set_up is not None:
            self.set_up.follow()
        self.geometry_changed.emit(
            to_qrect(self._place()) if self.isWindow() else self.frameGeometry()
        )

    def moveEvent(self, event: object) -> None:
        if self.set_up is not None:
            self.set_up.follow()
        self.geometry_changed.emit(
            to_qrect(self._place()) if self.isWindow() else self.frameGeometry()
        )

    def _caption_place(self) -> Rect:
        return self._place()

    def enterEvent(self, event: QEnterEvent) -> None:
        self._last_pointer_at = event.globalPosition().toPoint()
        self.came_over()
        pos = event.position()
        hit = self._pointer_hit(pos)
        self._hover(pos, hit)
        self._update_bar_edge_hover(pos)
        if self.hovered or self.host is not None:
            self._hold_on_words(hit.character is not None)

    def came_over(self) -> None:
        """The mouse came over it: its band shows after BAND_IN_MS (new
        captions wait only on its words: `_hold_on_words`). Also from a
        mouse move while not hovered - Windows
        can lose the mouse's arrival: after locking and unlocking it, Qt
        heard no enter again until the app restarted (polyglotic-hq 272) -
        and while hovered it checks the mouse is still there
        (`_check_still_over`): the leave can be lost the same way."""
        if self.locked or self.host is not None:  # a column: the window's band
            return
        self.hovered = True
        self._band_out.stop()
        if not self.band_shown:
            self._band_in.start()
        self._still_over.start()
        self.canvas.update()
        self._wake()

    def _check_still_over(self) -> None:
        """Recover a move or leave that the hovered window never received."""
        if not self.hovered or self.locked or not self.isVisible():
            self._still_over.stop()
            return
        if self._pressed() or QApplication.mouseButtons() or QWidget.mouseGrabber():
            return
        at = self.pointer()
        local = self.mapFromGlobal(at)
        if not self.caption_rect().contains(local):
            self.leaveEvent(None)
            return
        if at == self._last_pointer_at:
            return
        target = QApplication.widgetAt(at)
        if target is None or target.window() is not self:
            self.leaveEvent(None)
            return
        self._last_pointer_at = at
        if target is self.scroll_bar:
            self._unhover()
            self.unsetCursor()
        elif target is self.line_actions or self.line_actions.isAncestorOf(target):
            self._unhover_word()
            self._hold()
        else:
            self._track_passive_pointer(QPointF(local))

    def leaveEvent(self, event: object) -> None:
        self._last_pointer_at = None
        if not self._pressed():
            self.unsetCursor()
        if self.resize_hint is not None:
            self.resize_hint.hide()
        self._still_over.stop()
        self._bar_edge_hovered = False
        self._schedule_bar_idle()
        self.let_go()  # a column's too: only its own words held it (554, 583)
        self._band_in.stop()
        if self._drag is None and self.host is None:
            self._band_out.start()
        if self._selecting is None:
            self._unhover()

    def _edges(self, pos: QPointF) -> Edge:
        if self.host is not None:  # a column: the joined window's edges
            return self.host.edges_at(pos + QPointF(self.x(), self.y()))
        if self.in_study:
            return Edge.NONE
        zone = GRIP if QApplication.platformName() == "cocoa" else placement.EDGE_ZONE
        caption = self.caption_rect()
        return placement.edges_at(
            pos.x() - caption.x(),
            pos.y() - caption.y(),
            caption.width(),
            caption.height(),
            zone,
        )

    def _pointer_hit(self, pos: QPointF) -> _PointerHit:
        """Classify the chrome before querying the last painted glyphs."""
        if self.locked:
            return _PointerHit(pos, None, Edge.NONE, False, None)
        divider = self._divider(pos)
        edges = self._edges(pos)
        band = self._over_band(pos)
        canvas_pos = self._canvas_position(pos)
        character = None
        if divider is None and not edges and not band:
            character = self.canvas.hit(canvas_pos)
        return _PointerHit(canvas_pos, divider, edges, band, character)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton and not self.locked:
            if self._on_held(event.position()):  # copies what's selected (358)
                self.held.copy(event.globalPosition().toPoint())
                return
            self.held.clear()
            line = self._line_at(event.position())
            if line is not None:  # its two copies (polyglotic-hq 1010)
                menu = self.line_menu(line)
                menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                # not `exec`: a press never waits in a menu's own event loop
                menu.popup(event.globalPosition().toPoint())
            return
        if event.button() != Qt.MouseButton.LeftButton or self.locked:
            return
        self._press_left(event)

    def _press_left(self, event: QMouseEvent, hit: _PointerHit | None = None) -> None:
        activate_caption_window(self)
        self.held.clear()  # a click elsewhere, or a drag of its own
        pos = event.position()
        hit = self._pointer_hit(pos) if hit is None else hit
        clicked = self._hoverable_line_at(hit)
        self._clicked_line = clicked.key if clicked is not None else None
        self._set_hovered_line(None)
        if hit.divider is not None and self.host is not None:
            self.host.press_divider(hit.divider, event.globalPosition())
            return
        if hit.character is not None:
            line, row, _, index = hit.character
            word = self._marked(hit.character)
            lookup = word is not None
            # Punctuation has no lookup but can anchor a reversed selection.
            if word is None and 0 <= index < len(line.rows[row.index].text):
                word = Marked(line.key, row.index, index, index + 1)
            if word is not None:
                self._selecting = _Selecting(word, index, QPointF(pos), lookup=lookup)
                self._hold()  # pressed on its words: they stay put (554)
                self._unhover()
                return
        if self.in_study or (self.host is not None and self.host.in_study):
            return
        if not hit.edges:
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        if self.host is not None:  # a column: the joined window moves or resizes
            self.host.press(hit.edges, event.globalPosition())
            return
        self._system_move.reset(capture=not hit.edges)
        self._drag = _Drag(hit.edges, event.globalPosition(), self._place())

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._last_pointer_at = event.globalPosition().toPoint()
        if not event.buttons() & Qt.MouseButton.LeftButton and self._pressed():
            # a press whose release never came (macOS can lose it - GitHub's
            # Mac, polyglotic-hq 515): ended as its release would end it,
            # never resized or moved by a move with no button held (the
            # pointer watch's, while the app is in the background)
            move = self.__dict__.get("_native_system_move")
            if move is None or not move.finish_if_released():
                self.mouseReleaseEvent(event)
            return
        if not self.hovered and self._drag is None:  # its arrival lost (272)
            if self.host is None:
                self.came_over()
            elif not self.host.dragging:
                self.host.came_over()
        if self._pressed() and (self.hovered or self.host is not None):
            self._hold_on_words(False)
        if self._selecting is not None:
            self._select_to(event.position())
            return
        if self.host is not None and self.host.dragging:
            self._clicked_line = None
            self.host.drag_to(event.globalPosition())
            return
        drag = self._drag
        if drag is None:
            self._track_passive_pointer(event.position())
            return
        self._system_move.drag_to(event.globalPosition())

    def _track_passive_pointer(self, pos: QPointF) -> None:
        hit = self._pointer_hit(pos)
        if self.hovered or self.host is not None:
            self._hold_on_words(hit.character is not None)
        self._update_bar_edge_hover(pos)
        self._hover(pos, hit)
        if self.resize_hint is not None and not self.locked:
            self.resize_hint.follow(pos, hit.edges)

    def _pressed(self) -> bool:
        """A press of its own under way: a drag (resizing or moving), a
        selection, or its joined window's drag."""
        return (
            self._drag is not None
            or self._selecting is not None
            or (self.host is not None and self.host.dragging)
        )

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """A double-click on a word selects it whole - as in any text - and
        holds it to copy; its first click already looked it up
        (polyglotic-hq 395: a drag selects character by character, so the
        word at once is here). It never presses again: Qt's own handler
        did, and its release pinned the word twice - two lookups, the second
        turning a word assumed known new (polyglotic-hq 397, 400). Anywhere
        else: a press, as before."""
        if event.button() != Qt.MouseButton.LeftButton or self.locked:
            self.mousePressEvent(event)
            return
        hit = self._pointer_hit(event.position())
        word = self._marked(hit.character)
        if word is None:
            self._press_left(event, hit)
            return
        activate_caption_window(self)
        shown = self.canvas.shown_row(word.key, word.row, (word.start, word.end))
        if shown is None:  # its row went as it arrived: nothing to select
            return
        row = shown[1].row
        self._selecting = None
        self.held.hold(
            Selection(
                Place(word.key, row.clause, word.start, row.kind),
                Place(word.key, row.clause, word.end, row.kind),
            )
        )

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._last_pointer_at = event.globalPosition().toPoint()
        if self._selecting is not None:
            self._pin_selected(event.globalPosition().toPoint())
            self._restore_pointer_after_gesture(event.position())
            return
        if self.host is not None:
            self.host.release()
            if not self.host.dragging:
                self._restore_pointer_after_gesture(event.position())
            return
        if self._system_move.moving:
            return
        drag, self._drag = self._drag, None
        self._restore_pointer_after_gesture(event.position())
        if drag is None or not drag.moved:
            if drag is not None and not drag.edges and self._on_label(event):
                self.pick_app()  # the strip's label: which app (F12)
            return
        self._save_drag(drag)

    def _save_drag(self, drag: _Drag) -> None:
        place = self._caption_place()
        if drag.edges:
            self.choices = replace(self.choices, geometry=place)  # the preset kept
            say_resized(f"caption window {self.index}", drag, place, self._minimum())
        else:
            self.choices = replace(self.choices, preset=drag.snapped, geometry=place)
        self._refresh()
        self.changed.emit()

    def _restore_pointer_after_gesture(self, pos: QPointF) -> None:
        """Re-hit-test hover and cursor after a selection, move, or resize.

        Mouse moves are consumed while a gesture is active, so their I-beam or
        resize cursor and cleared word hover are gesture state, not the state at
        the release point.  A release may also arrive outside the window.
        """
        if self.caption_rect().contains(pos.toPoint()):
            if not self._still_over.isActive():
                self.came_over()
            self._hover(pos)
        else:
            self.unsetCursor()
            self._unhover()

    def _divider(self, pos: QPointF) -> int | None:
        """A column: the joined window's divider at `pos`, if any (284)."""
        if self.host is None:
            return None
        return self.host.divider_at(pos + QPointF(self.x(), self.y()))

    @property
    def hovered_line(self) -> int | None:
        """The key of the caption block under the pointer, or None."""
        return self._hovered_line

    def hasSelectedText(self) -> bool:
        """Whether this caption window holds selected caption text."""
        return bool(self.held.text())

    def _hoverable_line_at(self, hit: _PointerHit) -> Line | None:
        """The padded caption block eligible for the tint and side buttons."""
        if self.locked or hit.over_band or hit.divider is not None or hit.edges:
            return None
        y = hit.canvas_pos.y()
        if y < self.canvas.clear_top:
            return None
        for line, _, rect in self.placed():
            if rect.top() - HOVER_BLOCK_PAD_Y <= y < rect.bottom() + HOVER_BLOCK_PAD_Y:
                return line
        return None

    def _set_hovered_line(self, key: int | None) -> None:
        if key == self._hovered_line:
            return
        was = self._hovered_line
        self._hovered_line = key
        self.sync_line_listen()
        self.canvas.hovered_line = key
        self._repaint_line_keys(was, key)
        self._place_line_actions()
        if (was is None) != (key is None):
            self._watch_line_keys(key is not None)

    def _place_line_actions(self) -> None:
        """Overlay the Save/Copy pill on the right margin of the hovered caption
        without shifting caption layout."""
        box = self.line_actions
        if (
            self._hovered_line is None
            or self.locked
            or self._drag is not None
            or self._selecting is not None
        ):
            if box.isVisible():
                box.hide()
            return
        hovered = next(
            (
                (line, rect)
                for line, _, rect in self.placed()
                if line.key == self._hovered_line
            ),
            None,
        )
        if hovered is None:
            if box.isVisible():
                box.hide()
            return
        target = self._line_actions_rect(*hovered)
        self.line_save_button.setEnabled(self.learner is not None)
        self.line_listen_button.setEnabled(self.line_speaker is not None)
        self.line_edit_button.setEnabled(self.learner is not None)
        if box.geometry() != target:
            box.setGeometry(target)
        if not box.isVisible():
            box.show()
            if self.band.isVisible():
                box.stackUnder(self.band)
            else:
                box.raise_()
            if self.pill.isVisible():
                self.pill.raise_()
            if self.notice.isVisible():
                self.notice.raise_()

    def _line_actions_rect(self, line: Line, found: QRectF) -> QRect:
        found = found.translated(QPointF(self.canvas.pos()))
        # Your own speech sits on the right (`own_right`) with its header
        # there: the pill goes on the left so it never covers the text.
        on_left = line.by_you and self.canvas.engine.style.own_right
        size = self.line_actions.sizeHint()
        caption = self.caption_rect()
        insets = self._panel_insets()
        min_top = caption.y() + max(
            float(band_bottom_y(self.look.background) + 2)
            if self.band_shown
            else float(insets.top + 2),
            self.canvas.clear_top,
        )
        y = round(max(min_top, found.top() + 2.0))
        if y + size.height() > caption.bottom() - 1:
            y = max(caption.y() + 2, caption.bottom() - size.height() - 1)
        right = min(
            caption.right() - placement.EDGE_ZONE - 1,
            round(found.right() + bookmark_reserve() + HOVER_BLOCK_PAD_X) - 2,
        )
        if self.scroll_bar.isVisible():
            right = min(right, self.scroll_bar.x() - 2)
        x = max(caption.x() + PAD, right - size.width())
        if on_left:
            x = caption.x() + PAD
        return QRect(x, y, size.width(), size.height())

    def paint_saved_marks(
        self,
        painter: QPainter,
        placed: Sequence[tuple[Line, LaidLine, QRectF]],
        is_saved: Callable[[Line], bool],
    ) -> None:
        """Paint each saved caption's resting filled bookmark in its reserved
        trailing gutter (or leading gutter for right-aligned own speech)."""
        if not self._saved_occurrences:
            return
        side = style.px(GLYPH_PX)
        button = self.line_save_button.geometry()
        btn_w = button.width() or style.px(LINE_ACTION_SIDE)
        btn_h = button.height() or style.px(LINE_ACTION_SIDE)
        inset = LINE_ACTION_BORDER + LINE_ACTION_MARGIN
        colour = QColor(self.bar.text)
        for line, _, rect in placed:
            if not is_saved(line) or (
                line.key == self._hovered_line and self.line_actions.isVisible()
            ):
                continue
            bar = self._line_actions_rect(line, rect).translated(-self.canvas.pos())
            on_left = line.by_you and self.canvas.engine.style.own_right
            slot_x = bar.left() + inset if on_left else bar.right() + 1 - inset - btn_w
            box = QRectF(
                slot_x + (btn_w - side) / 2,
                bar.top() + inset + (btn_h - side) / 2,
                side,
                side,
            )
            paint(painter, Glyph.SAVE_FILLED, box, colour)

    def paint_hover_time(
        self,
        painter: QPainter,
        placed: Sequence[tuple[Line, LaidLine, QRectF]],
        ink: Ink,
    ) -> tuple[QRectF | None, str]:
        """Paint the hovered caption's HH:MM beside its action pill (1017 Rule 1)."""
        if self._hovered_line is None or self.locked:
            return None, ""
        found = next(
            ((ln, r) for ln, _, r in placed if ln.key == self._hovered_line), None
        )
        if found is None:
            return None, ""
        line, rect = found
        text = line_time(line)
        font = style.ui_font()
        font.setPixelSize(style.px(12))
        width = QFontMetricsF(font).horizontalAdvance(text) + 12.0
        bar = self._line_actions_rect(line, rect).translated(-self.canvas.pos())
        on_left = line.by_you and self.canvas.engine.style.own_right
        x = (bar.right() + 5.0) if on_left else (bar.left() - 4.0 - width)
        x = max(float(PAD), min(x, self.canvas.width() - PAD - width))
        box = QRectF(x, float(bar.top()), width, float(bar.height()))
        painter.save()
        ink.paint_time(painter, text, font, box)
        painter.restore()
        return box, text

    def _sync_line_actions(self) -> None:
        """Keep the Save/Copy pill aligned if the hovered caption moved on paint."""
        if self._hovered_line is not None:
            self._place_line_actions()

    def _watch_line_keys(self, on: bool) -> None:
        """Watch this app's Ctrl+C for a hovered caption.

        Hovering never copies from another app: that Ctrl+C belongs to it,
        and copying here would overwrite what the learner just copied there.
        Only an explicit selection (HeldSelection) polls the OS for copy.
        """
        app = QApplication.instance()
        if app is not None:
            if on:
                app.installEventFilter(self)
            else:
                app.removeEventFilter(self)

    def _hover(self, pos: QPointF, hit: _PointerHit | None = None) -> None:
        if self.locked:
            return
        hit = self._pointer_hit(pos) if hit is None else hit
        if hit.divider is not None:
            self.setCursor(Qt.CursorShape.SplitHCursor)
            self._unhover()
            return
        if hit.edges:
            self.setCursor(CURSORS.get(hit.edges, Qt.CursorShape.SizeAllCursor))
            self._unhover()
            return
        block = self._hoverable_line_at(hit)
        self._set_hovered_line(block.key if block is not None else None)
        word = self._marked(hit.character)
        if word is None:
            self.setCursor(
                Qt.CursorShape.SizeAllCursor
                if hit.over_band
                else Qt.CursorShape.ArrowCursor
            )
            self._unhover_word()
            return
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        if word != self.canvas.hovered:
            was = self.canvas.hovered
            self.canvas.hovered = word
            self._repaint_lines(was, word)
        word.hover_card(self.card, self, self.word_at)

    def follow_card(self) -> None:
        """Refresh the lookup card from this window's current drawn word."""
        Marked.follow_card(self.card, self, self.word_at)

    # -- copying (polyglotic-hq 333) ------------------------------------------------------

    def _line_at(self, pos: QPointF) -> Line | None:
        """The caption drawn at `pos` - not under the hover strip, which is
        drawn over the captions."""
        if self._over_band(pos):
            return None
        for line, _, rect in self.placed():
            if rect.top() <= pos.y() < rect.bottom():
                return line
        return None

    def _finished_lines(self) -> list[Line]:
        """The finished captions it shows, oldest first - all it holds to
        scroll back through, not one still being heard."""
        return [line for line in self.canvas.lines_in_view() if not line.live]

    def copy_text(self, lines: Sequence[Line]) -> str:
        """`lines`' captions as the transcript's Copy writes them: each one's
        time, "You" on the learner's own, what was said and its translation
        (and the second language's, for a line already in the window's) -
        none for Original only; "" for no finished caption."""
        target, second = self.choices.target, self._second()
        languages = (
            []
            if target is None
            else [target]
            if second is None or second == target
            else [target, second]
        )
        names = {str(code): shown_name(str(code)) for code in languages}
        zone = datetime.now().astimezone().tzinfo  # the times this PC shows
        captions = self.view.captions_of(lines)
        seconds = {} if target is None or second is None else {target: second}
        return as_text(
            captions,
            languages,
            names,
            self.labels.you.name,
            zone,
            seconds=seconds,
            respoken=_tr("re-spoken"),
        )

    def copy_all(self) -> None:
        """The settings' Copy all captions."""
        self._copy(self._finished_lines())

    def copy_line(self, key: int) -> None:
        """Copy one line's original rows, without its heading."""
        copy_line_by_key(self, self.view, key)

    def copy_line_with_translation(self, key: int) -> None:
        """Copy one line's words and translations, without its heading."""
        copy_line_with_translations(
            self,
            self.view,
            self._finished_lines(),
            key,
            self.choices.target,
            self._second(),
        )

    def copy_line_with_heading(self, key: int) -> None:
        """Copy one caption in the transcript form, including time/language."""
        self._copy([line for line in self._finished_lines() if line.key == key])

    def line_menu(self, line: Line) -> QMenu:
        """The three deliberately distinct right-click copy forms."""
        menu = QMenu(self)
        menu.addAction(_tr("Copy"), lambda: self.copy_line(line.key))
        menu.addAction(
            _tr("Copy with translation"),
            lambda: self.copy_line_with_translation(line.key),
        )
        menu.addAction(
            _tr("Copy with time and language"),
            lambda: self.copy_line_with_heading(line.key),
        )
        return menu

    def _line_by_key(self, key: int) -> Line | None:
        return next((line for line in self.view.lines if line.key == key), None)

    def copy_caption_text(self, line: Line) -> str:
        """The unheaded card text for hover Copy and Ctrl+C."""
        return caption_line_text(self.view, line)

    def copy_hovered_line(self, *, at: QPoint | None = None) -> bool:
        """Copy the currently hovered caption to the clipboard with a themed toast."""
        return copy_line_by_key(self, self.view, self._hovered_line, at=at)

    def _copy_hovered_line(self) -> None:
        self.copy_hovered_line()

    def _show_hovered_line_in_transcript(self) -> None:
        """Open the transcript anchored at the card's first caption."""
        if self._hovered_line is not None:
            line = self._line_by_key(self._hovered_line)
            if line is None:
                self.transcript_wanted.emit()
            else:
                self.transcript_line_wanted.emit(line.caption_id)  # its stable identity

    def _edit_hovered_line(self) -> None:
        if self._hovered_line is not None:
            self._edit_line(self._hovered_line)

    def _edit_line(self, key: int) -> bool:
        if self.learner is None or (line := self._line_by_key(key)) is None:
            return False
        self.edit_line_wanted.emit(line.caption_id)
        return True

    def _listen_hovered_line(self) -> None:
        if self._hovered_line is None:
            return
        line = self._line_by_key(self._hovered_line)
        if line is not None and self.line_speaker is not None:
            self.line_speaker.listen_line(
                line, self._saved_occurrences, over=self, line_for=self.line_for
            )

    def save_line(self, key: int, *, at: QPoint | None = None) -> bool:
        """Toggle caption `key` in Saved sentences, updating its bookmark now."""
        learner = self.learner
        if learner is None:
            return False
        line = self._line_by_key(key)
        if line is None:
            return False
        occurrence_key = saved_key(line)
        self._saved_line(key)
        found = line_sentence(line, self._speaker, self.view.caption)
        if found is None:
            return False
        if occurrence_key in self._saving_lines:
            return False
        # taken out first: unsaving publishes the change `learning_changed`
        # follows, while this runs
        already = self._saved_occurrences.pop(occurrence_key, None)
        if already is not None:
            saved_vocabulary, sentence_id = already
            saved = saved_vocabulary.sentence(sentence_id)
            saved_vocabulary.unsave_sentence(sentence_id, keep_clip=True)
            if saved is not None:
                self._undo_unsave.offer(
                    lambda: self._restore_unsaved(
                        occurrence_key, saved_vocabulary, saved
                    ),
                    lambda: saved_vocabulary.delete_sentence_clip(sentence_id),
                )
                show_toast(
                    _tr("Caption unsaved — Undo"),
                    self,
                    at,
                    duration=UNDO_TOAST_SEC.value,
                    action=self.undo_unsave,
                    expired=self._undo_unsave.clear,
                )
            else:
                saved_vocabulary.delete_sentence_clip(sentence_id)
            self._bookmarks.changed.emit()
            return True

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
            try:
                occurrence = (
                    save_occurrence(vocabulary, found, line, self.line_for, clip=True)
                    if vocabulary is not None
                    else None
                )
            except ValueError:
                occurrence = None
            if occurrence is None:
                retry_sentence_save(self, at, start)
                return
            assert vocabulary is not None
            sentence_id = occurrence
            self._saved_occurrences[occurrence_key] = (vocabulary, sentence_id)
            self._bookmarks.changed.emit()
            if isValid(self):
                self.line_saved.emit()
                show_toast(
                    "{saved} — {open}".format(
                        saved=saved_feedback(),
                        open=QCoreApplication.translate(
                            "SidePanel", "Open in Polyglotic"
                        ),
                    ),
                    self,
                    at,
                    action=lambda: self.saved_sentence_wanted.emit(
                        found.language, sentence_id
                    ),
                )

        start()
        return (
            occurrence_key in self._saving_lines
            or occurrence_key in self._saved_occurrences
        )

    def _restore_unsaved(self, occurrence_key: SavedKey, vocabulary, sentence) -> None:
        vocabulary.restore_sentence(sentence)
        self._saved_occurrences[occurrence_key] = (vocabulary, sentence.id)
        self._bookmarks.changed.emit()

    def undo_unsave(self) -> bool:
        """Restore the most recently unsaved caption occurrence once."""
        return self._undo_unsave.undo()

    def _saved_line(self, key: int) -> bool:
        """Whether caption `key` is in Saved sentences.

        Current saves stay in the occurrence map.  A line whose sentence was
        saved earlier, or by an older version, is recovered once from its
        durable History reference, then kept in that same map.
        """
        line = self._line_by_key(key)
        if line is None or self.learner is None:
            return False
        occurrence_key = saved_key(line)
        if occurrence_key in self._saved_occurrences:
            return True
        original = next(
            (row for row in line.rows if row.kind is RowKind.ORIGINAL), None
        )
        vocabulary = self.learner.of(
            str(original.language) if original is not None else None
        ).vocabulary
        reference = self.line_for(line.caption_id)
        if reference is None:
            return False
        occurrence = (id(vocabulary), reference.session_id, reference.line_number)
        if occurrence in self._unsaved_occurrences:
            return False
        sentence = vocabulary.sentence_saved_at(
            reference.session_id, reference.line_number
        )
        if sentence is None:
            self._unsaved_occurrences.add(occurrence)
            return False
        self._saved_occurrences[occurrence_key] = (vocabulary, sentence.id)
        return True

    def _save_hovered_line(self) -> None:
        if self._hovered_line is not None:
            self.save_line(self._hovered_line)

    def sentence_save_state(self, key: int) -> bool | None:
        """Whether caption `key` is saved, or None when saving is unavailable."""
        if self.learner is None or (line := self._line_by_key(key)) is None:
            return None
        if self._saved_line(key):
            return True
        return (
            False
            if line_sentence(line, self._speaker, self.view.caption) is not None
            else None
        )

    def toggle_sentence_save(self, key: int) -> bool:
        return self.save_line(key)

    def _copy(self, lines: Sequence[Line]) -> None:
        """`lines` to the clipboard - nowhere else: caption text is never
        logged, sent or kept - and the notice line says so; or that there's
        nothing to copy yet (no caption finished)."""
        self.close_settings()
        text = self.copy_text(lines) if lines else ""
        if not text:
            self.show_notice_in_window(_tr("Nothing to copy yet"), COPIED_SEC)
            return
        QGuiApplication.clipboard().setText(text)
        self.show_notice_in_window(
            _trn("Copied %Ln caption(s)", len(lines)), COPIED_SEC
        )

    # -- the lookup ---------------------------------------------------------------------

    def _marked_at(self, pos: QPointF) -> Marked | None:
        """The word under `pos`, by the word split - None for none."""
        return self._marked(self.canvas.hit(self._canvas_position(pos)))

    def _marked(self, hit: _caption_canvas.CharacterHit | None) -> Marked | None:
        learner = self.learner
        if learner is None or hit is None:
            return None
        line, row, _, index = hit
        return Marked.from_hit(learner, line, row, line.rows[row.index].text, index)

    def word_at(self, marked: Marked) -> WordAt | None:
        """What the lookup needs for `marked`: the text, its context (the
        caption's row and its translation) and where it is on the screen -
        None if its line isn't drawn any more."""
        shown = self.canvas.shown_row(
            marked.key, marked.row, (marked.start, marked.end)
        )
        if shown is None:
            return None
        line, row, origin = shown
        anchors = lookup_span(
            self.canvas, row.rectangles(marked.start, marked.end), origin
        )
        if anchors is None:
            return None
        word, reading = anchors
        area = self.area_at(to_qrect(word))
        top = self.canvas.clear_top
        viewport = QRectF(
            0.0,
            top,
            float(self.canvas.width()),
            max(0.0, PAD + self.canvas._view_height() - top),
        )
        lines = visible_line_rects(
            self.placed(), viewport, self.canvas.mapToGlobal(QPoint(0, 0))
        )
        return marked.lookup_word(
            line.rows[row.index].text,
            line,
            row.row,
            self.view.caption(line.key),
            (word, reading, area),
            self.view.fallbacks,
            lines,
        )

    def _repaint_line_keys(self, *keys: int | None) -> None:
        """Repaint only the canvas regions belonging to `keys`."""
        for key in keys:
            if key is None:
                continue
            area = self.canvas.line_area(key)
            if area is None:
                self.canvas.update()
                return
            self.canvas.update(area)

    def _repaint_lines(self, *changed: Marked | Line | None) -> None:
        """The lines a hover change touched, repainted - those alone, not
        the window: a mouse move across words with thick arrows painted
        the whole window each time, up to 487 ms on the user's PC
        (polyglotic-hq 272)."""
        self._repaint_line_keys(
            *(each.key if each is not None else None for each in changed)
        )

    def _unhover_word(self) -> None:
        if self.canvas.hovered is not None:
            before = self.canvas.hovered
            self.canvas.hovered = None
            self._repaint_lines(before)
        if self.card is not None:
            self.card.unhover()

    def _unhover(self) -> None:
        self._unhover_word()
        self._set_hovered_line(None)

    def _let_go_of_word(self) -> None:
        """No word marked, nothing being selected (locked, hidden, closed)."""
        self._selecting = None
        self.canvas.selection = None
        self.held.clear()
        self._unhover()

    # -- selecting (polyglotic-hq 358; 340's design) ---------------------------------

    def use_say_it(self, reading: SelectionReading | None) -> None:
        """Keep the app-wide reader connected to surviving spoken feedback."""
        if self.say_it is not None:
            self.say_it.lit.disconnect(self._said_now)
        self.say_it = reading
        if reading is not None:
            reading.lit.connect(self._said_now)

    def _said_now(self, owner: object, words: dict[int, list[Words]]) -> None:
        if owner is self and words != self.canvas.said_now:
            self.canvas.said_now = words
            self.canvas.update()

    def _held_changed(self) -> None:
        self.canvas.update()
        if self.say_it is not None:  # a new selection, or none: no more reading
            self.say_it.stop_for(self)

    def _speaker(self, line: Line) -> str:
        """Who said `line`, as its label names them: "You", or its app."""
        if line.by_you:
            return self.labels.you.name
        found = self.labels.sources.get(line.source)
        return found.name if found is not None else ""

    def _on_held(self, pos: QPointF) -> bool:
        """`pos` is on the words selected - not under the hover strip."""
        chosen = self.held.selection
        if chosen is None or pos.y() < self.canvas.clear_top:
            return False
        if self._over_band(pos):
            return False
        rects = held_rects(self.placed(), chosen)
        canvas_pos = self._canvas_position(pos)
        return any(rect.contains(canvas_pos) for rect in rects)

    def _select_across(self, selecting: _Selecting, row: LaidRow, to: Place) -> None:
        """A drag from a word out of its clause and side, to `to`: a
        selection across lines, clauses and captions, from the character
        pressed on to the place the mouse is - character by character, not
        snapped to words (polyglotic-hq 395). No lookup."""
        selecting.across = True
        if self.canvas.selection is not None:
            self.canvas.selection = None  # no longer a phrase
        word = selecting.word
        start = Place(word.key, row.row.clause, selecting.anchor, row.row.kind)
        forward = to.reading_order >= start.reading_order
        anchor = start if forward else replace(start, char=selecting.anchor + 1)
        focus = replace(to, char=to.char + 1) if forward else to
        self.held.draw(Selection(anchor, focus))
        self.setCursor(Qt.CursorShape.IBeamCursor)

    def _select_to(self, pos: QPointF) -> None:
        """A drag from a word: within its clause and side, the characters
        from the one pressed on to the one under `pos`, each on its own
        (polyglotic-hq 395: "I want each character to be selectable one by
        one"); till the mouse has moved `startDragDistance`, still a click.
        Out of them: a selection (`_select_across`)."""
        selecting = self._selecting
        assert selecting is not None
        if not selecting.moved:
            if (pos - selecting.press).manhattanLength() < drag_distance():
                return
            selecting.moved = True
        pos = self._canvas_position(pos)
        word = selecting.word
        shown = self.canvas.shown_row(word.key, word.row, (word.start, word.end))
        if shown is None or self.learner is None:
            return
        line, row, origin = shown
        to = place_at(self.placed(), pos, self.canvas.clear_top)
        # A fragment can disappear between the press and a move (the
        # transcript can scroll one out from under the fixed pointer).  There is then no visible caret to
        # move to.  Keep the last precise range rather than interpreting the
        # pointer in the anchor row and collapsing a cross-row selection.
        if to is None:
            return
        if to is not None and (to.caption, to.clause, to.side) != (
            word.key,
            row.row.clause,
            row.row.kind,
        ):
            self._select_across(selecting, row, to)
            return
        if selecting.across:  # back in its own clause: a phrase again
            selecting.across = False
            self.held.clear()
        text = line.rows[row.index].text
        # A source row may be painted as several visual fragments.  Locate the
        # fragment under the current caret; otherwise a move onto wrapped row two is interpreted in the
        # pressed fragment and collapses back to row one's character.
        fragment = self.canvas.shown_row(word.key, word.row, (to.char, to.char + 1))
        if fragment is not None:
            _, row, origin = fragment
        current = self.canvas.char_at(row, origin, pos)
        low, high = sorted((selecting.anchor, current))
        selection = Marked(word.key, word.row, low, min(high + 1, len(text)))
        if selection != self.canvas.selection:
            self.canvas.selection = selection
            self.setCursor(Qt.CursorShape.IBeamCursor)
            self.canvas.update()

    def _pin_selected(self, at: QPoint) -> None:
        """A drag holds exactly the highlighted text for copying; a plain
        click still pins the word lookup."""
        selecting, self._selecting = self._selecting, None
        assert selecting is not None
        if selecting.across:  # a selection: held, no lookup
            self.held.hold()
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            return
        selection, self.canvas.selection = self.canvas.selection, None
        if selection is not None:
            shown = self.canvas.shown_row(
                selection.key, selection.row, (selection.start, selection.end)
            )
            if shown is not None:  # a phrase is a selection too: copyable
                kind, clause = shown[1].row.kind, shown[1].row.clause
                self.held.hold(
                    Selection(
                        Place(selection.key, clause, selection.start, kind),
                        Place(selection.key, clause, selection.end, kind),
                    )
                )
                self.canvas.update()
                return
            self.canvas.update()
        if not selecting.lookup:
            return
        found = self.word_at(selecting.word)
        if found is not None and self.card is not None:
            self.card.pin(found, self)

    def _wheel_zoom(self, event: QWheelEvent) -> bool:
        zoom_keys = Qt.KeyboardModifier.ControlModifier
        if on_a_mac():
            # Qt normally reports Command as ControlModifier and Control as MetaModifier.
            zoom_keys |= Qt.KeyboardModifier.MetaModifier
        if not event.modifiers() & zoom_keys:
            return False
        delta = event.angleDelta().y()
        if delta:
            self._step_text_sizes(1 if delta > 0 else -1)
        event.accept()
        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        line_action = self.local_keys.line_action(self, event)
        if not self.locked:
            window_action = self.local_keys.window_action(self, event)
            if window_action is WindowAction.SIDE_PANEL:
                self.transcript_wanted.emit()
                event.accept()
                return
            if window_action is WindowAction.OPEN:
                self.saved_sentences_wanted.emit()
                event.accept()
                return
            if self._perform_line_key(line_action):
                event.accept()
                return
        if handle_caption_copy_key(
            self,
            event,
            has_selection=self.held.selection is not None,
            copy_selection=lambda: self.held.copy(None),
            copy_line=line_action is LineKey.COPY and not self.locked,
            view=self.view,
            hovered_line=self._hovered_line,
            clicked_line=self._clicked_line,
        ):
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._clicked_line = None
        if self._navigation_key(event):
            return
        super().keyPressEvent(event)

    def _perform_line_key(self, action: LineKey | None) -> bool:
        if action is LineKey.SAVE:
            key = (
                self._hovered_line
                if self._hovered_line is not None
                else self._clicked_line
            )
            if key is None:
                return False
            self.save_line(key)
            self._repaint_line_keys(key)
        elif action is LineKey.SHOW_IN_TRANSCRIPT and self._hovered_line is not None:
            self._show_hovered_line_in_transcript()
        elif action is LineKey.EDIT:
            key = (
                self._hovered_line
                if self._hovered_line is not None
                else self._clicked_line
            )
            if key is None or not self._edit_line(key):
                return False
        elif action is LineKey.LISTEN:
            key = (
                self._hovered_line
                if self._hovered_line is not None
                else self._clicked_line
            )
            if key is None or self.line_speaker is None:
                return False
            line = self._line_by_key(key)
            if line is None:
                return False
            self.line_speaker.listen_line(
                line, self._saved_occurrences, over=self, line_for=self.line_for
            )
        else:
            return False
        return True

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is getattr(self, "scroll_bar", None):
            kind = event.type()
            if isinstance(event, QWheelEvent):
                return self._wheel_zoom(event)
            if isinstance(event, QKeyEvent) and kind == QEvent.Type.KeyPress:
                return self._navigation_key(event)
            if kind == QEvent.Type.Enter:
                self._bar_hovered = True
                self._unhover()
                self._reveal_scroll_bar()
            elif kind == QEvent.Type.Leave:
                self._bar_hovered = False
                self._schedule_bar_idle()
            return super().eventFilter(watched, event)
        if (
            watched is getattr(self, "line_actions", None)
            and event.type() == QEvent.Type.Enter
        ):
            self._unhover_word()
            self._hold()
            self._sync_line_action_labels()
            return False
        if (
            event.type() == QEvent.Type.KeyPress
            and isinstance(event, QKeyEvent)
            and self.held.selection is None
            and self._hovered_line is not None
            and not self.locked
            and self.local_keys.line_action(self, event) is LineKey.COPY
            and copy_focus_is_ours()
            and not (self.card is not None and self.card.pinned)
        ):
            return self.copy_hovered_line()
        return super().eventFilter(watched, event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if self._wheel_zoom(event):
            return
        if not self.locked:
            notches = event.angleDelta().y() / 120
            with spans.span("caption_window.scroll_step"):
                if notches:
                    was_following = self.view.scroll.following
                    self._mouse_anchor = None
                    self.canvas.scroll_by(notches * 48)
                    self._mouse_hold_needs_reentry |= self.view.scroll.following
                    if was_following and not self.view.scroll.following:
                        self._trace_follow("scrolled_back")
                    self._refresh()
            if notches:
                self._reveal_scroll_bar()
        event.accept()
