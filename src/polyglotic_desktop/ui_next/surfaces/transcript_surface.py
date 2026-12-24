"""Shared Viewing Mode, mark feedback, and search-jump wiring for transcript views."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QContextMenuEvent, QPainter
from PySide6.QtWidgets import QApplication, QLineEdit, QSizePolicy, QWidget
from shiboken6 import isValid

from polyglotic_desktop.ui_next.caption import word_actions as wa
from polyglotic_desktop.ui_next.caption.mark_feedback import MarkFeedback
from polyglotic_desktop.ui_next.caption.view_menu import LocalView, _ModeTriggerButton
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render.caption_layout import LaidLine
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.caption_word_target import resolve_word_selection
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.surface_display import SurfaceDisplay

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.save_strip import SaveStripWidget
    from polyglotic_desktop.ui_next.surfaces.canvas_types import CaptionSurface
    from polyglotic_desktop.ui_next.transcript_canvas import (
        CaptionLineCanvas as _Canvas,
    )


class _SaveStripHost(Protocol):
    save_strip: SaveStripWidget | None


def close_host_save_strip[S: CaptionSurface](
    host: _SaveStripHost, canvas: _Canvas[S]
) -> None:
    """Close any open Save Strip on a transcript host and restore canvas hover."""
    if (strip := host.save_strip) is not None and isValid(strip):
        strip.close_strip()
    host.save_strip = None
    if isValid(canvas):
        canvas._state.set_hover_suppressed(False)


def surface_only_look_change(before: CaptionLook, after: CaptionLook) -> bool:
    """True when only glass polarity, colours, or opacity changed."""
    return replace(
        before, background="", panel="", opacity=0.0, original="", translation=""
    ) == replace(
        after, background="", panel="", opacity=0.0, original="", translation=""
    )


def look_with_background(look: CaptionLook, background: str) -> CaptionLook:
    """Copy `look` with the host surface's rendered background colour."""
    return (
        look if look.background == background else replace(look, background=background)
    )


class _CompactModeTrigger(_ModeTriggerButton):
    """Compact `[● ▾]` pill trigger for narrow side-panel headers."""

    _show_label = False

    def sizeHint(self) -> QSize:
        # 8 pad + 7 dot + 6 gap + 10 chevron + 8 pad.
        height = max(style.px(20) + 2, self.TARGET)
        return QSize(39, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


def current_display(view: LocalView) -> SurfaceDisplay:
    """Return a viewer's SurfaceDisplay snapshot across LocalView revisions."""
    return getattr(view, "display", view._display)


def create_viewing_mode(
    parent: QWidget,
    look: CaptionLook,
    object_name: str,
    *,
    compact: bool = False,
) -> LocalView:
    """Create the unified Viewing Mode pill trigger and popover for a transcript."""
    view = LocalView(parent, look, caption=True)
    if compact:
        old = view.button
        trigger = _CompactModeTrigger(parent)
        trigger.setCursor(Qt.CursorShape.PointingHandCursor)
        trigger.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        trigger.setMouseTracking(True)
        trigger.clicked.connect(view._open)
        view.button = trigger
        old.hide()
        old.deleteLater()
    view.button.setObjectName(object_name)
    view.button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    view._title = QApplication.translate("CaptionWindow", "Transcript view · {choice}")
    view._install(current_display(view))
    return view


def create_mark_feedback[S: CaptionSurface](
    owner: QWidget,
    canvas: _Canvas[S],
    *,
    background: Callable[[], str],
    reduced_motion: Callable[[], bool] | None = None,
) -> MarkFeedback:
    """Attach pulse, float-pill, duplicate-shimmer, and Undo pill feedback."""
    from polyglotic_desktop.ui_next.caption.canvas import (
        reduced_motion as default_reduced,
    )

    feedback = MarkFeedback(
        owner,
        canvas=canvas,
        clock=time.monotonic,
        reduced_motion=reduced_motion or default_reduced,
        background=background,
        on_undo=lambda: (
            canvas.word_actions.undo() if canvas.word_actions is not None else False
        ),
    )
    canvas.mark_feedback = feedback
    return feedback


def paint_mark_feedback(
    painter: QPainter,
    drawn: Sequence[tuple[Line, LaidLine, QPointF]],
    feedback: MarkFeedback | None,
) -> None:
    """Paint active word-mark animations over a `CaptionLineCanvas` frame."""
    if feedback is None or not feedback.animating:
        return
    boxes = tuple(
        (line, laid, QRectF(at.x(), at.y(), 0.0, 0.0)) for line, laid, at in drawn
    )
    feedback.paint(painter, boxes)


def toggle_word_with_feedback_at[S: CaptionSurface](
    canvas: _Canvas[S],
    pos_point: QPoint,
    feedback: MarkFeedback,
    *,
    reason: QContextMenuEvent.Reason = QContextMenuEvent.Reason.Mouse,
) -> bool:
    """Toggle a right-clicked spoken or translated word and trigger `MarkFeedback`."""
    actions = canvas.word_actions
    if (
        actions is None
        or not wa._available(canvas, actions)
        or canvas.hasSelectedText()
        or reason != QContextMenuEvent.Reason.Mouse
        or (hit := wa.clicked_word(canvas, pos_point)) is None
    ):
        return False
    line, row, index = hit
    fallbacks = canvas.transcript.captions.fallbacks
    words = resolve_word_selection(actions, line, row.index, index, fallbacks)
    return words is not None and wa.toggle_word_feedback(
        actions, words, (line, row.index, index), fallbacks, feedback
    )


def toggle_word_with_feedback[S: CaptionSurface](
    canvas: _Canvas[S],
    event: QContextMenuEvent,
    feedback: MarkFeedback,
) -> bool:
    """Toggle a right-clicked spoken or translated word and trigger `MarkFeedback`."""
    return toggle_word_with_feedback_at(
        canvas, event.pos(), feedback, reason=event.reason()
    )


def jump_to_search_match[S: CaptionSurface](
    search: QLineEdit | None,
    canvas: _Canvas[S],
    key: int,
    *,
    allowed: bool,
    reveal: Callable[[int], bool],
    after: Callable[[], None] | None = None,
) -> bool:
    """Clear active search and reveal `key` in the full unfiltered transcript."""
    if not allowed or search is None or not search.text().strip():
        return False
    if canvas.editing is not None and canvas.editing.editor is not None:
        return False
    canvas.focused_line = None
    search.clear()
    if reveal(key):
        canvas._state.flash_line(key)
    if after is not None:
        after()
    return True


def jump_first_search_match(
    search: QLineEdit | None,
    lines: Sequence[Line],
    *,
    allowed: bool,
    jump: Callable[[int], bool],
) -> bool:
    """Jump to the first visible matching line when pressing Enter in Find."""
    if not allowed or search is None or not search.text().strip() or not lines:
        return False
    return jump(lines[0].key)
