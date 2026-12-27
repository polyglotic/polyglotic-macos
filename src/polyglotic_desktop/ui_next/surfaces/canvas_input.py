"""Pointer, wheel, keyboard, selection, copy, and hover-target owner for CaptionLineCanvas."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QContextMenuEvent,
    QCursor,
    QHideEvent,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QResizeEvent,
    QWheelEvent,
)
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next import canvas_host
from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.caption.selection import transcript_bounds
from polyglotic_desktop.ui_next.kit.above_all import to_rect
from polyglotic_desktop.ui_next.kit.copying import say_copied
from polyglotic_desktop.ui_next.render.caption_selection import (
    CharacterHit,
    Marked,
    marked_from_hit,
)
from polyglotic_desktop.ui_next.surfaces.canvas_types import PAD, WHEEL_STEP
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.transcript import Spot, selected_text, spot_side

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.surfaces.canvas_types import CaptionSurface
    from polyglotic_desktop.ui_next.transcript_canvas import (
        CaptionLineCanvas as _Canvas,
    )


class CanvasInput[S: CaptionSurface]:
    """Owns pointer gestures, hovered link state, selection/copy, and keyboard handling."""

    def __init__(self, canvas: _Canvas[S]) -> None:
        self._canvas = canvas
        self.gestures = gestures.Gestures[None]()
        self.hovered_link: Marked | None = None
        self.last_click_was_word = False

    def resizeEvent(self, event: QResizeEvent) -> None:
        c = self._canvas
        width = c.bar.sizeHint().width()
        c.bar.setGeometry(c.width() - width - 2, 2, width, c.height() - 4)

    def wheelEvent(self, event: QWheelEvent) -> None:
        c = self._canvas
        canvas_host.handle_wheel_event(
            event,
            c.text_step.emit,
            lambda notches: c.scroll_by(notches * WHEEL_STEP * c._scale()),
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        c = self._canvas
        if c.word_actions is not None:
            from polyglotic_desktop.ui_next.caption.word_actions import undo

            if undo(c, c.word_actions, event):
                if c.mark_feedback is not None:
                    c.mark_feedback.dismiss_undo()
                event.accept()
                return
        page = c._view_height() - 40
        key = event.key()
        reading = c.say_it
        if (
            key == Qt.Key.Key_Escape
            and reading is not None
            and reading.reading is not None
            and reading.reading[0] is c
        ):
            reading.stop()  # Esc stops it reading
        elif event.matches(QKeySequence.StandardKey.Copy) and self.copy_by_key():
            event.accept()
        elif event.matches(QKeySequence.StandardKey.SelectAll):
            self.select_all()
        elif key == Qt.Key.Key_S and self.handle_save_key(event):
            event.accept()
        elif (
            c._local_keys.line_action(c, event) == "listen"
            if c._local_keys is not None
            else key == Qt.Key.Key_L and not event.modifiers()
        ):
            hovered = c.hovered_line
            target = hovered if hovered is not None else c.focused_line
            line = c._actions.line_by_key(target) if target is not None else None
            if line is not None and not line.live and c.listen_line(line):
                c._actions.place_line_actions()
                event.accept()
        elif (
            c._local_keys.line_action(c, event) == "edit"
            if c._local_keys is not None
            else (
                key == Qt.Key.Key_E
                and event.modifiers() == Qt.KeyboardModifier.NoModifier
            )
        ):
            if c.editing is not None:
                c.editing.edit_focused()
        else:

            def go_live() -> None:
                c._state.release_hover_hold()
                c._state.start_live_return()
                c.transcript.go_live()
                c.update()
                c.scrolled.emit()

            if not canvas_host.handle_navigation_key(
                event,
                c.go_to_oldest,
                go_live,
                scroll_by=c.scroll_by,
                page_step=page,
                line_step=WHEEL_STEP,
            ):
                QWidget.keyPressEvent(c, event)

    def handle_save_key(self, event: QKeyEvent) -> bool:
        from polyglotic_desktop.ui_next.save_strip_hosts import (
            handle_transcript_save_key,
        )

        c = self._canvas
        bounds = transcript_bounds(c.lines, c.anchor, c.head)
        return handle_transcript_save_key(c, event.key(), event.modifiers(), bounds)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        c = self._canvas
        if watched is c._actions.pill and event.type() == QEvent.Type.Enter:
            if c._state.hover_suppressed:
                c._state.clear_hover()
            else:
                self.hover(None, None)
                c._hold()
        return QWidget.eventFilter(c, watched, event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        c = self._canvas
        st, act = c._state, c._actions
        pos = event.position()
        if self.gestures.state is gestures.Motion.SCROLLING:
            if c.bar.isSliderDown():
                return
            self.gestures.end_scroll()
        if self.gestures.selecting:
            if self.gestures.extend(pos, gestures.drag_distance()) is not None:
                self.drag_to(pos)
            return
        if st.hover_suppressed:
            st.clear_hover()
            c.setCursor(Qt.CursorShape.ArrowCursor)
            return
        line = c.line_at(pos.y())
        hovered = line.key if line is not None else None
        current = act.line_by_key(hovered) if hovered is not None else None
        if hovered != c.hovered_line:
            c.hovered_line = hovered
            act.place_line_actions()
            c.update()
            c.setToolTip("")
        elif (
            current is not None
            and not current.live
            and (act.pill is None or not act.pill.isVisible())
        ):
            act.place_line_actions()
        if line is not None and c.editing is not None:
            tip = c.editing.tooltip(line)
            if tip != c.toolTip():
                c.setToolTip(tip)
        hit = c._paint.stream.hit(pos)
        word, link = self.hover_targets(pos, hit)
        st.hover_hold.hold_on_words(self.gestures.selecting or hit is not None)
        pointing = bool(
            word
            or link
            or (
                line is not None
                and (
                    c._save_rect(line.key).contains(pos)
                    or act.heading_marker_action(line, pos) is not None
                )
            )
        )
        c.setCursor(
            Qt.CursorShape.PointingHandCursor
            if pointing
            else Qt.CursorShape.ArrowCursor
        )
        self.hover(word, link)

    def leaveEvent(self, event: QEvent) -> None:
        c = self._canvas
        c.hovered_line = None
        c._actions.place_line_actions()
        c.update()
        self.hover(None, None)
        c.let_go()

    def hideEvent(self, event: QHideEvent) -> None:
        c = self._canvas
        st = c._state
        st.live_return_glide.stop()
        st.glide_timer.stop()
        st.flash_timer.stop()
        st.flash_key = None
        if c.mark_feedback is not None:
            c.mark_feedback.stop()
        self.gestures.end_selection()
        self.gestures.end_scroll()
        if st.card is not None:
            st.card.dismiss_for(c)
        c.let_in()
        c._actions.clear_right_press()
        c._line_bookmarks.dismiss_undo()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """The left button starts a selection - Shift extends the one there
        is; a click without a drag looks the word up, on release."""
        c = self._canvas
        act = c._actions
        if event.button() == Qt.MouseButton.RightButton:
            if act.is_right_bounce():
                act.record_right_press()
                event.accept()
                return
            act.record_right_press()
            act.open_context_menu(
                event.position().toPoint(),
                event.globalPosition().toPoint(),
                reason=QContextMenuEvent.Reason.Mouse,
                popup=True,
            )
            event.accept()
            return
        act.clear_right_press()
        if event.button() != Qt.MouseButton.LeftButton:
            QWidget.mousePressEvent(c, event)
            return
        QApplication.setActiveWindow(c.window())
        c.setFocus(Qt.FocusReason.MouseFocusReason)
        pos = event.position()
        line = c.line_at(pos.y())
        if (
            line is not None
            and c.is_bookmarked(line)
            and c._save_rect(line.key).contains(pos)
        ):
            c.save_line(line)
            self.gestures.end_selection()
            event.accept()
            return
        if (
            line is not None
            and (trigger := act.heading_marker_action(line, pos)) is not None
        ):
            trigger()
            event.accept()
            return
        shift = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        if shift and c.anchor is not None:
            spot = self.spot_at(pos, side=spot_side(c.lines, c.anchor))
            if spot is not None:
                c.head = spot
                c.update()
                return
        spot = self.spot_at(pos)
        self.gestures.press(pos, None)
        if not c._state.hover_suppressed and c._paint.stream.hit(pos):
            c._hold()
        act.place_line_actions()
        c.anchor = c.head = spot
        c._playback.stop_reading()
        c.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        c = self._canvas
        if event.button() == Qt.MouseButton.RightButton:
            c._actions.record_right_release()
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton or not self.gestures.selecting:
            QWidget.mouseReleaseEvent(c, event)
            return
        selecting = self.gestures.end_selection()
        c._actions.place_line_actions()
        if isinstance(selecting, gestures.RangeSelect):
            if c.on_drag_select is not None:
                bounds = transcript_bounds(c.lines, c.anchor, c.head)
                if bounds:
                    c.on_drag_select(*bounds)
            return
        line = c.line_at(event.position().y())
        word = self.marked_at(event.position())
        found = c.word_at(word) if word is not None else None
        self.last_click_was_word = found is not None and c._state.card is not None
        try:
            if line is not None:
                c.line_clicked.emit(line.key)
        finally:
            self.last_click_was_word = False
        gestures.pin(c, c._state.card, found)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        """Select the word without repeating the first click's dictionary lookup."""
        c = self._canvas
        word = None
        if event.button() == Qt.MouseButton.LeftButton:
            word = self.marked_at(event.position())
        if word is None:
            c.mousePressEvent(event)
            return
        self.gestures.end_selection()
        c.anchor = (word.key, word.row, word.start)
        c.head = (word.key, word.row, word.end)
        c.update()

    def drag_to(self, pos: QPointF) -> None:
        """The selection's end follows the mouse; above or below the list,
        it scrolls a step."""
        c = self._canvas
        if pos.y() < PAD:
            c.scroll_by(WHEEL_STEP * c._scale())
        elif pos.y() > c.height() - PAD:
            c.scroll_by(-WHEEL_STEP * c._scale())
        spot = self.spot_at(pos, side=spot_side(c.lines, c.anchor))
        if spot is not None and c.anchor is not None:
            c.head = spot
            c.update()

    def spot_at(self, pos: QPointF, *, side: RowKind | None = None) -> Spot | None:
        """The place in the text drawn nearest `pos`: on the nearest line
        of text (by height, then by width), between the characters the
        mouse is between."""
        best: tuple[tuple[float, float], Spot] | None = None
        for line, laid, at in self._canvas.drawn:
            for row in laid.rows:
                if side is not None and row.row.kind is not side:
                    continue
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

    def selectedText(self) -> str:
        """What's selected: what was said and translations as they show,
        each row on a line of its own, in order."""
        c = self._canvas
        if c.anchor is None or c.head is None:
            return ""
        return selected_text(c.lines, c.anchor, c.head)

    def copy_selection(self) -> None:
        """What's selected to the clipboard - nowhere else."""
        canvas_host.copy_to_clipboard(self.selectedText())

    def copy_by_key(self) -> bool:
        """Ctrl+C (Cmd+C on macOS): copy selected text, or the hovered caption
        when nothing is selected."""
        c = self._canvas
        if c.hasSelectedText():
            self.copy_selection()
            say_copied(None, c)
            return True
        if c.hovered_line is not None:
            c.copy_wanted.emit(c.hovered_line, "both")
            return True
        return False

    def copy_chosen(self) -> None:
        """The selection menu's Copy: copied, and "Copied" by the mouse
        (Ctrl+C says nothing, as anywhere)."""
        c = self._canvas
        if c.hasSelectedText():
            self.copy_selection()
            say_copied(QCursor.pos(), c)

    def speaker(self, line: Line) -> str:
        if line.by_you:
            return self._canvas.you.name
        return self._canvas._source_label_name(
            getattr(self._canvas.window(), "label", None)
        )

    def select_all(self) -> None:
        """Every line listed (a search's matches while searching)."""
        c = self._canvas
        lines = c.lines
        if not lines:
            return
        last = lines[-1]
        end = len(last.rows[-1].text) if last.rows else 0
        c.anchor = (lines[0].key, 0, 0)
        c.head = (last.key, max(0, len(last.rows) - 1), end)
        c.update()

    def marked_at(self, pos: QPointF) -> Marked | None:
        """The learner-approved word under `pos` (for lookup, pinning, and double-click)."""
        c = self._canvas
        learner = c.learner
        if learner is None or c._state.card is None:
            return None
        return marked_from_hit(learner, c._paint.stream.hit(pos))

    def hover_targets(
        self, pos: QPointF, hit: CharacterHit | None = None
    ) -> tuple[Marked | None, Marked | None]:
        """Return ``(learner_word_hit, paint_only_link_hit)`` under ``pos``."""
        c = self._canvas
        if hit is None:
            hit = c._paint.stream.hit(pos)
        return gestures.hover_targets(
            c.learner if c._state.card is not None else None,
            hit,
            marks=c._state.saved_word_marks,
        )

    def hover(self, word: Marked | None, link: Marked | None = None) -> None:
        """Highlight hovered word or paint-only link span; only learner words drive lookup."""
        c = self._canvas
        if word != c.hovered or link != self.hovered_link:
            c.hovered = word
            self.hovered_link = link
            c.update()
        gestures.hover_card(c, c._state.card, word, c.word_at)

    def word_at(self, marked: Marked) -> WordAt | None:
        """What the lookup needs for `marked`: the word, its context (its
        clause's row and translation) and where it is on the screen."""
        c = self._canvas
        if c.learner is None or c._state.card is None:
            return None
        return canvas_host.word_at_marked(
            c,
            marked,
            c.transcript.captions,
            c.drawn,
            QRectF(c.rect()),
            self.lookup_area,
        )

    def lookup_area(self, _word: Rect) -> Rect:
        screen = self._canvas.screen()
        return (
            to_rect(screen.availableGeometry())
            if screen is not None
            else Rect(0, 0, 1920, 1040)
        )

    def word_hit(self, pos: QPointF) -> CharacterHit | None:
        return self._canvas._paint.stream.hit(pos)
