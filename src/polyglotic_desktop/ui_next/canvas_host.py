"""Shared canvas-hosting primitives for caption and transcript surfaces."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import copy
from typing import Any, cast, overload

from PySide6.QtCore import (
    QAbstractAnimation,
    QBasicTimer,
    QEasingCurve,
    QObject,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import QColor, QGuiApplication, QKeyEvent, QWheelEvent
from PySide6.QtWidgets import QScrollBar, QWidget

from polyglotic_desktop.core.listening.caption_model import Words
from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.perf import spans
from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.render import caption_selection as _sel
from polyglotic_desktop.ui_next.render.caption_layout import Ink, LaidLine, painted_row
from polyglotic_desktop.ui_next.render.caption_marks import CaptionMarks
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.card_window_defaults import VIEW_GRACE_SEC
from polyglotic_desktop.ui_next.views.karaoke import karaoke_fill
from polyglotic_desktop.ui_next.views.lookup import Learner, WordAt
from polyglotic_desktop.ui_next.views.panels import link_text_colours
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.scroll import Anchor, Scroll
from polyglotic_desktop.ui_next.views.sentences import line_sentence


class HoldAttr[T]:
    """Descriptor forwarding legacy hover-hold attributes onto ``_hover_hold``."""

    def __init__(self, name: str) -> None:
        self._name = name

    @overload
    def __get__(self, obj: None, cls: type[Any] | None = None) -> HoldAttr[T]: ...

    @overload
    def __get__(self, obj: Any, cls: type[Any] | None = None) -> T: ...

    def __get__(self, obj: Any, cls: type[Any] | None = None) -> T | HoldAttr[T]:
        if obj is None:
            return self
        return cast("T", getattr(obj._hover_hold, self._name))

    def __set__(self, obj: Any, value: T) -> None:
        setattr(obj._hover_hold, self._name, value)


class HoverHoldController:
    """Pause live scrolling while the pointer rests on words, then release after grace."""

    def __init__(
        self,
        owner: QObject,
        scroll: Callable[[], Scroll],
        anchor_now: Callable[[], Anchor | None],
        can_hold: Callable[[], bool],
        on_release: Callable[[bool], None],
        *,
        can_release: Callable[[], bool] | None = None,
        card_holds: Callable[[], bool] | None = None,
        on_acquire: Callable[[], None] | None = None,
        on_hold: Callable[[], None] | None = None,
        after_let_in: Callable[[bool], None] | None = None,
        preserve_sticky: bool = True,
        animate_on_timeout: bool = False,
        timer: QTimer | QBasicTimer | None = None,
    ) -> None:
        self._owner = owner
        self._scroll = scroll
        self._anchor_now = anchor_now
        self._can_hold = can_hold
        self._can_release = can_release or can_hold
        self._on_release = on_release
        self._on_acquire = on_acquire
        self._on_hold = on_hold
        self._card_holds = card_holds or (lambda: False)
        self._after_let_in = after_let_in
        self._preserve_sticky = preserve_sticky
        self._animate = animate_on_timeout
        self.holding = False
        self.sticky = False
        self.needs_reentry = False
        self.anchor: Anchor | None = None
        if timer is None:
            owned = QTimer(owner, singleShot=True)
            owned.timeout.connect(lambda: self.let_in(animate=self._animate))
            self.timer: QTimer | QBasicTimer = owned
        else:
            self.timer = timer

    @property
    def pending(self) -> bool:
        return self.timer.isActive()

    @property
    def active(self) -> bool:
        return self.anchor is not None

    def _start_timer(self, ms: int) -> None:
        if isinstance(self.timer, QBasicTimer):
            self.timer.start(ms, self._owner)
        else:
            self.timer.start(ms)

    def hold_on_words(self, on_words: bool) -> None:
        if on_words and self._can_hold():
            self.hold()
            return
        self.needs_reentry = False
        if self.holding:
            self.let_go()

    def hold(self) -> None:
        if not self._can_hold() or self.needs_reentry:
            return
        self.holding = True
        self.timer.stop()
        if self._scroll().following and self.anchor is None:
            self.hold_view()
        if self._on_hold is not None:
            self._on_hold()

    def hold_view(self) -> None:
        if (anchor := self._anchor_now()) is None:
            return
        scroll = self._scroll()
        self.sticky = scroll.sticky if self._preserve_sticky else False
        self.anchor = scroll.anchor = anchor
        scroll.sticky = True
        if self._on_acquire is not None:
            self._on_acquire()

    def let_go(self) -> None:
        self.holding = False
        self.needs_reentry = False
        if self.anchor is not None and not self._card_holds():
            self._start_timer(round(VIEW_GRACE_SEC.value * 1000))

    def flush(self) -> None:
        if self.timer.isActive():
            self.timer.stop()
            self.let_in(animate=self._animate)

    def let_in(self, *, animate: bool = False) -> None:
        self.holding = False
        self.timer.stop()
        if self._card_holds():
            return
        anchor, self.anchor = self.anchor, None
        released = False
        if anchor is not None and self._can_release():
            self.needs_reentry = True
            scroll = self._scroll()
            if scroll.anchor == anchor:
                released = True
                if self._preserve_sticky:
                    scroll.sticky = self.sticky
                self._on_release(animate)
                if not self._preserve_sticky:
                    scroll.sticky = False
        if self._after_let_in is not None:
            self._after_let_in(released)

    def release(self, *, restore_sticky: bool = True, reentry: bool = True) -> None:
        self.holding = False
        self.timer.stop()
        anchor, self.anchor = self.anchor, None
        if restore_sticky and anchor is not None:
            self._scroll().sticky = self.sticky
        if reentry:
            self.needs_reentry = True

    def take(self) -> tuple[bool, bool] | None:
        self.timer.stop()
        self.holding = False
        held, self.anchor = self.anchor, None
        if held is not None and self._scroll().anchor == held:
            return True, self.sticky
        return None

    def on_card_changed(self) -> None:
        if self._card_holds():
            self.timer.stop()
            if self._can_hold() and self._scroll().following:
                self.hold_view()
        elif not (self.holding or self.pending) and self.anchor is not None:
            self.let_go()


def build_link_ink(
    look: CaptionLook,
    original: QColor,
    translation: QColor,
    label: QColor,
    panel: str,
    panel_opacity: float,
    contrast: int = 0,
) -> tuple[Ink, tuple[bool, bool]]:
    """Build link-aware ``Ink`` with reading-line and link-colour choices."""
    colours = link_text_colours(look)
    reading = QColor(look.reading_custom) if look.reading_custom else None
    ink = Ink(
        original,
        translation,
        label,
        panel=panel,
        panel_opacity=panel_opacity,
        contrast=contrast,
        reading_colour=look.reading_colour,
        reading=reading,
        readings_in_link_colours=look.readings_in_link_colours,
    ).with_link_text_colours(colour_original=colours[0], colour_translation=colours[1])
    return ink, colours


def hovered_link_partners(
    marks: CaptionMarks,
    line: Line,
    target: _sel.Marked | None,
    *,
    word_links: WordLinks | None = None,
) -> list[tuple[_sel.Marked, int]]:
    """Linked spans touching ``target`` when word links are active."""
    mode = marks.word_links if word_links is None else word_links
    if target is None or not target.matches(line) or mode is WordLinks.OFF:
        return []
    hidden = marks.hidden_links(line)
    return [
        (partner, link)
        for partner, link in _sel.linked_with(line, target)
        if (line.rows[partner.row].clause, link) not in hidden
    ]


def hover_link_overlays(
    line: Line,
    spans_in_line: Sequence[tuple[int, int, int]],
    said_now: Sequence[Words] | None,
    focus_color: str,
    karaoke_color: Callable[[], str],
) -> list[tuple[int, int, int, str]]:
    """Selection and playback colours for the rim of a hovered link."""
    overlays = [(row, a, b, focus_color) for row, a, b in spans_in_line]
    if said_now:
        color = karaoke_color()
        overlays.extend(
            (i, w.start, w.end, color)
            for w in said_now
            for i, row in enumerate(line.rows)
            if row.kind is w.side and row.clause == w.clause
        )
    return overlays


def karaoke_fill_color(
    line: Line,
    you_color: str,
    source_color: str,
    background: str,
    text: str,
    accent: str,
    *,
    dark: bool,
) -> QColor:
    """Speaker- and theme-aware karaoke highlight fill for ``line``."""
    speaker = you_color if line.by_you else (line.label_color or source_color or None)
    return QColor(*karaoke_fill(speaker, background, text, accent, dark=dark))


def sync_scroll_bar(
    bar: QScrollBar,
    metrics: tuple[int, int, int],
    set_syncing: Callable[[bool], None],
    *,
    toggle_visibility: bool = False,
) -> bool:
    """Keep a scroll bar's range, page step, value and visibility in sync."""
    maximum, value, page = metrics
    if toggle_visibility:
        bar.setVisible(maximum > 0)
    if (bar.maximum(), bar.value(), bar.pageStep()) == metrics:
        return False
    set_syncing(True)
    try:
        bar.setRange(0, maximum)
        bar.setPageStep(page)
        bar.setValue(value)
    finally:
        set_syncing(False)
    return True


