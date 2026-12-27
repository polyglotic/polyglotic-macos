"""Shared mark choices and opt-in input handling for transcript viewers."""

from __future__ import annotations

from bisect import bisect_left
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QContextMenuEvent
from PySide6.QtWidgets import QApplication, QToolTip
from shiboken6 import isValid

from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.ui_next.caption.gestures import Motion
from polyglotic_desktop.ui_next.kit.list_keys import is_undo_key
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.learning_ink import _said
from polyglotic_desktop.ui_next.views.transcript import (
    selected_spans,
    selection_side,
)
from polyglotic_desktop.ui_next.views.word_actions import (
    WordActions,
    WordRange,
    _original,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QAction, QKeyEvent
    from PySide6.QtWidgets import QMenu, QWidget

    from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas


def _tr(text: str) -> str:
    return QApplication.translate("TranscriptWindow", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("TranscriptWindow", text, None, n)


def add_marks(menu: QMenu, count: int) -> tuple[QAction, QAction]:
    menu.addSeparator()
    known = menu.addAction(_trn("Mark %n word(s) as known", count))
    unknown = menu.addAction(_trn("Mark %n word(s) as unknown", count))
    return known, unknown


def declined(widget: QWidget, at: QPoint) -> None:
    QToolTip.showText(
        at, _tr("No words changed. Check the selection and try again."), widget
    )


def _available(canvas: CaptionLineCanvas[Any], actions: WordActions) -> bool:
    return (
        canvas.word_actions is actions
        and canvas.learner is actions.learner
        and canvas.isVisible()
        and canvas.isEnabled()
        and not canvas.saved_only
        and not canvas._state.hover_suppressed
        and canvas._input.gestures.state is Motion.IDLE
        and (canvas.editing is None or canvas.editing.editor is None)
    )


def undo(
    canvas: CaptionLineCanvas[Any], actions: WordActions, event: QKeyEvent
) -> bool:
    if (
        not is_undo_key(event)
        or QApplication.focusWidget() is not canvas
        or QApplication.activePopupWidget() is not None
        or not _available(canvas, actions)
    ):
        return False
    if canvas._line_bookmarks.undo():
        canvas._line_bookmarks.dismiss_undo()
        return True
    return actions.undo()


def _current(canvas: CaptionLineCanvas[Any], line: Line) -> bool:
    # A panel can still be showing a previous projection until its next refresh.
    source = canvas.transcript.captions.caption(line.key)
    model = line.model
    return (
        source is not None
        and model is not None
        and not source.live
        and source.source_id == line.source
        and source.caption_id == line.caption_id
        and source.key == model.key
        and source.language == model.language
        and source.clauses == tuple(clause.source for clause in model.clauses)
    )


def _ranges(canvas: CaptionLineCanvas[Any]) -> tuple[WordRange, ...]:
    if canvas.anchor is None or canvas.head is None:
        return ()
    first, last = sorted((canvas.anchor, canvas.head))
    lines = canvas.lines
    start, end = (
        bisect_left(lines, spot[0], key=lambda line: line.key) for spot in (first, last)
    )
    for i, (key, row, offset) in ((start, first), (end, last)):
        if i == len(lines) or lines[i].key != key:
            return ()
        rows = lines[i].rows
        if not 0 <= row < len(rows) or not 0 <= offset <= len(rows[row].text):
            return ()
    selected = lines[start : end + 1]
    if not all(_current(canvas, line) for line in selected):
        return ()
    side = selection_side(lines, first, last)
    return tuple(
        WordRange(line, row, a, b, tuple(_said(line, row)))
        for line in selected
        for row, a, b in selected_spans(line, first, last, side=side)
    )


def row_contains_hit(row: Any, origin: QPointF, index: int, pos: QPointF) -> bool:
    """Whether ``pos`` falls inside the painted character cell at ``index``."""
    return row.opacity > 0 and any(
        rect.normalized().translated(origin).contains(pos)
        for rect in row.rectangles(index, index + 1)
    )


def toggle_word_feedback(
    actions: WordActions,
    words: Any,
    hit: tuple[Line, int, int],
    fallbacks: Any,
    feedback: Any,
) -> bool:
    """Toggle a non-ignored word's Known/Unknown status and trigger feedback."""
    if words.versions[0].status is WordStatus.IGNORED:
        return False
    line, row_index, index = hit
    was_known = words.owner.tools.vocabulary.knowledge.known(words.facts[0]).known
    if not actions.toggle(
        line, row_index, index, tuple(_said(line, row_index)), fallbacks
    ):
        return False
    span, original = words.ranges[0], _original(line, row_index)
    text = original.text[span.start : span.end] if original is not None else ""
    feedback.trigger(
        line.key, row_index, span.start, span.end, text, known=not was_known
    )
    return True


def clicked_word(
    canvas: CaptionLineCanvas[Any], pos_point: QPoint
) -> tuple[Line, Any, int] | None:
    """Return the exact painted, current word hit under `pos_point`, if any."""
    from polyglotic_desktop.ui_next.surfaces.canvas_types import PAD

    pos = QPointF(pos_point)
    if (
        canvas.childAt(pos_point) is not None
        or not PAD <= pos.y() < PAD + canvas._view_height()
    ):
        return None
    hit = canvas._word_hit(pos)
    if hit is None:
        return None
    line, row, origin, index = hit
    lines = canvas.lines
    i = bisect_left(lines, line.key, key=lambda item: item.key)
    if (
        i == len(lines)
        or lines[i] != line
        or not _current(canvas, line)
        or (canvas.is_bookmarked(line) and canvas._save_rect(line.key).contains(pos))
        or not row_contains_hit(row, origin, index, pos)
    ):
        return None
    return line, row, index


def context_at(
    canvas: CaptionLineCanvas[Any],
    actions: WordActions,
    pos_point: QPoint,
    global_pos: QPoint,
    *,
    reason: QContextMenuEvent.Reason = QContextMenuEvent.Reason.Mouse,
    popup: bool = False,
) -> bool:
    """Return false to retain the existing line or selection menu."""
    if not _available(canvas, actions):
        return False
    fallbacks = canvas.transcript.captions.fallbacks
    if canvas.hasSelectedText():
        target = actions.selection(_ranges(canvas), fallbacks)
        if target is None or (menu := canvas.menu_at(pos_point.y())) is None:
            return False
        known, unknown = add_marks(menu, target.count)

        def apply(status: WordStatus) -> None:
            if not isValid(canvas):
                return
            if not _available(canvas, actions) or not actions.mark(
                target, _ranges(canvas), status, canvas.transcript.captions.fallbacks
            ):
                declined(canvas, global_pos)

        if popup:
            known.triggered.connect(lambda: apply(WordStatus.KNOWN))
            unknown.triggered.connect(lambda: apply(WordStatus.NEW))
            menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            menu.popup(global_pos)
            return True
        chosen = menu.exec(global_pos)
        if isValid(canvas) and isValid(menu):
            menu.deleteLater()
            if chosen is known or chosen is unknown:
                apply(WordStatus.KNOWN if chosen is known else WordStatus.NEW)
        return True

    if (
        reason != QContextMenuEvent.Reason.Mouse
        or (hit := clicked_word(canvas, pos_point)) is None
    ):
        return False
    line, row, index = hit
    return actions.toggle(
        line, row.index, index, tuple(_said(line, row.index)), fallbacks
    )


def context(
    canvas: CaptionLineCanvas[Any], actions: WordActions, event: QContextMenuEvent
) -> bool:
    """Return false to retain the existing line or selection menu."""
    return context_at(
        canvas,
        actions,
        event.pos(),
        event.globalPos(),
        reason=event.reason(),
        popup=False,
    )
