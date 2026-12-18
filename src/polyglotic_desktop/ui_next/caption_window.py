"""The live caption window and its controls.

The `caption` package describes how the canvas, strip and notices work
together in a standalone window or a column of a joined window.
The window holds caption text. Never log it.
"""

import logging
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QCursor,
    QEnterEvent,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QToolButton,
    QWidget,
)
from shiboken6 import isValid

from polyglotic_desktop.core.learning.vocabulary import Changed
from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.captions import (
    CaptionUpdate,
    Language,
)
from polyglotic_desktop.core.listening.display import (
    DisplayOptions,
    WordLinks,
)
from polyglotic_desktop.core.listening.sources import (
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.core.shared.open_beta import UsageMeter
from polyglotic_desktop.perf import spans, trace
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ui_next import reading_lines, style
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
from polyglotic_desktop.ui_next.caption_notices import notice_text  # noqa: F401 - public caption_window import
from polyglotic_desktop.ui_next.caption_paint import MARK_RADIUS  # noqa: F401 - public caption_window import
from polyglotic_desktop.ui_next.live_pill import LivePill, live_tip
from polyglotic_desktop.ui_next.views import scene_orchestrator as _scene_orchestrator

ACCENT = _caption_canvas.ACCENT
AROUND = _caption_canvas.AROUND
BAND_ALPHA = _caption_canvas.BAND_ALPHA
BAND_HEIGHT = _caption_canvas.BAND_HEIGHT
BAR_CONTRAST = _caption_canvas.BAR_CONTRAST
COVER_FADE_SEC = _scene_orchestrator.COVER_FADE_SEC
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
MARK_THICK = _caption_canvas.MARK_THICK
MARK_TRACK_ALPHA = _caption_canvas.MARK_TRACK_ALPHA
MIN_PANEL = _caption_canvas.MIN_PANEL
SELECTED = _caption_canvas.SELECTED
TEXT = _caption_canvas.TEXT
TEXT_DIM = _caption_canvas.TEXT_DIM
UNTURNED = _caption_canvas.UNTURNED
BarInk = _caption_canvas.BarInk
Canvas = _caption_canvas.Canvas
PAINT_ERROR_LOG_INTERVAL_SEC = _caption_canvas.PAINT_ERROR_LOG_INTERVAL_SEC
Page = _caption_canvas.Page
PanelInsets = _caption_canvas.PanelInsets
_row_key = _caption_canvas._row_key
band_alpha = _caption_canvas.band_alpha
band_bottom_y = _caption_canvas.band_bottom_y
band_height = _caption_canvas.band_height
bar_ink = _caption_canvas.bar_ink
bookmark_reserve = _caption_canvas.bookmark_reserve
copies_exactly = _caption_canvas.copies_exactly
dot_inks = _caption_canvas.dot_inks
draw_panel = _caption_canvas.draw_panel
high_contrast = _caption_canvas.high_contrast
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
from polyglotic_desktop.ui_next.caption import (
    gestures,
    interactions,
    presentation,
    scrolling,
)
from polyglotic_desktop.ui_next.caption.appearance import (
    CORRECTION,  # noqa: F401 - public caption_window import
    caption_style,  # noqa: F401 - public caption_window import
    least_size,
    look_ink,  # noqa: F401 - public caption_window import
    marks_panel,  # noqa: F401 - public caption_window import
    one_layout,  # noqa: F401 - public caption_window import
    restore_minimised,
    toned,  # noqa: F401 - public caption_window import
    unfinished_ink,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.caption.band import Band
from polyglotic_desktop.ui_next.caption.frames import (
    FADE_SEC,  # noqa: F401 - public caption_window import
    Deadline,
    FrameSchedule,
)
from polyglotic_desktop.ui_next.caption.notices import NoticeDisplay
from polyglotic_desktop.ui_next.caption.pointer_state import (
    _Drag,
    _PointerHit,
    _Selecting,
)
from polyglotic_desktop.ui_next.caption.popovers import Popovers
from polyglotic_desktop.ui_next.caption.selection import CaptionSelection, anchor_at
from polyglotic_desktop.ui_next.caption.widgets import (
    ACCENT_TEXT,  # noqa: F401 - public caption_window import
    DESTINATIONS,  # noqa: F401 - public caption_window import
    NOTICE_GAP,  # noqa: F401 - public caption_window import
    SHORT_SOURCE_PX,  # noqa: F401 - public caption_window import
    STRIP,  # noqa: F401 - public caption_window import
    MicButton,  # noqa: F401 - public caption_window import
    SourceTag,  # noqa: F401 - public caption_window import
    _CaptionAction,
    _OverlayScrollBar,
    band_style,
    card_bar_style,  # noqa: F401 - public caption_window import
    fit_glyph,  # noqa: F401 - public caption_window import
    fit_notice,
    notice_style,
    pill_style,
)
from polyglotic_desktop.ui_next.caption.wording import (
    HINTED_LINES,  # noqa: F401 - public caption_window import
    READING_HINT_SEC,  # noqa: F401 - public caption_window import
    StripLabels,
    chip_text,  # noqa: F401 - public caption_window import
    first_locked_text,
    lock_tip,
    locked_text,
    panel_hint,  # noqa: F401 - public caption_window import
    preset_name,  # noqa: F401 - public caption_window import
    reading_hint,  # noqa: F401 - public caption_window import
    word_hint,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.caption_copy import (
    activate_caption_window,
    caption_line_text,
    copy_line_by_key,
    handle_caption_copy_key,
)
from polyglotic_desktop.ui_next.caption_layout import (
    CaptionLayout,
    CaptionStyle,
    Ink,
    LaidLine,
)
from polyglotic_desktop.ui_next.caption_marks import CaptionMarks
from polyglotic_desktop.ui_next.caption_selection import (
    HeldSelection,
    Marked,
    linked_with,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.caption_set_up import CaptionSetUp
from polyglotic_desktop.ui_next.copying import (
    copy_focus_is_ours,
)
from polyglotic_desktop.ui_next.follow_trace import record_window, watch_window
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_action_pill import LineActionPill
from polyglotic_desktop.ui_next.line_actions import (
    LineActionKey,
    LocalKeys,
    SavedOccurrences,
    save_hint,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.line_bookmarks import LineBookmarkController
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.os_words import (
    on_a_mac,
)
from polyglotic_desktop.ui_next.resize_handle import GRIP, PanelResizeCursor
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.settings_popover import (
    KeyState,
    SettingsPopover,
)
from polyglotic_desktop.ui_next.surface_playback import SurfacePlaybackBinder
from polyglotic_desktop.ui_next.system_move import SystemMoveMixin
from polyglotic_desktop.ui_next.unlock_spot import UnlockSpot
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.app_choices import AppChoice
from polyglotic_desktop.ui_next.views.arrivals import (
    FRAME_MS,
    effective,
)
from polyglotic_desktop.ui_next.views.caption_window import (
    CaptionLook,
    LineChoices,
    Notice,
    Notices,
    WindowChoices,
    intro_seconds,
    shows,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,  # noqa: F401 - public caption_window import
    CaptionLines,
    Labels,
    Line,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    LINK_FADE_SEC,  # noqa: F401 - public caption_window import
    SCROLL_BAR_FADE_SEC,  # noqa: F401 - public caption_window import
    SCROLL_BAR_IDLE_SEC,  # noqa: F401 - public caption_window import
    VIEW_GRACE_SEC,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.views.lookup import Learner, WordAt
from polyglotic_desktop.ui_next.views.placement import Edge, Preset, Rect, Size
from polyglotic_desktop.ui_next.views.scroll import Anchor
from polyglotic_desktop.ui_next.views.sentences import (
    SentenceVocabulary,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget

log = logging.getLogger(__name__)

BAND_IN_MS = 80
BAND_OUT_MS = 300
STILL_OVER_MS = 250
"""While the mouse is over a window, how often it checks the mouse is
still there: Windows can lose the leave (after locking and unlocking it).
The idle timers' floor (`perf.budgets.IDLE_TIMER`)."""
POINT_POLL_MS = 100
"""How often a faded window looks whether the mouse is on it."""
POINT_REST = 2
"""Looks in a row the mouse is on a faded window before it comes back
(100-200 ms): resting on it, not passing over."""
LOCKED_SEC = 4.0
"""How long a window says how to unlock it, on locking; then only its
corner says the hotkey, faintly."""
FIRST_LOCKED_SEC = 12.0
"""How long the first lock says at length how to unlock (Linux)."""
COPIED_SEC = 1.5
"""How long the notice line says what was copied."""


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def _trn(text: str, n: int) -> str:
    """A count's text in the language's form for `n` (decision 0034)."""
    return QApplication.translate("CaptionWindow", text, None, n)


def drag_distance() -> int:
    """How far the mouse goes from a press before it's a drag, not a
    click: the platform's own (`QApplication.startDragDistance`)."""
    return gestures.drag_distance()


def say_resized(window: str, drag: _Drag, place: Rect, least: Size) -> None:
    """Log only the edges dragged and the initial, final and minimum sizes."""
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
    (`unlock_spot`): every window unlocks."""
    hide_wanted = Signal()
    stop_wanted = Signal()
    report_wanted = Signal()
    """An alpha tester's "Report a problem"."""
    """Close: stop captioning this app (= untick it)."""
    transcript_wanted = Signal()
    transcript_line_wanted = Signal(object)
    """Open this app's transcript at one caption from the live session."""
    edit_line_wanted = Signal(object)
    """Open the inline editor for one caption from the live session."""
    saved_sentences_wanted = Signal()
    saved_sentence_wanted = Signal(str, str)
    """The Saved toast's "Open in Polyglotic": Words at that sentence
    (the language it was spoken in, its id)."""
    line_saved = Signal()
    geometry_changed = Signal(QRect)
    hidden = Signal()
    all_settings_wanted = Signal()
    """All caption settings...: Settings > Captions in the main window."""
    links_wanted = Signal(bool, tuple)
    """The strip's word links button: on or off, for every window -
    the whole learning view, with the reading lines of this window's
    languages (`readings`)."""
    panel_wanted = Signal(str)
    opacity_wanted = Signal(float)
    """Panel opacity (0 to 1) for this caption window."""
    join_wanted = Signal()
    """Join windows: every caption window into one, a column each."""
    app_wanted = Signal(str)
    """An app's name, from its settings: caption it here instead."""
    second_wanted = Signal(str, str)
    """Its settings' "When they already speak ...": a translation language
    and the language its lines already in it are shown in ("": left as they
    are) - by translation language, so for every window with it."""
    start_like_this_wanted = Signal(bool)
    """Its languages' "Start new windows like this", on or off."""
    lyrics_wanted = Signal(bool)
    """A music player's "Lyrics" switch, on or off: songs mode for every
    music player heard on Detect (decision 0287)."""
    ask_set_up_wanted = Signal(bool)
    """Its languages' "Ask when a window opens", on or off: the set-up
    again on every window that opens, or never."""
    set_up_done = Signal(bool)
    """Its set-up went: Start captions, or its first caption came -
    with "Use as my default" chosen in it, or not."""
    long_lines_wanted = Signal(str)
    """The settings popover's long lines choice (a `LongLines`' value)."""
    upgrade_wanted = Signal()
    """Get Plus on the notice line."""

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
        # app is never active while the learner is in another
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
        for every window, and another window
        names a different one - so its app is heard as Detect."""
        self.music_player = False
        """Its app is a known music player (`CaptionWindows.music_player`):
        its settings offer the Lyrics switch while it hears Detect."""
        # A language heading is useful at the start of a stream and when the
        # detected language changes, but repeating it over every caption is
        # visual noise.  The explicit show-language switch still controls
        # whether it is present at all.
        self.labels = Labels(language_once=True)
        self.local_keys = local_keys or LocalKeys()
        self._bookmarks = saved_occurrences or SavedOccurrences()
        self._saved_occurrences = self._bookmarks.entries
        self._panel_word_count = 0
        self._line_bookmarks = LineBookmarkController(
            self, self._bookmarks, self._bookmarks_changed, caption=True
        )
        self._line_bookmarks.saved.connect(self.line_saved)
        self._line_bookmarks.open_requested.connect(self.saved_sentence_wanted)
        self._unsaved_occurrences: set[tuple[int, str, int]] = set()
        """Durable caption references checked since Learning last changed."""
        self.line_for: Callable[[object], LineRef | None] = lambda _key: None
        self.archive_row_for: Callable[[LineRef], SessionLine | None] = lambda _ref: (
            None
        )
        self._playback = SurfacePlaybackBinder(
            self,
            lines=lambda: self.view.lines,
            saved=self._saved_occurrences,
            line_for=lambda: self.line_for,
            links_active=lambda: self.look.word_links is not WordLinks.OFF,
            apply_words=self._set_karaoke_words,
            changed=self.sync_line_listen,
        )
        self._line_karaoke = self._playback.karaoke
        self.sentence_vocabulary: SentenceVocabulary | None = None
        self.windows = 1  # caption windows there are (for Join windows)
        self.host: JoinedWindow | None = None
        """The joined window it's a column of, or None: a window of its own."""
        self.locked = False
        self.reporting = False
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
        self.listening = False  # speech heard, its caption not here yet
        self.capture_message = ""
        self.speaking = False
        """Speech under way now (the session's listening mark): an arrival
        while it is slides quicker - the next caption is on its way."""
        self.notices = Notices()
        self.hint_reserved = False
        self._areas = areas
        self.keys = keys
        self.learner = learner
        self.card = card
        self._gestures = gestures.Gestures[_Selecting]()
        self._popovers = Popovers(
            self,
            lambda rows: SettingsPopover(self, self.keys, rows),
            lambda: CaptionSetUp(self),
        )
        self.line_choices = LineChoices()
        """Long lines and Video's lines shown, as `main` last said
        (`set_line_choices`)."""
        self.resize_hint: PanelResizeCursor | None = None
        self._seen = -1  # the newest line's key when last following
        self._alpha = 1.0
        self._last_activity = 0.0
        self._intro_until: float | None = None
        """When its first seconds end (`introduce`); None once over."""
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
        """Locked, the mouse resting on its lock shows Unlock there."""
        self._holding = False
        self._hold_timer = QTimer(self, singleShot=True)
        self._hold_timer.timeout.connect(lambda: self.let_in(animate=True))
        self._mouse_anchor: Anchor | None = None
        """The scroll held where the view stood for the mouse."""
        self._mouse_hold_needs_reentry = False
        self.setWindowTitle(_tr("{app} captions").format(app=label.name))

        view = presentation.new_view(self)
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
        """What's selected across its captions, and kept."""
        self._hovered_line: int | None = None
        """The caption block currently hovered."""
        self._clicked_line: int | None = None
        self.save_strip: SaveStripWidget | None = None
        """Slim non-modal Save Strip, created lazily on Save/drag."""

        def motion_reduced() -> bool:
            return reduced_motion()

        self.canvas = Canvas(self, view, motion_reduced=motion_reduced)
        self.frames = FrameSchedule(self.canvas, time.monotonic(), motion_reduced)
        self._selection = CaptionSelection(self.canvas, self.held)
        self._readings = reading_lines.sources(learner) if learner else None
        presentation.initial_layout(self)
        self.marks = CaptionMarks(learner)
        presentation.apply_marks(self.marks, self.look)
        self.canvas.marks = self.marks
        self._band = Band(self)
        self.controls: dict[str, _CaptionAction] = self._band.controls
        self._icon_chip_width: int
        self._band.build(recording_available=recording_available)
        self.band = self._band.widget
        self.tag = self._band.tag
        self.chip = self._band.chip
        self.mic_button = self._band.mic_button
        self.usage_ring = self._band.usage_ring
        self.record_button = self._band.record_button
        self.tips = self._band.tips
        self._band.draw_glyphs()
        self.band.hide()
        self._configure_view()
        self._refresh_popovers()
        self._band.sync_controls()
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
        right-edge hover and fades after idle."""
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
        self._bar_idle_timer = QTimer(self, singleShot=True)
        self._bar_idle_timer.timeout.connect(self._on_bar_idle)
        self._notice_display = NoticeDisplay(
            self, self.notices, lambda: time.monotonic()
        )
        self.notice = self._notice_display.notice
        self.kept_notice = self._notice_display.kept_notice
        self.kept_change = self.kept_notice.change
        self.kept_ok = self.kept_notice.ok
        self._band_in, self._band_out = self._band.timers(BAND_IN_MS, BAND_OUT_MS)
        self._watch = gestures.PointerWatch(
            self, STILL_OVER_MS, POINT_POLL_MS, POINT_REST
        )
        self._still_over = self._watch.still_over
        self._still_over.timeout.connect(self._check_still_over)
        # the fade, the notice and the listening mark: a frame timer while any
        # of them moves, stopped when nothing does; woken when one is due
        self._tick_timer = QTimer(self, interval=FRAME_MS)
        self._tick_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._tick_timer.timeout.connect(self._tick)
        self._wake_timer = QTimer(self, singleShot=True)
        self._wake_timer.timeout.connect(self._wake)
        self._point_timer = self._watch.poll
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
        idle window does: when Reset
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
        here yet, while following
        live."""
        return self.listening and self.view.scroll.following

    def _sources(self) -> tuple[SourceId, ...]:
        return presentation.sources(self)

    def readings(self) -> tuple[str, ...]:
        return presentation.readings(self)

    def _second(self) -> Language | None:
        return presentation.second(self)

    def _options(self) -> DisplayOptions:
        return presentation.options(self.look)

    def _ink(self) -> Ink:
        return presentation.ink(self.look)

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
        if not self._batching_settings:
            #: on a caption the learner said again for the other person
            presentation.configure_view(self, self.labels, _tr("re-spoken"))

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

    def _reveal_scroll_bar(self) -> None:
        scrolling.reveal_scroll_bar(self)

    def _on_bar_idle(self) -> None:
        scrolling.on_bar_idle(self)

    def _on_bar_pressed(self) -> None:
        scrolling.on_bar_pressed(self)

    def _on_bar_released(self) -> None:
        scrolling.on_bar_released(self)

    def _bar_moved(self, value: int) -> None:
        scrolling.bar_moved(self, value)

    def _panel_insets(self) -> PanelInsets:
        return scrolling.window_insets(self)

    def _over_band(self, pos: QPointF) -> bool:
        return self.band.isVisible() and self.band.geometry().contains(pos.toPoint())

    def _canvas_position(self, pos: QPointF) -> QPointF:
        """Map a window event position to the shifted caption canvas."""
        # Keep the sub-pixel position: character boundaries are fractional at
        # several text scales, and QPoint/mapFrom would round before hit-testing.
        return pos - QPointF(self.canvas.pos())

    def _hold(self) -> None:
        scrolling.hold(self)

    def _stop_glide(self) -> None:
        scrolling.stop_glide(self)

    def _view_holding(self) -> bool:
        return scrolling.view_holding(self)

    def let_go(self) -> None:
        scrolling.let_go(self)

    def let_in(self, *, animate: bool = False) -> None:
        scrolling.let_in(self, animate=animate)

    def apply_changed(self, new_caption: bool) -> None:
        """The view's captions changed (`CaptionWindows` applied an update)."""
        with self._atomic_caption_paint():
            if new_caption:
                self._last_activity = time.monotonic()
                self.set_up_heard()
            self._sync_size_languages()
            self._refresh()
            self._note_arrivals()
            self.frames.note_corrections(self.clock())
            self._wake()

    def correction_colour(self, key: int, now: float, row: QColor) -> QColor | None:
        return self.frames.correction_colour(key, now, row, self.look.background)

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
        return self.frames.age_of(key, now)

    def _note_arrivals(self) -> None:
        """Note caption age and let the Canvas place the changed rows."""
        self.frames.note_text(self.clock())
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
        self._band.draw_glyphs()
        self._style_line_actions()
        self._draw_line_action_glyphs()
        self.tag.restyle()
        self._fit_band()
        self._keep_wide_enough()
        self._place_overlays()  # its notice and Back to live, measured again
        self.canvas.update()

    def _engine(self, style: CaptionStyle) -> CaptionLayout:
        return presentation.engine(self, style)

    def reads(self, language: str | None) -> bool:
        return presentation.reads(self.learner, language)

    def dictionary_ready(self) -> None:
        presentation.dictionary_ready(self, self._refresh)

    def set_look(self, look: CaptionLook) -> None:
        if look == self.look:
            return
        previous = self.look
        self.look = look
        presentation.apply_look(self, previous)
        self._refresh_popovers()
        self._popovers.show_links()
        self._configure_view()
        self._refresh()
        self._wake()

    def set_labels(self, labels: Mapping[SourceId, SourceLabel], you: str) -> None:
        """Each source's name and colour. `you`: what the mic is called."""
        own = labels.get(self.source)
        if own is not None and own != self.label:
            self.label = own
            self.setWindowTitle(_tr("{app} captions").format(app=own.name))
        self.labels = presentation.source_labels(self, labels, you, self.labels)
        self._configure_view()
        self._band.sync_controls()  # the title, the tag, "Stop captioning ..."
        self._refresh()

    def _style(self, look: CaptionLook | None = None) -> CaptionStyle:
        return presentation.style(self, look)

    def placed(self) -> list[tuple[Line, LaidLine, QRectF]]:
        """Every caption drawn and where, in the window's coordinates."""
        return self.canvas.placed

    def entry_changed(self, entry_id: EntryId, texts: tuple[str, ...]) -> None:
        presentation.entry_changed(self.canvas, self.marks, entry_id, texts)

    def learning_changed(self, what: str) -> None:
        if what == Changed.SENTENCES.value:
            self._unsaved_occurrences.clear()
            self._line_bookmarks.learning_changed()
        presentation.learning_changed(self, self.marks, what, self._refresh)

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
        self._notice_display.set_capture_message(message)

    def set_listening(self, listening: bool) -> None:
        self._notice_display.set_listening(listening)

    def set_paused(self, paused: bool) -> None:
        self._notice_display.set_paused(paused)

    def set_minutes_used(self, used: bool) -> None:
        self._notice_display.set_minutes_used(used)

    def set_failing(self, failing: bool) -> None:
        self._notice_display.set_failing(failing)

    def set_unstable(self, unstable: bool) -> None:
        self._notice_display.set_unstable(unstable)

    def set_connection(self, notice: Notice | None, retry_in: float | None) -> None:
        self._notice_display.set_connection(notice, retry_in)

    def set_hint(self, text: str | None, key: str = "") -> None:
        self._notice_display.set_hint(text, key)

    def show_notice(self, text: str, seconds: float | None = None) -> None:
        self._notice_display.show_notice(text, seconds)

    def show_notice_in_window(self, text: str, seconds: float) -> bool:
        return self._notice_display.show_notice_in_window(text, seconds)

    def show_kept_notice(self, answer: Callable[[bool], None]) -> None:
        self._notice_display.show_kept_notice(answer)

    def dismiss_kept_notice(self) -> None:
        self._notice_display.dismiss_kept_notice()

    # -- the learner's choices ---------------------------------------------------------

    def heard_language(self) -> Language | None:
        return presentation.heard_language(self)

    def size_languages(self) -> tuple[Language, ...]:
        return presentation.size_languages(self)

    def _sync_size_languages(self) -> None:
        presentation.sync_size_languages(self)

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
        presentation.choose_size(self, index, size)

    def set_text_size(self, size: float) -> None:
        """Resize the original while keeping the window and translation size."""
        with spans.span("caption_window.text_size"):
            self._set_text_sizes(size, self.choices.translation_size)

    def step_text(self, steps: int) -> None:
        presentation.step_text(self, steps)

    def size_readout(self, index: int, fallback: float) -> float:
        return presentation.size_readout(self, index, fallback)

    def set_translation_size(self, size: float) -> None:
        """Resize the translation while keeping the window and caption size."""
        with spans.span("caption_window.translation_size"):
            self._set_text_sizes(self.choices.text_size, size)

    def _set_text_sizes(
        self, caption: float, translation: float, *, zoom_ratio: float | None = None
    ) -> None:
        choices = presentation.text_sizes(self.view, self.choices, caption, translation)
        if choices is None:
            return
        self._wheel_zoom_ratio = zoom_ratio
        self.choices = choices
        presentation.update_layout(self)
        self._sync_translation_size()
        self._refresh()
        self.canvas.repaint()
        self._band.tip_text_size()
        if self.popover is not None and self.popover.isVisible():
            self.popover.refresh()
        self.changed.emit()

    def _step_text_sizes(self, step: int) -> None:
        sizes = presentation.step_sizes(
            self,
            step,
            self._wheel_zoom_ratio,
            holding=self._view_holding(),
            hovered=self._hovered_line,
            request_size=self.language_size_wanted.emit,
        )
        if sizes is None:
            return
        caption, ratio = sizes
        with spans.span("caption_window.text_size"):
            self._set_text_sizes(caption, caption * ratio, zoom_ratio=ratio)

    def match_translation_size(self) -> None:
        """Set the translation size equal to the caption size."""
        self.set_translation_size(self.choices.text_size)

    def step_translation(self, steps: int) -> None:
        presentation.step_translation(self, steps)

    def _sync_translation_size(self) -> None:
        presentation.sync_size_controls(self, self.controls)

    save_preset_language: Callable[[str, str], None] | None = None

    def choose_bar_language(self, field: str, code: str) -> None:
        presentation.choose_bar_language(self, field, code)

    def set_language(self, code: str) -> None:
        """This window's translation language, or ORIGINAL_ONLY for none."""
        choices = presentation.translation_language(self.choices, code)
        if choices is None:
            return
        with spans.span("caption_window.language"):
            self.choices = choices
            self._configure_view()
            self._sync_size_languages()
            self._refresh()
            if not self._batching_settings:
                self.canvas.repaint()
        self._band.sync_controls()
        self.changed.emit()
        self.language_changed.emit()

    def set_spoken_language(self, code: str | None) -> None:
        """The language its app's speech is in (one of SPOKEN_LANGUAGES);
        None: Detect."""
        choices = presentation.spoken_language(self.choices, code)
        if choices is None:
            return
        self.choices = choices
        self._sync_size_languages()
        self._band.sync_controls()
        self.changed.emit()
        self.language_changed.emit()

    def set_second(self, second: str) -> None:
        """Its lines already in its translation language: shown in `second`
        ("": left as they are) - asked of the app, which keeps it by
        language (`second_wanted`)."""
        target = presentation.second_language(self, second)
        if target is not None:
            self.second_wanted.emit(str(target), second)

    def set_show_mic(self, on: bool) -> None:
        if on == self.choices.show_mic:
            return
        self.choices = replace(self.choices, show_mic=on)
        self.view.show_sources(self._sources())
        self._band.sync_controls()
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
        self.introduce()  # shown where it now is
        self.changed.emit()

    def text_px(self) -> float:
        """Its captions' text in pixels at 100 % text size."""
        return float(self.canvas.engine.style.text_px)

    def set_locked(self, locked: bool, at_length: bool = False) -> None:
        """Locked: clicks pass through; no band, no hover, no resizing.
        `at_length`: it says how to unlock at more length (the first lock on
        Linux)."""
        if locked == self.locked:
            return
        self.locked = locked
        if self.isWindow():  # a column passes clicks through with its window
            set_click_through(self, locked)  # re-mapped, never live
        if locked:
            self.close_save_strip()
            self.unsetCursor()
            if self.resize_hint is not None:
                self.resize_hint.hide()
            self.hovered = False
            self._clicked_line = None
            self._watch.leave()
            scrolling.hide_scroll_bar(self)
            self.let_in()
            self._watch.stop()
            interactions.let_go_of_word(self)
            self._show_band(False)
            self.go_live()
            if at_length:
                self.show_notice(first_locked_text(self.unlock_keys), FIRST_LOCKED_SEC)
            else:
                self.show_notice(locked_text(self.unlock_keys), LOCKED_SEC)
        self.unlock_spot.watch(locked and self.isVisible())
        self._popovers.show_set_up()  # not over a locked window: clicks pass through it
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
        scrolling.go_live(self)

    def _follow_live(self) -> None:
        scrolling.follow_live(self)

    def go_to_oldest(self) -> None:
        scrolling.go_to_oldest(self)

    def _navigation_key(self, event: QKeyEvent) -> bool:
        return scrolling.navigation_key(self, event, on_a_mac=on_a_mac)

    def set_live_keys(self, keys: str) -> None:
        scrolling.set_live_keys(self, keys)

    # -- in a joined window -------------------------------------------------------------

    def set_host(self, host: "JoinedWindow | None", *, notify: bool = True) -> None:
        """A column of `host` - a child widget, with no window of its own -
        or a window of its own again, at its own place, in its own mode. Not
        shown: the caller shows it. Its captions, scroll-back and layouts
        are the same either way."""
        if host is self.host:
            return
        self.close_save_strip()
        self.leave_study()
        self.close_settings()
        interactions.let_go_of_word(self)
        self._popovers.changing_host()
        self._show_band(False)
        self.hovered = False
        self.let_in()
        self.close_side_panel()
        self._reparent(host, WINDOW_FLAGS if host is None else Qt.WindowType.Widget)
        self.host = host
        if host is None:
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

    @property
    def strip_labels(self) -> StripLabels:
        return self._band.strip_labels

    def _strip_button(self, name: str) -> QToolButton:
        return self._band.button(name)

    @property
    def buttons(self) -> dict[str, QToolButton]:
        return self._band.buttons

    def _strip_buttons(self) -> Iterator[tuple[str, QToolButton]]:
        return self._band.strip_buttons()

    def _host_controls_width(self) -> int:
        return self.host.controls_width(self) if self.host is not None else 0

    def _build_line_actions(self) -> None:
        invoke = {
            LineActionKey.SAVE: self._save_hovered_line,
            LineActionKey.LISTEN: self._listen_hovered_line,
            LineActionKey.COPY: self.copy_hovered_line,
            LineActionKey.EDIT: self._edit_hovered_line,
        }
        box = self.line_actions = LineActionPill(
            self,
            lambda key: invoke[key](),
            edit=True,
            overlay=True,
            margin=LINE_ACTION_MARGIN,
        )
        box.setAccessibleName(_tr("Caption actions"))
        self.line_save_button = box.buttons[LineActionKey.SAVE]
        self.line_listen_button = box.buttons[LineActionKey.LISTEN]
        self.line_copy_button = box.buttons[LineActionKey.COPY]
        self.line_edit_button = box.buttons[LineActionKey.EDIT]
        self.line_listen_button.setEnabled(self.line_speaker is not None)
        self.line_edit_button.setEnabled(self.learner is not None)
        for button in box.buttons.values():
            self.tips.watch(button, near=True)
        self._style_line_actions()
        self._draw_line_action_glyphs()
        box.installEventFilter(self)

    def _style_line_actions(self) -> None:
        interactions.style_line_actions(self)

    def _bookmarks_changed(self) -> None:
        interactions.bookmarks_changed(self)

    def _count_side_panel(self) -> None:
        interactions.count_side_panel(self)

    def set_panel_word_count(self, count: int) -> None:
        interactions.set_panel_word_count(self, count)

    def _draw_line_action_glyphs(self) -> None:
        interactions.draw_line_action_glyphs(self)

    def _on_transcript_triggered(self) -> None:
        self.transcript_wanted.emit()
        self._sync_side_panel_button()

    def set_side_panel_open(self, shown: bool) -> None:
        super().set_side_panel_open(shown)
        self._sync_side_panel_button()

    def _sync_side_panel_button(self) -> None:
        label = _tr("Hide side panel") if self._side_panel_open else _tr("Side panel")
        interactions.sync_side_panel_button(self, label)

    def sync_line_shortcuts(self) -> None:
        interactions.sync_line_shortcuts(self)

    @property
    def line_speaker(self) -> LineSpeaker | None:
        return self._playback.speaker

    @line_speaker.setter
    def line_speaker(self, speaker: LineSpeaker | None) -> None:
        self._playback.bind_speaker(speaker)

    def _set_karaoke_words(self, words: dict[int, list[Words]]) -> None:
        interactions.set_karaoke_words(self, words)

    def sync_line_listen(self) -> None:
        interactions.sync_line_listen(self)

    def _line_save_glyph(self) -> Glyph:
        return interactions.line_save_glyph(self)

    @property
    def popover(self) -> SettingsPopover | None:
        return self._popovers.popover

    @property
    def bar_controls(self) -> SettingsPopover | None:
        return self._popovers.bar_controls

    @property
    def languages(self) -> SettingsPopover | None:
        return self._popovers.languages

    @property
    def set_up(self) -> CaptionSetUp | None:
        return self._popovers.set_up

    def _refresh_popovers(self) -> None:
        self._popovers.refresh()

    def set_reporting(self, on: bool) -> None:
        self._popovers.set_reporting(on)

    def _fit_band(self) -> None:
        self._band.fit()

    def _strip_buttons_width(self) -> int:
        return self._band.buttons_width()

    @property
    def settings_open(self) -> bool:
        return self._popovers.settings_open

    @property
    def keyboard_bar_open(self) -> bool:
        return self._popovers.keyboard_bar_open

    def toggle_settings(self, *, keyboard: bool = False) -> None:
        self._popovers.toggle_settings(keyboard=keyboard)

    def open_bar_controls(self) -> None:
        self._popovers.open_bar_controls()

    def _on_label(self, event: QMouseEvent) -> bool:
        return self._band.on_label(event)

    def pick_app(self) -> None:
        self._popovers.pick_app()

    def close_settings(self) -> None:
        self._popovers.close_settings()

    def reset_popover(self) -> None:
        self._popovers.reset_popover()

    def toggle_languages(self, *, keyboard: bool = False) -> None:
        self._popovers.toggle_languages(keyboard=keyboard)

    def mic_offered(self) -> bool:
        """Its bar offers the own-speech switch (every window but a mic-only one)."""
        return self.mic is not None and not presentation.mine_only(self)

    def set_usage(self, meter: UsageMeter | None) -> None:
        self._popovers.set_usage(meter)

    def set_mic_level(self, level: float | None) -> None:
        self._popovers.set_mic_level(level)

    def set_line_choices(self, choices: LineChoices) -> None:
        self._popovers.set_line_choices(choices)

    def band_bottom(self) -> int:
        return self._band.band_bottom()

    def ask_set_up(self) -> None:
        self._popovers.ask_set_up()

    def set_up_heard(self) -> None:
        self._popovers.set_up_heard()

    def finish_set_up(self) -> None:
        self._popovers.finish_set_up()

    def set_start_like_this(self, on: bool) -> None:
        self._popovers.set_start_like_this(on)

    def set_lyrics(self, on: bool) -> None:
        self._popovers.set_lyrics(on)

    @property
    def offers_lyrics(self) -> bool:
        return self._popovers.offers_lyrics

    def set_asks_set_up(self, on: bool) -> None:
        self._popovers.set_asks_set_up(on)

    def _refresh_line_layout(self) -> None:
        presentation.update_layout(self)
        self._refresh()

    def _show_band(self, shown: bool) -> None:
        self._band.show(shown)

    def _band_left(self) -> None:
        self._band.leave()

    def showEvent(self, event: QShowEvent) -> None:
        self._wake()  # faded when it was hidden: it looks for the mouse again
        self.unlock_spot.watch(self.locked)
        if self.set_up is not None:  # over it once it's on the screen
            QTimer.singleShot(0, self, self._popovers.show_set_up)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if (
            not CAPTION_TASKBAR
            and event.type() is QEvent.Type.WindowStateChange
            and self.isMinimized()
        ):
            # Windows minimised it ("show desktop", another app): it has no
            # taskbar button to come back from, so it's back at once
            log.info("caption window %d minimised by Windows: restored", self.index)
            QTimer.singleShot(0, self, restore_minimised(self))

    def closeEvent(self, event: QCloseEvent) -> None:
        self.close_save_strip()
        self._playback.stop()
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self.close_save_strip()
        self.hidden.emit()
        self.canvas.finish_glide()
        self.let_in()
        self._watch.stop()
        self._watch.leave()
        self.unlock_spot.watch(False)
        self.close_settings()  # hidden (Ctrl+Alt+H) or closed: so is its popover
        if self.set_up is not None:  # asked again when it shows
            self.set_up.hide()
        interactions.let_go_of_word(self)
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
        (its layout needed 394 px of 300). A drag already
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
        return self._band.strip_least()

    # -- keeping it in step -------------------------------------------------------------

    def _refresh(self) -> None:
        """After the view changed: Back to live, a repaint."""
        if self._batching_settings:
            return
        pill_was_visible = self.pill.isVisible()
        lines = self.view.lines
        self.frames.retain_links(lines)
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
        scrolling.sync_bar(self)
        self.canvas.update()
        if pill_was_visible != self.pill.isVisible():
            self._trace_follow("pill_shown" if self.pill.isVisible() else "pill_hidden")

    def _trace_follow(self, action: str) -> None:
        record_window(self, action)

    def _place_overlays(self) -> None:
        scrolling.place_bar(self)
        caption = self.caption_rect()
        if self.pill.isVisible():
            scrolling.fit_live_pill(self)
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
            self._notice_display.place_kept_notice()
        if (strip := interactions.visible_save_strip(self)) is not None:
            strip.raise_()

    def _notice_place(self) -> QPoint:
        return self._notice_display.place()

    def _band_gap(self) -> tuple[int, int]:
        return self._notice_display.band_gap()

    def sync_notice_foot(self) -> None:
        self._notice_display.sync_notice_foot()

    def hint_showing(self) -> bool:
        return self._notice_display.hint_showing()

    def notice_foot(self) -> float:
        return self._notice_display.notice_foot()

    def _notice_link(self, href: str) -> None:
        self._notice_display.link(href)

    def _wake(self) -> None:
        self.frames.wake(self._tick_timer, self._wake_timer, time.monotonic())

    def link_fades(self, line: Line) -> dict[tuple[int, int], float] | None:
        return self.frames.link_fades(line, self.look, self.clock(), self._wake)

    def _tick(self) -> None:
        now = time.monotonic()
        deadline = Deadline(now)
        moving = self.frames.tick(self.clock(), deadline)
        if self.mark_showing:
            self._last_activity = now  # speech heard: not quiet
            if not reduced_motion():
                moving = True  # the bar sweeps; still, it needs no frames
                if self.canvas.mark_rect is not None:
                    self.canvas.update(self.canvas.mark_rect)
        moving = moving or scrolling.step_bar_fade(self, self.clock())
        self._notice_display.show(now)
        fade_after = self.look.fade_after
        line = self._notice_display.line()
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
        alpha = self.frames.opacity(now, self._alpha, target)
        if alpha != self._alpha:
            self._alpha = alpha
            if self.host is not None:
                self.host.follow_alpha()  # it fades when every column would
            elif not self.in_study:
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
        if faded:
            self._watch.watch_faded()
        deadline.include(self._notice_display.next_change(now))
        if not awake:
            if fade_after and self._alpha > 0.0:
                deadline.include(self._last_activity + fade_after)
            deadline.include(intro)
        delay = deadline.delay_ms()
        if delay is not None:
            self._wake_timer.start(delay)

    @property
    def pointed(self) -> bool:
        return self._watch.pointed

    def _look_for_pointer(self) -> None:
        """Faded - or shown because the mouse rests on it - whether the
        mouse is on it now: Windows passes the mouse through a faded window,
        so it hears nothing of it. Resting `POINT_REST` looks brings it
        back; leaving lets it fade again."""
        if self.locked or not self.isVisible():
            self._watch.stop()
            return
        on = self.window().geometry().contains(self.pointer())
        if self._watch.observe(on):
            self._wake()
        if not self.pointed and self._alpha >= 1.0:
            self._point_timer.stop()

    # -- events -------------------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        self.canvas.setGeometry(self.caption_rect())
        if strip := interactions.visible_save_strip(self):
            strip.resized_content.emit()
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
        self._watch.last = event.globalPosition().toPoint()
        self.came_over()
        pos = event.position()
        hit = self._pointer_hit(pos)
        self._hover(pos, hit)
        scrolling.update_bar_edge_hover(self, pos)
        if self.hovered or self.host is not None:
            scrolling.hold_on_words(self, hit.character is not None)

    def came_over(self) -> None:
        """The mouse came over it: its band shows after BAND_IN_MS (new
        captions wait only on its words: `_hold_on_words`). Also from a
        mouse move while not hovered - Windows
        can lose the mouse's arrival: after locking and unlocking it, Qt
        heard no enter again until the app restarted -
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
        if (
            self._gestures.state is not gestures.Motion.IDLE
            or self._pressed()
            or QApplication.mouseButtons()
            or QWidget.mouseGrabber()
        ):
            return
        at = self.pointer()
        local = self.mapFromGlobal(at)
        target = self._watch.probe(
            at,
            self.caption_rect().contains(local),
            self,
            self.scroll_bar,
            self.line_actions,
        )
        if target is gestures.Hover.LEFT:
            self.leaveEvent(None)
        elif target is gestures.Hover.BAR:
            interactions.unhover(self)
            self.unsetCursor()
        elif target is gestures.Hover.ACTIONS:
            interactions.unhover_word(self)
            self._hold()
        elif target is gestures.Hover.CONTENT:
            self._track_passive_pointer(QPointF(local))

    def leaveEvent(self, event: object) -> None:
        self._watch.leave()
        if not self._pressed():
            self.unsetCursor()
        if self.resize_hint is not None:
            self.resize_hint.hide()
        scrolling.schedule_bar_idle(self)
        self.let_go()  # a column's too: only its own words held it
        self._band_in.stop()
        if self._drag is None and self.host is None:
            self._band_out.start()
        if self._selecting is None:
            interactions.unhover(self)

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
        return gestures.pointer_hit(
            self._canvas_position(pos),
            self._divider(pos),
            self._edges(pos),
            self._over_band(pos),
            self.canvas.hit,
        )

    @property
    def _selecting(self) -> _Selecting | None:
        return self._gestures.anchor

    @property
    def _drag(self) -> _Drag | None:
        """SystemMove reads and finishes the native drag through this property."""
        return self._gestures.drag

    @_drag.setter
    def _drag(self, drag: _Drag | None) -> None:
        self._gestures.drag_window(drag)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton and not self.locked:
            if interactions.on_held(self, event.position()):  # copies what's selected
                self.held.copy(event.globalPosition().toPoint())
                return
            self.held.clear()
            line = self._line_at(event.position())
            if line is not None:  # its two copies
                menu = self.line_menu(line)
                menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                # not `exec`: a press never waits in a menu's own event loop
                menu.popup(event.globalPosition().toPoint())
            return
        if event.button() != Qt.MouseButton.LeftButton or self.locked:
            return
        self._press_left(event)

    def _press_left(self, event: QMouseEvent, hit: _PointerHit | None = None) -> None:
        if self.save_strip is not None and isValid(self.save_strip):
            self.close_save_strip()
        activate_caption_window(self)
        self.held.clear()  # a click elsewhere, or a drag of its own
        pos = event.position()
        hit = self._pointer_hit(pos) if hit is None else hit
        clicked = interactions.hoverable_line_at(self, hit)
        self._clicked_line = clicked.key if clicked is not None else None
        self._set_hovered_line(None)
        if hit.divider is not None and self.host is not None:
            self.host.press_divider(hit.divider, event.globalPosition())
            return
        if hit.character is not None:
            anchor = anchor_at(hit.character, interactions.marked(self, hit.character))
            if anchor is not None:
                self._gestures.press(pos, anchor)
                self._hold()  # pressed on its words: they stay put
                interactions.unhover(self)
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
        if self.locked:
            return
        self._watch.last = event.globalPosition().toPoint()
        if not event.buttons() & Qt.MouseButton.LeftButton and self._pressed():
            # macOS can lose the release. Finish before the next pointer move.
            move = self.__dict__.get("_native_system_move")
            if move is None or not move.finish_if_released():
                self.mouseReleaseEvent(event)
            return
        if not self.hovered and self._drag is None:  # its arrival lost
            if self.host is None:
                self.came_over()
            elif not self.host.dragging:
                self.host.came_over()
        if self._pressed() and (self.hovered or self.host is not None):
            scrolling.hold_on_words(self, False)
        if self._selecting is not None:
            pos = event.position()
            selecting = self._gestures.extend(pos, drag_distance())
            if (
                selecting is not None
                and self.learner is not None
                and self._selection.extend(selecting, self._canvas_position(pos))
            ):
                self.setCursor(Qt.CursorShape.IBeamCursor)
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
            scrolling.hold_on_words(self, hit.character is not None)
        scrolling.update_bar_edge_hover(self, pos)
        self._hover(pos, hit)
        if self.resize_hint is not None and not self.locked:
            self.resize_hint.follow(pos, hit.edges)

    def _pressed(self) -> bool:
        """A press of its own under way: a drag (resizing or moving), a
        selection, or its joined window's drag."""
        return self._gestures.pressed(self.host is not None and self.host.dragging)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Select the whole word. Repeating the first press would look it up twice."""
        if event.button() != Qt.MouseButton.LeftButton or self.locked:
            self.mousePressEvent(event)
            return
        hit = self._pointer_hit(event.position())
        word = interactions.marked(self, hit.character)
        if word is None:
            self._press_left(event, hit)
            return
        activate_caption_window(self)
        self._gestures.end_selection()
        self._selection.hold_word(word)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._watch.last = event.globalPosition().toPoint()
        selecting = self._gestures.end_selection()
        if selecting is not None:
            if isinstance(selecting, gestures.RangeSelect):
                if selecting.across:
                    self.setCursor(Qt.CursorShape.PointingHandCursor)
                bounds = self._selection.finish(
                    selecting, can_save=self.learner is not None
                )
                if bounds:
                    self.open_save_strip(
                        char_selection=bounds, at=event.globalPosition().toPoint()
                    )
            elif selecting.anchor.lookup:
                gestures.pin(self, self.card, self.word_at(selecting.anchor.word))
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
                self.pick_app()  # the strip's label: which app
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
            interactions.unhover(self)
            if self.hovered and self.host is None and not self._band_out.isActive():
                self._band_out.start()

    def _divider(self, pos: QPointF) -> int | None:
        """A column: the joined window's divider at `pos`, if any."""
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

    def _set_hovered_line(self, key: int | None) -> None:
        interactions.set_hovered_line(self, key)

    def _place_line_actions(self) -> None:
        interactions.place_line_actions(self)

    def _line_actions_rect(self, line: Line, found: QRectF) -> QRect:
        return interactions.line_actions_rect(self, line, found)

    def paint_saved_marks(
        self,
        painter: QPainter,
        placed: Sequence[tuple[Line, LaidLine, QRectF]],
        is_saved: Callable[[Line], bool],
    ) -> None:
        interactions.paint_saved_marks(self, painter, placed, is_saved)

    def paint_hover_time(
        self,
        painter: QPainter,
        placed: Sequence[tuple[Line, LaidLine, QRectF]],
        ink: Ink,
    ) -> tuple[QRectF | None, str]:
        return interactions.paint_hover_time(self, painter, placed, ink)

    def _sync_line_actions(self) -> None:
        interactions.sync_line_actions(self)

    def _hover(self, pos: QPointF, hit: _PointerHit | None = None) -> None:
        if not self.locked:
            interactions.hover(self, pos, hit)

    def follow_card(self) -> None:
        Marked.follow_card(self.card, self, self.word_at)

    # -- copying ------------------------------------------------------

    def _line_at(self, pos: QPointF) -> Line | None:
        return interactions.line_at(self, pos)

    def _finished_lines(self) -> list[Line]:
        return interactions.finished_lines(self)

    def copy_text(self, lines: Sequence[Line]) -> str:
        return interactions.copy_text(self, lines, respoken=_tr("re-spoken"))

    def copy_all(self) -> None:
        interactions.copy_all(self)

    def copy_line(self, key: int) -> None:
        copy_line_by_key(self, self.view, key)

    def copy_line_with_translation(self, key: int) -> None:
        interactions.copy_line_with_translation(self, key)

    def copy_line_with_heading(self, key: int) -> None:
        interactions.copy_line_with_heading(self, key)

    def line_menu(self, line: Line) -> QMenu:
        return interactions.line_menu(
            self,
            line,
            copy=_tr("Copy"),
            translated=_tr("Copy with translation"),
            headed=_tr("Copy with time and language"),
        )

    def copy_caption_text(self, line: Line) -> str:
        return caption_line_text(self.view, line)

    def copy_hovered_line(self) -> bool:
        return copy_line_by_key(self, self.view, self._hovered_line)

    def _edit_hovered_line(self) -> None:
        interactions.edit_hovered_line(self)

    def _edit_line(self, key: int) -> bool:
        return interactions.edit_line(self, key)

    def _listen_hovered_line(self) -> None:
        interactions.listen_hovered_line(self)

    def save_line(self, key: int, *, at: QPoint | None = None) -> bool:
        return interactions.save_line(self, key, at=at)

    def undo_unsave(self) -> bool:
        return self._line_bookmarks.undo()

    def _saved_line(self, key: int) -> bool:
        return interactions.saved_line(self, key)

    def open_save_strip(
        self,
        key: int | None = None,
        *,
        char_selection: tuple[int, int, int, int] | None = None,
        at: QPoint | None = None,
    ) -> "SaveStripWidget | None":
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            open_caption_window_strip,
        )

        return open_caption_window_strip(
            self, line_key=key, char_selection=char_selection, at=at
        )

    def close_save_strip(self) -> None:
        interactions.close_save_strip(self)

    def _save_hovered_line(self) -> None:
        interactions.save_hovered_line(self)

    def sentence_save_state(self, key: int) -> bool | None:
        return interactions.sentence_save_state(self, key)

    def toggle_sentence_save(self, key: int) -> bool:
        return self.save_line(key)

    def _copy_notice(self, count: int) -> None:
        text = (
            _tr("Nothing to copy yet")
            if not count
            else _trn("Copied %Ln caption(s)", count)
        )
        self.show_notice_in_window(text, COPIED_SEC)

    # -- the lookup ---------------------------------------------------------------------

    def _marked_at(self, pos: QPointF) -> Marked | None:
        return interactions.marked_at(self, pos)

    def word_at(self, marked: Marked) -> WordAt | None:
        return interactions.word_at(self, marked)

    # -- selecting ---------------------------------

    @property
    def say_it(self) -> SelectionReading | None:
        return self._playback.reader

    def use_say_it(self, reading: SelectionReading | None) -> None:
        self._playback.bind_reader(reading)

    def _held_changed(self) -> None:
        interactions.held_changed(self)

    def _speaker(self, line: Line) -> str:
        """Who said `line`, as its label names them: "You", or its app."""
        if line.by_you:
            return self.labels.you.name
        found = self.labels.sources.get(line.source)
        return found.name if found is not None else ""

    def _wheel_zoom(self, event: QWheelEvent) -> bool:
        return gestures.wheel_zoom(event, self._step_text_sizes, meta=on_a_mac())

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
        if (strip := interactions.visible_save_strip(self)) is not None and (
            event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter)
            or (
                bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                and event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Right)
            )
        ):
            strip.keyPressEvent(event)
            if event.isAccepted():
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
            interactions.repaint_line_keys(self, key)
        elif action is LineKey.SHOW_IN_TRANSCRIPT and self._hovered_line is not None:
            interactions.show_hovered_line_in_transcript(self)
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
            line = interactions.line_by_key(self, key)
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
                self._watch.target = gestures.Hover.BAR
                interactions.unhover(self)
                self._reveal_scroll_bar()
            elif kind == QEvent.Type.Leave:
                if self._watch.target is gestures.Hover.BAR:
                    self._watch.target = gestures.Hover.CONTENT
                scrolling.schedule_bar_idle(self)
            return super().eventFilter(watched, event)
        if (
            watched is getattr(self, "line_actions", None)
            and event.type() == QEvent.Type.Enter
        ):
            self._watch.target = gestures.Hover.ACTIONS
            interactions.unhover_word(self)
            self._hold()
            self._draw_line_action_glyphs()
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
