"""The live caption window and its controls.

The `caption` package describes how the canvas, strip and notices work
together in a standalone window or a column of a joined window.
The window holds caption text. Never log it.
"""

import logging
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QContextMenuEvent,
    QEnterEvent,
    QHideEvent,
    QKeyEvent,
    QMouseEvent,
    QResizeEvent,
    QShowEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QMenu, QToolButton

from polyglotic_desktop.core.listening.captions import CaptionUpdate, Language
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.core.shared.open_beta import UsageMeter
from polyglotic_desktop.os_words import on_a_mac
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption import (
    canvas as _caption_canvas,
)
from polyglotic_desktop.ui_next.caption import (
    gestures,
    presentation,
    window_init,
)
from polyglotic_desktop.ui_next.caption.appearance import (
    CORRECTION,  # noqa: F401 - public caption_window import
    caption_style,  # noqa: F401 - public caption_window import
    least_size,  # noqa: F401 - public caption_window import
    look_ink,  # noqa: F401 - public caption_window import
    marks_panel,  # noqa: F401 - public caption_window import
    one_layout,  # noqa: F401 - public caption_window import
    restore_minimised,  # noqa: F401 - public caption_window import
    toned,  # noqa: F401 - public caption_window import
    unfinished_ink,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.caption.frames import FADE_SEC  # noqa: F401 - public caption_window import
from polyglotic_desktop.ui_next.caption.pointer_state import (
    _Drag,
    _PointerHit,
    _Selecting,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.caption.popovers import Popovers
from polyglotic_desktop.ui_next.caption.widgets import (
    ACCENT_TEXT,  # noqa: F401 - public caption_window import
    DESTINATIONS,  # noqa: F401 - public caption_window import
    NOTICE_GAP,  # noqa: F401 - public caption_window import
    SHORT_SOURCE_PX,  # noqa: F401 - public caption_window import
    STRIP,  # noqa: F401 - public caption_window import
    MicButton,  # noqa: F401 - public caption_window import
    SourceTag,  # noqa: F401 - public caption_window import
    _CaptionAction,  # noqa: F401 - public caption_window import
    _OverlayScrollBar,  # noqa: F401 - public caption_window import
    band_style,  # noqa: F401 - public caption_window import
    card_bar_style,  # noqa: F401 - public caption_window import
    fit_glyph,  # noqa: F401 - public caption_window import
    fit_notice,  # noqa: F401 - public caption_window import
    notice_style,  # noqa: F401 - public caption_window import
    pill_style,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.caption.window_init import CaptionHost
from polyglotic_desktop.ui_next.caption.wording import (
    HINTED_LINES,  # noqa: F401 - public caption_window import
    READING_HINT_SEC,  # noqa: F401 - public caption_window import
    StripLabels,
    chip_text,  # noqa: F401 - public caption_window import
    first_locked_text,  # noqa: F401 - public caption_window import
    lock_tip,
    locked_text,  # noqa: F401 - public caption_window import
    panel_hint,  # noqa: F401 - public caption_window import
    preset_name,  # noqa: F401 - public caption_window import
    reading_hint,  # noqa: F401 - public caption_window import
    word_hint,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.caption_copy import caption_line_text, copy_line_by_key
from polyglotic_desktop.ui_next.caption_set_up import CaptionSetUp
from polyglotic_desktop.ui_next.follow_trace import record_window
from polyglotic_desktop.ui_next.kit.above_all import (
    CAPTION_WINDOW_FLAGS as WINDOW_FLAGS,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.kit.above_all import (
    ScreenWorkArea,  # noqa: F401
    screen_work_areas,  # noqa: F401
    to_rect,  # noqa: F401
    work_areas,
)
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.line_actions import (
    LocalKeys,
    SavedOccurrences,
    save_hint,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.line_bookmarks import LineBookmarkController
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_layout import (
    LaidLine,
)
from polyglotic_desktop.ui_next.render.caption_notices import (
    notice_text,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.render.caption_paint import (
    MARK_RADIUS,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.render.caption_selection import (
    Marked,
    linked_with,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.render.live_pill import (
    LivePill,  # noqa: F401 - public caption_window import
    live_tip,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.settings_popover import KeyState, SettingsPopover
from polyglotic_desktop.ui_next.views import scene_orchestrator as _scene_orchestrator
from polyglotic_desktop.ui_next.views.arrivals import effective
from polyglotic_desktop.ui_next.views.caption_window import (
    CaptionLook,
    LineChoices,
    Notice,
    WindowChoices,
)
from polyglotic_desktop.ui_next.views.captions import (
    CAPTION_TEXT_SIZES,  # noqa: F401 - public caption_window import
    Line,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    LINK_FADE_SEC,  # noqa: F401 - public caption_window import
    SCROLL_BAR_FADE_SEC,  # noqa: F401 - public caption_window import
    SCROLL_BAR_IDLE_SEC,  # noqa: F401 - public caption_window import
    VIEW_GRACE_SEC,  # noqa: F401 - public caption_window import
)
from polyglotic_desktop.ui_next.views.lookup import Learner, WordAt
from polyglotic_desktop.ui_next.views.placement import Preset, Rect, Size
from polyglotic_desktop.ui_next.views.scroll import Anchor

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.joined_window import JoinedWindow
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.views.word_actions import WordActions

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

log = logging.getLogger(__name__)

BAND_IN_MS = 80
BAND_OUT_MS = 300
STILL_OVER_MS = 250
POINT_POLL_MS = 100
POINT_REST = 2
LOCKED_SEC = 4.0
FIRST_LOCKED_SEC = 12.0
COPIED_SEC = 1.5


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def drag_distance() -> int:
    """How far the mouse goes from a press before it's a drag, not a click."""
    return gestures.drag_distance()


def say_resized(window: str, drag: _Drag, place: Rect, least: Size) -> None:
    """Log only the edges dragged and the initial, final and minimum sizes."""
    s = drag.start
    same = " - unchanged" if (s.width, s.height) == (place.width, place.height) else ""
    log.info(
        "%s resized at %s: %d x %d to %d x %d (least %d x %d)%s",
        window,
        drag.edges.name,
        s.width,
        s.height,
        place.width,
        place.height,
        least.width,
        least.height,
        same,
    )


class CaptionWindow(CaptionHost):
    """One app's caption window; session settings come from `CaptionWindows`."""

    word_actions: "WordActions | None" = None
    save_preset_language: Callable[[str, str], None] | None = None

    changed = Signal()
    language_size_wanted = Signal(str, float)
    size_languages_changed = Signal()
    language_changed = Signal()
    mic_changed = Signal()
    lock_wanted = Signal()
    unlock_wanted = Signal()
    hide_wanted = Signal()
    stop_wanted = Signal()
    report_wanted = Signal()
    transcript_wanted = Signal()
    transcript_line_wanted = Signal(object)
    edit_line_wanted = Signal(object)
    saved_sentences_wanted = Signal()
    saved_sentence_wanted = Signal(str, str)
    line_saved = Signal()
    geometry_changed = Signal(QRect)
    hidden = Signal()
    all_settings_wanted = Signal()
    links_wanted = Signal(bool, tuple)
    panel_wanted = Signal(str)
    opacity_wanted = Signal(float)
    on_top_wanted = Signal(bool)
    join_wanted = Signal()
    app_wanted = Signal(str)
    second_wanted = Signal(str, str)
    start_like_this_wanted = Signal(bool)
    lyrics_wanted = Signal(bool)
    ask_set_up_wanted = Signal(bool)
    set_up_done = Signal(bool)
    long_lines_wanted = Signal(str)
    upgrade_wanted = Signal()

    _mouse_anchor = canvas_host.HoldAttr[Anchor | None]("anchor")
    _mouse_hold_needs_reentry = canvas_host.HoldAttr[bool]("needs_reentry")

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
        super().__init__()
        window_init.init_window(
            self,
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
            recording_available=recording_available,
            saved_occurrences=saved_occurrences,
            local_keys=local_keys,
            make_bookmarks=lambda bookmarks, changed: LineBookmarkController(
                self, bookmarks, changed, caption=True
            ),
            make_popovers=lambda: Popovers(
                self,
                lambda rows: SettingsPopover(self, self.keys, rows),
                lambda: CaptionSetUp(self),
            ),
            motion_reduced=lambda: reduced_motion(),
            monotonic=lambda: time.monotonic(),
            perf_counter=time.perf_counter,
            say_resized=say_resized,
            copied_sec=COPIED_SEC,
            band_in_ms=BAND_IN_MS,
            band_out_ms=BAND_OUT_MS,
            still_over_ms=STILL_OVER_MS,
            point_poll_ms=POINT_POLL_MS,
            point_rest=POINT_REST,
        )

    @property
    def alpha(self) -> float:
        return self._settings.alpha

    def introduce(self) -> None:
        self._layout.introduce(now=time.monotonic())

    @contextmanager
    def batch_settings(self) -> Iterator[None]:
        outer = self._settings.batching
        self._settings.batching = True
        try:
            yield
        finally:
            self._settings.batching = outer
            if not outer:
                self._configure_view()
                self._refresh()

    def _configure_view(self) -> None:
        if not self._settings.batching:
            #: on a caption the learner said again for the other person
            presentation.configure_view(self, self.labels, _tr("re-spoken"))

    @contextmanager
    def _atomic_caption_paint(self) -> Iterator[None]:
        was_enabled = self.canvas.updatesEnabled()
        if was_enabled:
            self.canvas.setUpdatesEnabled(False)
        try:
            yield
        finally:
            if was_enabled:
                self.canvas.setUpdatesEnabled(True)

    def receive(self, update: CaptionUpdate) -> bool:
        return self._settings.receive(update)

    def _into_view(self, update: CaptionUpdate) -> bool:
        return self._settings.into_view(update)

    def _stop_glide(self) -> None:
        self.canvas.finish_glide()

    def apply_changed(self, new_caption: bool) -> None:
        self._settings.apply_changed(new_caption, now=time.monotonic())

    def correction_colour(self, key: int, now: float, row: QColor) -> QColor | None:
        return self.frames.correction_colour(key, now, row, self.look.background)

    @property
    def sliding(self) -> bool:
        return (
            effective(self.look.arrival, reduced_motion()).slides
            and self.view.scroll.following
            and not self.always_shown
        )

    def age_of(self, key: int, now: float) -> float | None:
        return self.frames.age_of(key, now)

    def _note_arrivals(self) -> None:
        self.frames.note_text(self.clock())
        self.canvas.note_arrivals()

    @property
    def arriving(self) -> bool:
        return self.canvas.arriving

    @property
    def bar(self) -> BarInk:
        return bar_ink(self.look.background)

    def restyle(self) -> None:
        self._settings.restyle()

    def reads(self, language: str | None) -> bool:
        return presentation.reads(self.learner, language)

    def dictionary_ready(self) -> None:
        self._presentation.dictionary_ready(self._refresh)

    def set_look(self, look: CaptionLook) -> None:
        self._settings.set_look(look)

    def _apply_view(self, previous: CaptionLook | None = None) -> None:
        self._configure_view()
        restyled = presentation.apply_look(self, previous or self.look)
        self._refresh(place=not restyled)
        self._wake()

    def set_labels(self, labels: Mapping[SourceId, SourceLabel], you: str) -> None:
        self._settings.set_labels(labels, you)

    def placed(self) -> list[tuple[Line, LaidLine, QRectF]]:
        return self.canvas.placed

    def entry_changed(self, entry_id: EntryId, texts: tuple[str, ...]) -> None:
        presentation.entry_changed(self.canvas, self.marks, entry_id, texts)

    def learning_changed(self, what: str) -> None:
        self._settings.learning_changed(what)

    def set_second_languages(self, seconds: Mapping[Language, Language]) -> None:
        self.second_languages = dict(seconds)
        self._configure_view()
        presentation.sync_size_languages(self)
        self._refresh()
        self._popovers.refresh()

    def set_spoken_fallback(self, fallback: bool) -> None:
        if fallback != self.spoken_fallback:
            self.spoken_fallback = fallback
            self._popovers.refresh()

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

    def set_language_sizes(self, sizes: Mapping[Language, float]) -> None:
        self._settings.set_language_sizes(sizes)

    def choose_size(self, index: int, size: float) -> None:
        presentation.choose_size(self, index, size)

    def set_text_size(self, size: float) -> None:
        with spans.span("caption_window.text_size"):
            self._settings.set_text_sizes(size, self.choices.translation_size)

    def step_text(self, steps: int) -> None:
        presentation.step_text(self, steps)

    def size_readout(self, index: int, fallback: float) -> float:
        return presentation.size_readout(self, index, fallback)

    def set_translation_size(self, size: float) -> None:
        with spans.span("caption_window.translation_size"):
            self._settings.set_text_sizes(self.choices.text_size, size)

    def match_translation_size(self) -> None:
        self.set_translation_size(self.choices.text_size)

    def set_language(self, code: str) -> None:
        self._settings.set_language(code)

    def set_spoken_language(self, code: str | None) -> None:
        self._settings.set_spoken_language(code)

    def set_second(self, second: str) -> None:
        target = presentation.second_language(self, second)
        if target is not None:
            self.second_wanted.emit(str(target), second)

    def set_show_mic(self, on: bool) -> None:
        self._settings.set_show_mic(on)

    def set_preset(self, preset: Preset) -> None:
        self._settings.set_preset(preset)

    def reset_position(self) -> None:
        self._settings.reset_position()

    def text_px(self) -> float:
        return float(self.canvas.engine.style.text_px)

    def set_locked(self, locked: bool, at_length: bool = False) -> None:
        self._settings.set_locked(
            locked, at_length, first_locked_sec=FIRST_LOCKED_SEC, locked_sec=LOCKED_SEC
        )

    def set_unlock_keys(self, keys: str) -> None:
        if keys != self.unlock_keys:
            self.unlock_keys = keys
            self.controls["lock"].setToolTip(lock_tip(keys))
            self.canvas.update()

    def set_live_keys(self, keys: str) -> None:
        self._scroll.set_live_keys(keys)

    def set_record_keys(self, keys: str) -> None:
        self.record_button.set_shortcut(keys)

    def set_host(self, host: "JoinedWindow | None", *, notify: bool = True) -> None:
        self._settings.set_host(host, notify=notify)

    def _host_controls_width(self) -> int:
        return self.host.controls_width(self) if self.host is not None else 0

    def host_changed(self) -> None:
        self._interactions.count_side_panel()
        self._fit_band()
        self._refresh()
        self._wake()

    def inner_sides(self) -> tuple[bool, bool]:
        host = self.host
        if host is None or self not in host.columns:
            return False, False
        index = host.columns.index(self)
        return index > 0, index < len(host.columns) - 1

    def show_band(self, shown: bool) -> None:
        self._show_band(shown)

    def set_hovered(self, hovered: bool) -> None:
        hovered = hovered and not self.locked
        if not hovered:
            self.let_go()
        if hovered != self.hovered:
            self.hovered = hovered
            self.canvas.update()
            self._wake()

    @property
    def strip_labels(self) -> StripLabels:
        return self._band.strip_labels

    @property
    def buttons(self) -> dict[str, QToolButton]:
        return self._band.buttons

    def _panel_button_label(self) -> str:
        return _tr("Hide side panel") if self._side_panel_open else _tr("Side panel")

    def _on_transcript_triggered(self) -> None:
        self.transcript_wanted.emit()
        self._interactions.sync_side_panel_button(self._panel_button_label())

    def set_side_panel_open(self, shown: bool) -> None:
        super().set_side_panel_open(shown)
        self._settings.after_side_panel_toggle()

    def sync_line_shortcuts(self) -> None:
        self._interactions.sync_line_shortcuts(self._panel_button_label())

    @property
    def line_speaker(self) -> LineSpeaker | None:
        return self._playback.speaker

    @line_speaker.setter
    def line_speaker(self, speaker: LineSpeaker | None) -> None:
        self._playback.bind_speaker(speaker)

    def sync_line_listen(self) -> None:
        self._interactions.sync_line_listen()

    def _line_save_glyph(self) -> Glyph:
        return self._interactions.line_save_glyph()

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

    def set_reporting(self, on: bool) -> None:
        self._popovers.set_reporting(on)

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

    def close_settings(self) -> None:
        self._popovers.close_settings()

    def reset_popover(self) -> None:
        self._popovers.reset_popover()

    def toggle_languages(self, *, keyboard: bool = False) -> None:
        self._popovers.toggle_languages(keyboard=keyboard)

    def mic_offered(self) -> bool:
        return self.mic is not None and not presentation.mine_only(self)

    def set_usage(self, meter: UsageMeter | None) -> None:
        self._popovers.set_usage(meter)

    def set_line_choices(self, choices: LineChoices) -> None:
        self._popovers.set_line_choices(choices)

    def band_bottom(self) -> int:
        return self._band.band_bottom()

    def ask_set_up(self) -> None:
        self._popovers.ask_set_up()

    def finish_set_up(self) -> None:
        self._popovers.finish_set_up()

    def set_lyrics(self, on: bool) -> None:
        self._popovers.set_lyrics(on)

    @property
    def offers_lyrics(self) -> bool:
        return self._popovers.offers_lyrics

    def set_asks_set_up(self, on: bool) -> None:
        self._popovers.set_asks_set_up(on)

    def showEvent(self, event: QShowEvent) -> None:
        self._layout.show_window()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if hasattr(self, "_layout"):
            self._layout.handle_change_event(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._layout.prepare_close()
        super().closeEvent(event)

    def hideEvent(self, event: QHideEvent) -> None:
        self._pointer.clear_right_press()
        self._layout.hide_window()

    def _set_place(self, rect: Rect) -> None:
        if self.host is None:
            super()._set_place(self._layout.wide_enough(rect))

    def _minimum(self) -> Size:
        return self._layout.minimum_size(MIN_PANEL)

    def strip_least(self) -> int:
        return self._band.strip_least()

    def _refresh(self, *, place: bool = True) -> None:
        self._layout.refresh(place=place)

    def _trace_follow(self, action: str) -> None:
        record_window(self, action)

    def notice_foot(self) -> float:
        return self._notice_display.notice_foot()

    def _wake(self) -> None:
        if not self._closing:
            self.frames.wake(
                self._layout.tick_timer, self._layout.wake_timer, time.monotonic()
            )

    def link_fades(self, line: Line) -> dict[tuple[int, int], float] | None:
        return self.frames.link_fades(
            line, self.local_view.look, self.clock(), self._wake
        )

    def _tick(self) -> None:
        self._layout.tick(now=time.monotonic(), reduced=reduced_motion())

    def resizeEvent(self, event: QResizeEvent) -> None:
        self._pointer.resize_window(event)

    def moveEvent(self, event: object) -> None:
        self._pointer.move_window()

    def enterEvent(self, event: QEnterEvent) -> None:
        self._pointer.enter_window(event)

    def came_over(self) -> None:
        self._pointer.came_over()

    def leaveEvent(self, event: object) -> None:
        self._pointer.leave_window()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._pointer.mouse_press(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._pointer.mouse_move(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        self._pointer.mouse_double_click(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._pointer.mouse_release(event)

    @property
    def hovered_line(self) -> int | None:
        return self._pointer.hovered_line

    def hasSelectedText(self) -> bool:
        return bool(self.held.text())

    def _hover(self, pos: QPointF, hit: _PointerHit | None = None) -> None:
        if not self.locked:
            self._interactions.hover(pos, hit)

    def follow_card(self) -> None:
        Marked.follow_card(self.card, self, self.word_at)

    def _finished_lines(self) -> list[Line]:
        return self._interactions.finished_lines()

    def copy_text(self, lines: Sequence[Line]) -> str:
        return self._interactions.copy_text(lines, respoken=_tr("re-spoken"))

    def copy_all(self) -> None:
        self._interactions.copy_all()

    def copy_line(self, key: int) -> None:
        copy_line_by_key(self, self.view, key)

    def line_menu(self, line: Line) -> QMenu:
        return self._interactions.line_menu(
            line,
            copy=_tr("Copy"),
            translated=_tr("Copy with translation"),
            headed=_tr("Copy with time and language"),
        )

    def copy_caption_text(self, line: Line) -> str:
        return caption_line_text(self.view, line)

    def copy_hovered_line(self) -> bool:
        return copy_line_by_key(self, self.view, self._pointer.hovered_line)

    def save_line(self, key: int, *, at: QPoint | None = None) -> bool:
        return self._interactions.save_line(key, at=at)

    def _saved_line(self, key: int) -> bool:
        return self._interactions.saved_line(key)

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
        self._interactions.close_save_strip()

    def sentence_save_state(self, key: int) -> bool | None:
        return self._interactions.sentence_save_state(key)

    def toggle_sentence_save(self, key: int) -> bool:
        return self.save_line(key)

    def _marked_at(self, pos: QPointF) -> Marked | None:
        return self._interactions.marked_at(pos)

    def word_at(self, marked: Marked) -> WordAt | None:
        return self._interactions.word_at(marked)

    @property
    def say_it(self) -> SelectionReading | None:
        return self._playback.reader

    def use_say_it(self, reading: SelectionReading | None) -> None:
        self._playback.bind_reader(reading)

    def _speaker(self, line: Line) -> str:
        found = self.labels.you if line.by_you else self.labels.sources.get(line.source)
        return found.name if found is not None else ""

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        if not self._keys_controller.context_menu(event):
            super().contextMenuEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._keys_controller.key_press(event):
            super().keyPressEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        handled = self._keys_controller.event_filter(watched, event)
        return handled if handled is not None else super().eventFilter(watched, event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._keys_controller.wheel_event(event, meta=on_a_mac())
