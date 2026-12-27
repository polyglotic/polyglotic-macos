"""Pointer, hover, drag, resize, and selection events for `CaptionWindow`."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, Qt
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.ui_next.caption import gestures
from polyglotic_desktop.ui_next.caption.pointer_state import _Drag, _PointerHit
from polyglotic_desktop.ui_next.caption.selection import anchor_at
from polyglotic_desktop.ui_next.caption_copy import activate_caption_window
from polyglotic_desktop.ui_next.kit.above_all import to_qrect
from polyglotic_desktop.ui_next.kit.resize_handle import GRIP
from polyglotic_desktop.ui_next.views import placement
from polyglotic_desktop.ui_next.views.placement import Edge, Rect, Size

if TYPE_CHECKING:
    from PySide6.QtGui import QEnterEvent, QMouseEvent, QResizeEvent

    from polyglotic_desktop.ui_next.caption_window import CaptionWindow


class PointerController:
    """Owns hover, drag, resize, and pointer-event state for one `CaptionWindow`."""

    RIGHT_BOUNCE_SEC = 0.15
    CONTEXT_SUPPRESS_SEC = 0.25

    def __init__(
        self,
        window: CaptionWindow,
        *,
        say_resized: Callable[[str, _Drag, Rect, Size], None] | None = None,
    ) -> None:
        self.window = window
        self._say_resized = say_resized
        self.hovered_line: int | None = None
        self._suppress_next_context_menu = False
        self._last_right_toggle_at = 0.0
        self._last_right_release_at = 0.0

    def _is_right_bounce(self, now: float) -> bool:
        return (
            self._last_right_release_at > 0.0
            and now - self._last_right_release_at < self.RIGHT_BOUNCE_SEC
        ) or (
            self._last_right_toggle_at > 0.0
            and now - self._last_right_toggle_at < self.RIGHT_BOUNCE_SEC
        )

    def clear_right_press(self) -> None:
        """Clear any pending right-button context-menu suppression."""
        self._suppress_next_context_menu = False
        self._last_right_toggle_at = 0.0
        self._last_right_release_at = 0.0

    def consume_right_press(self) -> bool:
        """Consume a pending right-press flag for a paired mouse context event."""
        now = time.monotonic()
        pending = self._suppress_next_context_menu
        self._suppress_next_context_menu = False
        if pending:
            return True
        return (
            self._last_right_release_at > 0.0
            and now - self._last_right_release_at < self.CONTEXT_SUPPRESS_SEC
        ) or (
            self._last_right_toggle_at > 0.0
            and now - self._last_right_toggle_at < self.CONTEXT_SUPPRESS_SEC
        )

    def resize_window(self, event: QResizeEvent) -> None:
        """Resize canvas, fit controls and overlays, and report new geometry."""
        w = self.window
        w.canvas.setGeometry(w.caption_rect())
        w._fit_band()
        w._layout.place_overlays()
        if w.set_up is not None:
            w.set_up.follow()
        w.geometry_changed.emit(
            to_qrect(w._place()) if w.isWindow() else w.frameGeometry()
        )

    def move_window(self) -> None:
        """Keep setup popover anchored and report moved geometry."""
        w = self.window
        if w.set_up is not None:
            w.set_up.follow()
        w.geometry_changed.emit(
            to_qrect(w._place()) if w.isWindow() else w.frameGeometry()
        )

    def enter_window(self, event: QEnterEvent) -> None:
        """Handle pointer arrival, updating hover, scroll edge, and word hold."""
        w = self.window
        w._watch.last = event.globalPosition().toPoint()
        self.came_over()
        pos = event.position()
        hit = self.pointer_hit(pos)
        w._hover(pos, hit)
        w._scroll.update_bar_edge_hover(pos)
        if w.hovered or w.host is not None:
            w._scroll.hold_on_words(hit.character is not None)

    def came_over(self) -> None:
        """Reveal the hover strip after its delay and monitor for lost leave events."""
        w = self.window
        if w.locked or w.host is not None:  # a column: the window's band
            return
        w.hovered = True
        w._band_out.stop()
        if not w.band_shown:
            w._band_in.start()
        w._still_over.start()
        w.canvas.update()
        w._wake()

    def check_still_over(self) -> None:
        """Recover a move or leave that the hovered window never received."""
        w = self.window
        if not w.hovered or w.locked or not w.isVisible():
            w._still_over.stop()
            return
        if (
            w._gestures.state is not gestures.Motion.IDLE
            or w._pressed()
            or QApplication.mouseButtons()
            or QWidget.mouseGrabber()
        ):
            return
        at = w.pointer()
        local = w.mapFromGlobal(at)
        target = w._watch.probe(
            at,
            w.caption_rect().contains(local),
            w,
            w.scroll_bar,
            w.line_actions,
        )
        if target is gestures.Hover.LEFT:
            w.leaveEvent(None)
        elif target is gestures.Hover.BAR:
            w._interactions.unhover()
            w.unsetCursor()
        elif target is gestures.Hover.ACTIONS:
            w._interactions.unhover_word()
            w._scroll.hover_hold.hold()
        elif target is gestures.Hover.CONTENT:
            self.track_passive_pointer(QPointF(local))

    def leave_window(self) -> None:
        """Clear hover and cursor state when the pointer leaves the window."""
        w = self.window
        w._watch.leave()
        if not w._pressed():
            w.unsetCursor()
        if w.resize_hint is not None:
            w.resize_hint.hide()
        w._scroll.schedule_bar_idle()
        w._scroll.hover_hold.let_go()  # a column's too: only its own words held it
        w._band_in.stop()
        if w._drag is None and w.host is None:
            w._band_out.start()
        if w._selecting is None:
            w._interactions.unhover()

    def edges(self, pos: QPointF) -> Edge:
        """Classify resize edges at `pos`, delegating to the host when joined."""
        w = self.window
        if w.host is not None:  # a column: the joined window's edges
            return w.host.edges_at(pos + QPointF(w.x(), w.y()))
        if w.in_study:
            return Edge.NONE
        insets = w._panel_insets()
        zone = GRIP if QApplication.platformName() == "cocoa" else placement.EDGE_ZONE
        caption = w.caption_rect()
        return placement.edges_in(
            pos.x() - caption.x(),
            pos.y() - caption.y(),
            caption.width(),
            caption.height(),
            left=insets.left,
            top=insets.top,
            right=insets.right,
            bottom=insets.bottom,
            edge_zone=zone,
            corner_zone=placement.CORNER_ZONE,
        )

    def pointer_hit(self, pos: QPointF) -> _PointerHit:
        """Classify chrome before querying the last painted glyphs."""
        w = self.window
        if w.locked:
            return _PointerHit(pos, None, Edge.NONE, False, None)
        return gestures.pointer_hit(
            w._canvas_position(pos),
            self.divider(pos),
            self.edges(pos),
            w._over_band(pos),
            w.canvas.hit,
        )

    def mouse_press(self, event: QMouseEvent) -> None:
        """Handle right-click mark/copy menus and left-click selection or dragging."""
        w = self.window
        if event.button() == Qt.MouseButton.RightButton and not w.locked:
            now = time.monotonic()
            if self._is_right_bounce(now):
                self._suppress_next_context_menu = True
                event.accept()
                return
            self._suppress_next_context_menu = False
            if w.word_actions is not None:
                from polyglotic_desktop.ui_next.caption.mark_menu import press

                if press(w, w.word_actions, event):
                    self._last_right_toggle_at = now
                    self._suppress_next_context_menu = True
                    event.accept()
                    return
            if w._interactions.on_held(event.position()):  # copies what's selected
                self._suppress_next_context_menu = True
                event.accept()
                w.held.copy(event.globalPosition().toPoint())
                return
            w.held.clear()
            if w.childAt(event.position().toPoint()) is not None:
                return
            self._suppress_next_context_menu = True
            event.accept()
            line = w._interactions.line_at(event.position())
            if line is not None:
                menu = w.line_menu(line)
                menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
                # not `exec`: a press never waits in a menu's own event loop
                menu.popup(event.globalPosition().toPoint())
            return
        self.clear_right_press()
        if event.button() != Qt.MouseButton.LeftButton or w.locked:
            return
        self.press_left(event)

    def press_left(self, event: QMouseEvent, hit: _PointerHit | None = None) -> None:
        """Begin word selection, divider resize, or window move/resize."""
        w = self.window
        activate_caption_window(w)
        w.held.clear()  # a click elsewhere, or a drag of its own
        pos = event.position()
        hit = self.pointer_hit(pos) if hit is None else hit
        clicked = w._interactions.hoverable_line_at(hit)
        w._interactions.clicked_line = clicked.key if clicked is not None else None
        w._interactions.set_hovered_line(None)
        if hit.divider is not None and w.host is not None:
            w.host.press_divider(hit.divider, event.globalPosition())
            return
        if hit.character is not None:
            anchor = anchor_at(hit.character, w._interactions.marked(hit.character))
            if anchor is not None:
                w._gestures.press(pos, anchor)
                w._scroll.hover_hold.hold()  # pressed on its words: they stay put
                w._interactions.unhover()
                return
        if w.in_study or (w.host is not None and w.host.in_study):
            return
        if not hit.edges:
            w.setCursor(Qt.CursorShape.SizeAllCursor)
        if w.host is not None:  # a column: the joined window moves or resizes
            w.host.press(hit.edges, event.globalPosition())
            return
        w._system_move.reset(capture=not hit.edges)
        w._drag = _Drag(hit.edges, event.globalPosition(), w._place())

    def mouse_move(self, event: QMouseEvent) -> None:
        """Extend selections, forward drags, or update passive hover feedback."""
        w = self.window
        if w.locked:
            return
        w._watch.last = event.globalPosition().toPoint()
        if not event.buttons() & Qt.MouseButton.LeftButton and w._pressed():
            # macOS can lose the release. Finish before the next pointer move.
            move = w.__dict__.get("_native_system_move")
            if move is None or not move.finish_if_released():
                w.mouseReleaseEvent(event)
            return
        if not w.hovered and w._drag is None:  # its arrival lost
            if w.host is None:
                self.came_over()
            elif not w.host.dragging:
                w.host.came_over()
        if w._pressed() and (w.hovered or w.host is not None):
            w._scroll.hold_on_words(False)
        if w._selecting is not None:
            pos = event.position()
            selecting = w._gestures.extend(pos, gestures.drag_distance())
            if (
                selecting is not None
                and w.learner is not None
                and w._selection.extend(selecting, w._canvas_position(pos))
            ):
                w.setCursor(Qt.CursorShape.IBeamCursor)
            return
        if w.host is not None and w.host.dragging:
            w._interactions.clicked_line = None
            w.host.drag_to(event.globalPosition())
            return
        if w._drag is None:
            self.track_passive_pointer(event.position())
            return
        w._system_move.drag_to(event.globalPosition())

    def track_passive_pointer(self, pos: QPointF) -> None:
        """Update hold, scroll-edge hover, word hover, and resize cursor hint."""
        w = self.window
        hit = self.pointer_hit(pos)
        if w.hovered or w.host is not None:
            w._scroll.hold_on_words(hit.character is not None)
        w._scroll.update_bar_edge_hover(pos)
        w._hover(pos, hit)
        if w.resize_hint is not None and not w.locked:
            w.resize_hint.follow(pos, hit.edges)

    def mouse_double_click(self, event: QMouseEvent) -> None:
        """Select the whole word instead of repeating the initial click lookup."""
        w = self.window
        if event.button() != Qt.MouseButton.LeftButton or w.locked:
            w.mousePressEvent(event)
            return
        hit = self.pointer_hit(event.position())
        word = w._interactions.marked(hit.character)
        if word is None:
            self.press_left(event, hit)
            return
        activate_caption_window(w)
        w._gestures.end_selection()
        w._selection.hold_word(word)

    def mouse_release(self, event: QMouseEvent) -> None:
        """Finish selections, word pins, app-label clicks, and window drags."""
        if event.button() == Qt.MouseButton.RightButton:
            self._last_right_release_at = time.monotonic()
            event.accept()
            return
        w = self.window
        w._watch.last = event.globalPosition().toPoint()
        selecting = w._gestures.end_selection()
        if selecting is not None:
            if isinstance(selecting, gestures.RangeSelect):
                if selecting.across:
                    w.setCursor(Qt.CursorShape.PointingHandCursor)
                bounds = w._selection.finish(selecting, can_save=w.learner is not None)
                if bounds:
                    w.save_line(bounds[0], at=event.globalPosition().toPoint())
            elif selecting.anchor.lookup:
                gestures.pin(w, w.card, w.word_at(selecting.anchor.word))
            self.restore_pointer_after_gesture(event.position())
            return
        if w.host is not None:
            w.host.release()
            if not w.host.dragging:
                self.restore_pointer_after_gesture(event.position())
            return
        if w._system_move.moving:
            return
        drag, w._drag = w._drag, None
        self.restore_pointer_after_gesture(event.position())
        if drag is None or not drag.moved:
            if drag is not None and not drag.edges and w._band.on_label(event):
                w._popovers.pick_app()  # the strip's label: which app
            return
        self.save_drag(drag)

    def save_drag(self, drag: _Drag) -> None:
        """Persist new geometry (and preset on move) after a completed drag."""
        w = self.window
        place = w._place()
        if drag.edges:
            w.choices = replace(w.choices, geometry=place)  # the preset kept
            if self._say_resized is not None:
                self._say_resized(
                    f"caption window {w.index}", drag, place, w._minimum()
                )
        else:
            w.choices = replace(w.choices, preset=drag.snapped, geometry=place)
        w._refresh()
        w.changed.emit()

    def restore_pointer_after_gesture(self, pos: QPointF) -> None:
        """Re-hit-test hover and cursor after a selection, move, or resize."""
        w = self.window
        if w.caption_rect().contains(pos.toPoint()):
            if not w._still_over.isActive():
                self.came_over()
            w._hover(pos)
        else:
            w.unsetCursor()
            w._interactions.unhover()
            if w.hovered and w.host is None and not w._band_out.isActive():
                w._band_out.start()

    def divider(self, pos: QPointF) -> int | None:
        """Return the joined window divider index at `pos`, if any."""
        w = self.window
        if w.host is None:
            return None
        return w.host.divider_at(pos + QPointF(w.x(), w.y()))