def apply_bar_move(
    value: int,
    maximum: int,
    lines: Sequence[Line],
    scroll: Scroll,
    hold: HoverHoldController,
    scroll_to: Callable[[int], None] | None = None,
    *,
    restore_sticky: bool = True,
) -> None:
    """Follow live or anchor at the scroll bar's target line."""
    hold.release(restore_sticky=restore_sticky, reentry=False)
    if value >= maximum or not lines:
        scroll.follow()
    else:
        key = lines[max(0, min(len(lines) - 1, value))].key
        if scroll_to is not None:
            scroll_to(key)
        else:
            scroll.anchor = Anchor(key, 0.0)
    hold.needs_reentry |= scroll.following


def handle_wheel_event(
    event: QWheelEvent,
    on_zoom: Callable[[int], None],
    on_scroll: Callable[[float], None],
    *,
    meta_zoom: bool = False,
    allow_scroll: bool = True,
    scroll_span: str | None = None,
) -> bool:
    """Handle Ctrl/Cmd+wheel zoom or notch scrolling; return whether scrolled."""
    if gestures.wheel_zoom(event, on_zoom, meta=meta_zoom):
        return False
    notches = event.angleDelta().y() / 120
    if allow_scroll:
        if scroll_span is not None:
            with spans.span(scroll_span):
                if notches:
                    on_scroll(notches)
        elif notches:
            on_scroll(notches)
    event.accept()
    return bool(allow_scroll and notches)


