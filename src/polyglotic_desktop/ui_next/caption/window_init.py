"""Construction helpers for `CaptionWindow` state, canvas, and chrome."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.ui_next.caption import gestures, presentation
from polyglotic_desktop.ui_next.caption.band import Band
from polyglotic_desktop.ui_next.caption.canvas import LINE_ACTION_MARGIN, Canvas
from polyglotic_desktop.ui_next.caption.frames import FrameSchedule
from polyglotic_desktop.ui_next.caption.interactions import InteractionsController
from polyglotic_desktop.ui_next.caption.mark_feedback import MarkFeedback
from polyglotic_desktop.ui_next.caption.notices import NoticeDisplay
from polyglotic_desktop.ui_next.caption.pointer_state import _Selecting
from polyglotic_desktop.ui_next.caption.popovers import Popovers
from polyglotic_desktop.ui_next.caption.presentation import PresentationController
from polyglotic_desktop.ui_next.caption.scrolling import ScrollController
from polyglotic_desktop.ui_next.caption.selection import CaptionSelection
from polyglotic_desktop.ui_next.caption.view_menu import LocalView
from polyglotic_desktop.ui_next.caption.widgets import _OverlayScrollBar, pill_style
from polyglotic_desktop.ui_next.caption.window_keys import KeysController
from polyglotic_desktop.ui_next.caption.window_layout import LayoutController
from polyglotic_desktop.ui_next.caption.window_pointer import PointerController
from polyglotic_desktop.ui_next.caption.window_settings import SettingsController
from polyglotic_desktop.ui_next.caption_copy import copy_line_by_key
from polyglotic_desktop.ui_next.follow_trace import watch_window
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import (
    PASSIVE_TOOL_FLAGS,
    CaptionTopLevel,
    to_qrect,
)
from polyglotic_desktop.ui_next.kit.line_action_pill import LineActionPill
from polyglotic_desktop.ui_next.kit.line_actions import (
    LineActionKey,
    LocalKeys,
    SavedOccurrences,
)
from polyglotic_desktop.ui_next.line_bookmarks import LineBookmarkController
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks
from polyglotic_desktop.ui_next.render.caption_selection import HeldSelection
from polyglotic_desktop.ui_next.render.live_pill import LivePill, live_tip
from polyglotic_desktop.ui_next.settings_popover import KeyState
from polyglotic_desktop.ui_next.surface_playback import SurfacePlaybackBinder
from polyglotic_desktop.ui_next.system_move import SystemMoveMixin
from polyglotic_desktop.ui_next.unlock_spot import UnlockSpot
from polyglotic_desktop.ui_next.views.caption_window import (
    CaptionLook,
    LineChoices,
    Notices,
    WindowChoices,
    shows,
)
from polyglotic_desktop.ui_next.views.captions import Labels
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.placement import Rect

if TYPE_CHECKING:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QPushButton, QToolButton, QWidget

    from polyglotic_desktop.core.listening.caption_model import Words
    from polyglotic_desktop.core.listening.captions import Language
    from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
    from polyglotic_desktop.ports.history import LineRef, SessionLine
    from polyglotic_desktop.ui_next import canvas_host
    from polyglotic_desktop.ui_next.audio_clips import RecordButton
    from polyglotic_desktop.ui_next.caption.canvas import PanelInsets
    from polyglotic_desktop.ui_next.caption.pointer_state import _Drag
    from polyglotic_desktop.ui_next.caption.widgets import (
        MicButton,
        SourceTag,
        _CaptionAction,
    )
    from polyglotic_desktop.ui_next.caption_window import CaptionWindow
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.kit.resize_handle import PanelResizeCursor
    from polyglotic_desktop.ui_next.line_karaoke import CanvasLineKaraoke
    from polyglotic_desktop.ui_next.strip_tips import (
        KeptNoticeBar,
        NoticeLabel,
        StripTips,
    )
    from polyglotic_desktop.ui_next.usage import UsageRing
    from polyglotic_desktop.ui_next.views.app_choices import AppChoice
    from polyglotic_desktop.ui_next.views.captions import CaptionLines
    from polyglotic_desktop.ui_next.views.placement import Size
    from polyglotic_desktop.ui_next.views.sentences import (
        SavedLines,
        SentenceVocabulary,
    )
    from polyglotic_desktop.ui_next.views.word_actions import WordActions


class CaptionHost(SystemMoveMixin, CaptionTopLevel):
    """Runtime-empty typed base so `ui_next/caption/` never imports its facade."""

    if TYPE_CHECKING:
        key: str
        source: SourceId
        index: int
        choices: WindowChoices
        language_sizes: dict[Language, float] | None
        label: SourceLabel
        look: CaptionLook
        local_view: LocalView
        mic: SourceId | None
        second_languages: Mapping[Language, Language]
        spoken_fallback: bool
        music_player: bool
        labels: Labels
        _timestamp_mode: str
        _session_started_at: datetime
        _elapsed_timer: QTimer | None
        local_keys: LocalKeys
        _bookmarks: SavedOccurrences
        _saved_occurrences: SavedLines
        _line_bookmarks: LineBookmarkController
        _unsaved_occurrences: set[tuple[int, str, int]]
        line_for: Callable[[object], LineRef | None]
        archive_row_for: Callable[[LineRef], SessionLine | None]
        _playback: SurfacePlaybackBinder
        _line_karaoke: CanvasLineKaraoke
        sentence_vocabulary: SentenceVocabulary | None
        windows: int
        host: JoinedWindow | None
        locked: bool
        reporting: bool
        unlock_keys: str
        app_choices: Callable[[], list[AppChoice]]
        recent_spoken: Callable[[], tuple[str, ...]]
        hovered: bool
        band_shown: bool
        always_shown: bool
        clock: Callable[[], float]
        listening: bool
        capture_message: str
        speaking: bool
        notices: Notices
        hint_reserved: bool
        _areas: Callable[[], list[Rect]]
        keys: KeyState | None
        learner: Learner | None
        card: LookupCard | None
        word_actions: WordActions | None
        _gestures: gestures.Gestures[_Selecting]
        _popovers: Popovers
        line_choices: LineChoices
        resize_hint: PanelResizeCursor | None
        pointer: Callable[[], QPoint]
        unlock_spot: UnlockSpot
        _closing: bool
        _hold_timer: QTimer
        held: HeldSelection
        canvas: Canvas
        _mark_feedback: MarkFeedback
        frames: FrameSchedule
        _selection: CaptionSelection
        _presentation: PresentationController
        _pointer: PointerController
        _layout: LayoutController
        _settings: SettingsController
        _scroll: ScrollController
        _keys_controller: KeysController
        _interactions: InteractionsController
        marks: CaptionMarks
        _band: Band
        controls: dict[str, _CaptionAction]
        _icon_chip_width: int
        band: QWidget
        tag: SourceTag
        chip: QToolButton
        mic_button: MicButton
        usage_ring: UsageRing
        record_button: RecordButton
        tips: StripTips
        pill: LivePill
        scroll_bar: _OverlayScrollBar
        _bar_idle_timer: QTimer
        _notice_display: NoticeDisplay
        notice: NoticeLabel
        kept_notice: KeptNoticeBar
        kept_change: QPushButton
        kept_ok: QPushButton
        _band_in: QTimer
        _band_out: QTimer
        _watch: gestures.PointerWatch
        _still_over: QTimer
        line_actions: LineActionPill
        line_save_button: QToolButton
        line_listen_button: QToolButton
        line_copy_button: QToolButton
        line_edit_button: QToolButton
        _side_panel_open: bool
        __dict__: dict[str, Any]

    # Shared delegating properties and methods inherited by CaptionWindow.
    @property
    def view(self) -> CaptionLines:
        return self.canvas.view

    @property
    def mark_showing(self) -> bool:
        return self.listening and self.view.scroll.following

    def _sources(self) -> tuple[SourceId, ...]:
        return presentation.sources(self)

    def readings(self) -> tuple[str, ...]:
        return presentation.readings(self)

    def _second(self) -> Language | None:
        return presentation.second(self)

    @property
    def _hover_hold(self) -> canvas_host.HoverHoldController:
        return self._scroll.hover_hold

    def _reveal_scroll_bar(self) -> None:
        self._scroll.reveal_scroll_bar()

    def _on_bar_idle(self) -> None:
        self._scroll.on_bar_idle()

    def _on_bar_pressed(self) -> None:
        self._scroll.on_bar_pressed()

    def _on_bar_released(self) -> None:
        self._scroll.on_bar_released()

    def _bar_moved(self, value: int) -> None:
        self._scroll.bar_moved(value)

    def _panel_insets(self) -> PanelInsets:
        return self._scroll.window_insets()

    def _over_band(self, pos: QPointF) -> bool:
        return self.band.isVisible() and self.band.geometry().contains(pos.toPoint())

    def _canvas_position(self, pos: QPointF) -> QPointF:
        return pos - QPointF(self.canvas.pos())

    def _hold(self) -> None:
        self._hover_hold.hold()

    def _view_holding(self) -> bool:
        return self._hover_hold.active

    def let_go(self) -> None:
        self._hover_hold.let_go()

    def let_in(self, *, animate: bool = False) -> None:
        self._hover_hold.let_in(animate=animate)

    def heard_language(self) -> Language | None:
        return presentation.heard_language(self)

    def size_languages(self) -> tuple[Language, ...]:
        return presentation.size_languages(self)

    def go_live(self) -> None:
        self._scroll.go_live()

    def _follow_live(self) -> None:
        self._scroll.follow_live()

    def go_to_oldest(self) -> None:
        self._scroll.go_to_oldest()

    def _set_karaoke_words(self, words: dict[int, list[Words]]) -> None:
        self._interactions.set_karaoke_words(words)

    def _fit_band(self) -> None:
        self._band.fit()

    def _show_band(self, shown: bool) -> None:
        self._band.show(shown)

    def _band_left(self) -> None:
        self._band.leave()

    @property
    def pointed(self) -> bool:
        return self._watch.pointed

    def _caption_place(self) -> Rect:
        return self._place()

    @property
    def _selecting(self) -> _Selecting | None:
        return self._gestures.anchor

    @property
    def _drag(self) -> _Drag | None:
        return self._gestures.drag

    @_drag.setter
    def _drag(self, drag: _Drag | None) -> None:
        self._gestures.drag_window(drag)

    def _pressed(self) -> bool:
        return self._gestures.pressed(self.host is not None and self.host.dragging)

    def _set_hovered_line(self, key: int | None) -> None:
        self._interactions.set_hovered_line(key)


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def init_window(
    window: CaptionWindow,
    *,
    key: str,
    source: SourceId,
    choices: WindowChoices,
    label: SourceLabel,
    look: CaptionLook | None,
    index: int,
    mic: SourceId | None,
    areas: Callable[[], list[Rect]],
    keys: KeyState | None,
    learner: Learner | None,
    card: LookupCard | None,
    recording_available: bool,
    saved_occurrences: SavedOccurrences | None,
    local_keys: LocalKeys | None,
    make_bookmarks: Callable[
        [SavedOccurrences, Callable[[], None]], LineBookmarkController
    ],
    make_popovers: Callable[[], Popovers],
    motion_reduced: Callable[[], bool],
    monotonic: Callable[[], float],
    perf_counter: Callable[[], float],
    say_resized: Callable[[str, _Drag, Rect, Size], None] | None = None,
    copied_sec: float = 1.5,
    band_in_ms: int,
    band_out_ms: int,
    still_over_ms: int,
    point_poll_ms: int,
    point_rest: int,
) -> None:
    """Populate a newly constructed `CaptionWindow` and build its chrome."""
    window._pointer = PointerController(window, say_resized=say_resized)
    window._layout = LayoutController(
        window,
        reduced_motion=motion_reduced,
        shows_fn=shows,
        monotonic=monotonic,
    )
    window._settings = SettingsController(window)
    window._scroll = ScrollController(window)
    window._keys_controller = KeysController(window, copied_sec=copied_sec)
    window._interactions = InteractionsController(window)
    _init_state(
        window,
        key=key,
        source=source,
        choices=choices,
        label=label,
        look=look,
        index=index,
        mic=mic,
        areas=areas,
        keys=keys,
        learner=learner,
        card=card,
        saved_occurrences=saved_occurrences,
        local_keys=local_keys,
        make_bookmarks=make_bookmarks,
        make_popovers=make_popovers,
        perf_counter=perf_counter,
    )
    _init_canvas_and_band(
        window,
        keys=keys,
        learner=learner,
        recording_available=recording_available,
        motion_reduced=motion_reduced,
        monotonic=monotonic,
    )
    _init_overlays_and_timers(
        window,
        monotonic=monotonic,
        band_in_ms=band_in_ms,
        band_out_ms=band_out_ms,
        still_over_ms=still_over_ms,
        point_poll_ms=point_poll_ms,
        point_rest=point_rest,
    )


def _init_state(
    window: CaptionWindow,
    *,
    key: str,
    source: SourceId,
    choices: WindowChoices,
    label: SourceLabel,
    look: CaptionLook | None,
    index: int,
    mic: SourceId | None,
    areas: Callable[[], list[Rect]],
    keys: KeyState | None,
    learner: Learner | None,
    card: LookupCard | None,
    saved_occurrences: SavedOccurrences | None,
    local_keys: LocalKeys | None,
    make_bookmarks: Callable[
        [SavedOccurrences, Callable[[], None]], LineBookmarkController
    ],
    make_popovers: Callable[[], Popovers],
    perf_counter: Callable[[], float],
) -> None:
    window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    # on a Mac a tool window hides while the app isn't active - and the
    # app is never active while the learner is in another
    window.setAttribute(Qt.WidgetAttribute.WA_MacAlwaysShowToolWindow)
    window.setObjectName(f"caption_window.{index}")
    window.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    window.setFont(style.ui_font())  # its own words, painted or not
    window.setMouseTracking(True)
    window.key, window.source, window.index = key, source, index
    watch_window(window)
    window.choices = choices
    window.language_sizes = None
    window.label = label
    window.look = look or CaptionLook()
    window.local_view = LocalView(window, window.look, caption=True)
    window.local_view.changed.connect(window._apply_view)
    window.mic = mic
    window.second_languages = {}
    window.spoken_fallback = False
    window.music_player = False
    window.labels = Labels(language_once=True)
    window._timestamp_mode = "local"
    window._session_started_at = datetime.now(UTC)
    window._elapsed_timer = None
    window.local_keys = local_keys or LocalKeys()
    window._bookmarks = saved_occurrences or SavedOccurrences()
    window._saved_occurrences = window._bookmarks.entries
    window._line_bookmarks = make_bookmarks(
        window._bookmarks,
        lambda: window._interactions.bookmarks_changed(),
    )
    window._line_bookmarks.saved.connect(window.line_saved)
    window._line_bookmarks.open_requested.connect(window.saved_sentence_wanted)
    window._unsaved_occurrences = set()
    window.line_for = lambda _key: None
    window.archive_row_for = lambda _ref: None
    window._playback = SurfacePlaybackBinder(
        window,
        lines=lambda: window.view.lines,
        saved=window._saved_occurrences,
        line_for=lambda: window.line_for,
        links_active=lambda: window.local_view.look.word_links is not WordLinks.OFF,
        apply_words=window._set_karaoke_words,
        changed=window.sync_line_listen,
    )
    window._line_karaoke = window._playback.karaoke
    window.sentence_vocabulary, window.windows, window.host = None, 1, None
    window.locked, window.reporting, window.unlock_keys = False, False, "Ctrl+Alt+L"
    window.app_choices, window.recent_spoken = list, tuple
    window.hovered, window.band_shown, window.always_shown = False, False, False
    window.clock, window.listening, window.capture_message = perf_counter, False, ""
    window.speaking, window.notices, window.hint_reserved = False, Notices(), False
    window._areas, window.keys, window.learner, window.card = areas, keys, learner, card
    window._gestures, window._popovers = (
        gestures.Gestures[_Selecting](),
        make_popovers(),
    )
    window.line_choices, window.resize_hint = LineChoices(), None


def _init_canvas_and_band(
    window: CaptionWindow,
    *,
    keys: KeyState | None,
    learner: Learner | None,
    recording_available: bool,
    motion_reduced: Callable[[], bool],
    monotonic: Callable[[], float],
) -> None:
    view = presentation.new_view(window)
    window.held = HeldSelection(
        window,
        lambda: window.view.lines,
        keys,
        lambda: (
            window.card is not None
            and window.card.pinned
            and not window.card.selection.empty
        ),
        lambda: window._interactions.held_changed(),
    )
    window.canvas = Canvas(window, view, motion_reduced=motion_reduced)
    window._mark_feedback = MarkFeedback(
        window,
        canvas=window.canvas,
        clock=lambda: window.clock(),
        reduced_motion=motion_reduced,
        background=lambda: window.look.background,
        on_undo=lambda: (
            window.word_actions.undo() if window.word_actions is not None else False
        ),
    )
    window.frames = FrameSchedule(window.canvas, monotonic(), motion_reduced)
    window._selection = CaptionSelection(window.canvas, window.held)
    window._presentation = PresentationController(window, learner)
    window._presentation.initial_layout()
    window.marks = CaptionMarks(learner)
    presentation.apply_marks(window.marks, window.local_view.display)
    window.canvas.marks = window.marks
    window._band = Band(window)
    window.controls = window._band.controls
    window._band.build(recording_available=recording_available)
    window.band = window._band.widget
    window.tag = window._band.tag
    window.chip = window._band.chip
    window.mic_button = window._band.mic_button
    window.usage_ring = window._band.usage_ring
    window.record_button = window._band.record_button
    window.tips = window._band.tips
    window._band.draw_glyphs()
    window.band.hide()
    window._configure_view()
    window._popovers.refresh()
    window._band.sync_controls()
    build_line_actions(window)


def _init_overlays_and_timers(
    window: CaptionWindow,
    *,
    monotonic: Callable[[], float],
    band_in_ms: int,
    band_out_ms: int,
    still_over_ms: int,
    point_poll_ms: int,
    point_rest: int,
) -> None:
    window.pointer = QCursor.pos
    window.unlock_spot = UnlockSpot(
        window,
        window._layout.lock_spot,
        lambda: window.pointer(),
        window.unlock_wanted.emit,
        pill_style,
        PASSIVE_TOOL_FLAGS,
    )
    window._closing = False
    window._hold_timer = QTimer(window, singleShot=True)
    window._hold_timer.timeout.connect(lambda: window.let_in(animate=True))
    window._scroll.bind_hover_hold()
    window.setWindowTitle(_tr("{app} captions").format(app=window.label.name))
    window.pill = LivePill(window)
    window.pill.setObjectName("caption_window.back_to_live")
    window.pill.setCursor(Qt.CursorShape.PointingHandCursor)
    window.pill.setStyleSheet(pill_style())
    window.pill.clicked.connect(window.go_live)
    window.pill.setToolTip(live_tip(""))
    window.pill.hide()
    window.scroll_bar = _OverlayScrollBar(window.bar, window)
    window.scroll_bar.setObjectName("caption_window.scrollbar")
    window.scroll_bar.setCursor(Qt.CursorShape.ArrowCursor)
    window.scroll_bar.set_ink(window.bar, transparent_panel=window.look.opacity < 0.25)
    window.scroll_bar.valueChanged.connect(window._bar_moved)
    window.scroll_bar.sliderPressed.connect(window._on_bar_pressed)
    window.scroll_bar.sliderReleased.connect(window._on_bar_released)
    window.scroll_bar.installEventFilter(window)
    window.scroll_bar.set_opacity(0.0)
    window.scroll_bar.hide()
    window._bar_idle_timer = QTimer(window, singleShot=True)
    window._bar_idle_timer.timeout.connect(window._on_bar_idle)
    window._notice_display = NoticeDisplay(window, window.notices, monotonic)
    window.notice = window._notice_display.notice
    window.kept_notice = window._notice_display.kept_notice
    window.kept_change = window.kept_notice.change
    window.kept_ok = window.kept_notice.ok
    window._band_in, window._band_out = window._band.timers(band_in_ms, band_out_ms)
    window._watch = gestures.PointerWatch(
        window, still_over_ms, point_poll_ms, point_rest
    )
    window._still_over = window._watch.still_over
    window._still_over.timeout.connect(window._pointer.check_still_over)
    window._layout.bind_timers(window._watch.poll)
    window.setGeometry(to_qrect(window._layout.start_place()))
    window._configure_view()
    window._refresh()
    window.introduce()


def build_line_actions(window: CaptionWindow) -> None:
    """Create the floating hover action pill attached to caption rows."""
    invoke = {
        LineActionKey.SAVE: lambda: window._interactions.save_hovered_line(),
        LineActionKey.LISTEN: lambda: window._interactions.listen_hovered_line(),
        LineActionKey.COPY: lambda: copy_line_by_key(
            window, window.view, window._pointer.hovered_line
        ),
        LineActionKey.EDIT: lambda: window._interactions.edit_hovered_line(),
    }
    box = window.line_actions = LineActionPill(
        window,
        lambda key: invoke[key](),
        edit=True,
        overlay=True,
        margin=LINE_ACTION_MARGIN,
    )
    box.setAccessibleName(_tr("Caption actions"))
    window.line_save_button = box.buttons[LineActionKey.SAVE]
    window.line_listen_button = box.buttons[LineActionKey.LISTEN]
    window.line_copy_button = box.buttons[LineActionKey.COPY]
    window.line_edit_button = box.buttons[LineActionKey.EDIT]
    window.line_listen_button.setEnabled(window.line_speaker is not None)
    window.line_edit_button.setEnabled(window.learner is not None)
    for button in box.buttons.values():
        window.tips.watch(button, near=True)
    window._interactions.style_line_actions()
    window._interactions.draw_line_action_glyphs()
    box.installEventFilter(window)