def handle_navigation_key(
    event: QKeyEvent,
    go_to_oldest: Callable[[], None],
    go_live: Callable[[], None],
    *,
    scroll_by: Callable[[float], None] | None = None,
    page_step: float = 0.0,
    line_step: float = 0.0,
    home_end_modifiers: Sequence[Qt.KeyboardModifier] | None = None,
) -> bool:
    """Handle standard canvas navigation keys (PageUp/Down, Up/Down, Home/End)."""
    key = event.key()
    if scroll_by is not None and key in (
        Qt.Key.Key_PageUp,
        Qt.Key.Key_PageDown,
        Qt.Key.Key_Up,
        Qt.Key.Key_Down,
    ):
        step = (
            page_step if key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown) else line_step
        )
        scroll_by(step if key in (Qt.Key.Key_PageUp, Qt.Key.Key_Up) else -step)
    elif key in (Qt.Key.Key_Home, Qt.Key.Key_End) and (
        home_end_modifiers is None
        or (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
        in home_end_modifiers
    ):
        (go_to_oldest if key == Qt.Key.Key_Home else go_live)()
    else:
        return False
    event.accept()
    return True


def line_by_key(lines: Sequence[Line], key: int) -> Line | None:
    return next((line for line in lines if line.key == key), None)


def sentence_save_state(
    lines: Sequence[Line],
    key: int,
    learner: Learner | None,
    is_saved: Callable[[Line], bool],
    speaker: Callable[[Line], str],
    caption_of: Callable[[int], Caption | None],
    *,
    raw_line: Callable[[Line], Line] | None = None,
    allow_live: bool = True,
) -> bool | None:
    """Whether line ``key`` is saved, unsaved-but-saveable, or unavailable (None)."""
    if learner is None or (line := line_by_key(lines, key)) is None:
        return None
    if not allow_live and line.live:
        return None
    if is_saved(line):
        return True
    src = raw_line(line) if raw_line is not None else line
    return False if line_sentence(src, speaker, caption_of) is not None else None


def word_at_marked(
    widget: QWidget,
    marked: _sel.Marked,
    details: _sel.CaptionDetails,
    placed: Sequence[tuple[Line, LaidLine, QPointF | QRectF]],
    viewport: QRectF,
    lookup_area: Callable[[Rect], Rect],
    *,
    composed: bool = False,
) -> WordAt | None:
    """Resolve ``marked`` into a ``WordAt`` lookup target on ``widget``."""
    found = painted_row(
        (
            (line, laid, pos.topLeft() if isinstance(pos, QRectF) else pos)
            for line, laid, pos in placed
            if line.key == marked.key
        ),
        marked.row,
        (marked.start, marked.end) if composed else None,
    )
    return _sel.word_at_for_surface(
        widget, marked, found, details, placed, viewport, lookup_area, composed=composed
    )


def copy_to_clipboard(text: str) -> bool:
    """Copy non-empty ``text`` to the system clipboard."""
    if not text:
        return False
    QGuiApplication.clipboard().setText(text)
    return True


LIVE_RETURN_MS = 360


def live_return_distance(
    scroll: Scroll,
    lines: Sequence[Line],
    height: Callable[[Line], float],
    viewport_height: float,
    gap: float,
) -> float:
    """Vertical pixels from the scrolled-back viewport to the live bottom."""
    if scroll.following:
        return 0.0
    shown = copy(scroll).placed(lines, height, viewport_height, gap)
    if not shown:
        return 0.0
    first = shown[0]
    start = lines.index(first.line)
    remaining = lines[start:]
    total_height = sum(height(line) for line in remaining)
    total_gap = max(0, len(remaining) - 1) * gap
    return first.top + total_height + total_gap - viewport_height


class LiveReturnGlide:
    """Shared animated return-to-bottom sweep for caption and transcript surfaces."""

    def __init__(
        self,
        owner: QWidget,
        *,
        on_step: Callable[[], None],
        before_start: Callable[[], None] | None = None,
        duration_ms: int = LIVE_RETURN_MS,
    ) -> None:
        self._owner = owner
        self._before_start = before_start
        self.animation = QVariantAnimation(owner)
        self.animation.setDuration(duration_ms)
        self.animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self.animation.valueChanged.connect(lambda _value: on_step())

    @property
    def running(self) -> bool:
        return self.animation.state() == QAbstractAnimation.State.Running

    @property
    def offset(self) -> float:
        return float(self.animation.currentValue()) if self.running else 0.0

    def start(
        self,
        scroll: Scroll,
        lines: Sequence[Line],
        height: Callable[[Line], float],
        viewport_height: float,
        gap: float,
        *,
        reduced_motion: bool,
    ) -> bool:
        if reduced_motion or not self._owner.isVisible():
            return False
        distance = live_return_distance(scroll, lines, height, viewport_height, gap)
        if distance <= 1.0:
            return False
        if self._before_start is not None:
            self._before_start()
        self.animation.stop()
        self.animation.setStartValue(distance)
        self.animation.setEndValue(0.0)
        self.animation.start()
        return True

    def stop(self) -> None:
        self.animation.stop()
