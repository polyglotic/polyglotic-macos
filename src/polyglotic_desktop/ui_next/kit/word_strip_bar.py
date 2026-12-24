"""Painted word-selection bar with drag handles and edge autoscroll for Save Strip."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Literal

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QTouchEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.save_strip import SaveStripState, StripWord

if TYPE_CHECKING:
    from PySide6.QtGui import QHideEvent, QMouseEvent, QPaintEvent, QResizeEvent
    from PySide6.QtWidgets import QScrollArea

_HANDLE_COLOR_DARK = "#ff6fa5"
_HANDLE_COLOR_LIGHT = "#c2185b"
_WORD_GAP_X = 7.0
_ROW_GAP_Y = 8.0
_VISIBLE_ROWS = 3  # One row for the selection and one for each neighbour.
_HANDLE_WIDTH = 4.0
_HANDLE_GRAB_PAD = 14.0
_BREAK_WIDTH = 1.0
_BREAK_PAD = 6.0
_AUTOSCROLL_INTERVAL_MS = 50
_EDGE_ZONE_PX = 24.0
_MIN_SCROLL_STEP_PX = 4
_MAX_SCROLL_STEP_PX = 16
_EXPAND_COOLDOWN_SEC = 0.28


def edge_autoscroll_step(
    y: float,
    height: float,
    *,
    edge_px: float = _EDGE_ZONE_PX,
    min_step: int = _MIN_SCROLL_STEP_PX,
    max_step: int = _MAX_SCROLL_STEP_PX,
) -> int:
    """Return a bounded vertical scroll step (px/tick) for a viewport-relative y."""
    zone = min(edge_px, height / 2.0) if height > 0.0 and edge_px > 0.0 else 0.0
    if zone <= 0.0:
        return 0
    if y < zone:
        return -(min_step + round(min(1.0, (zone - y) / zone) * (max_step - min_step)))
    if y > height - zone:
        return min_step + round(
            min(1.0, (y - (height - zone)) / zone) * (max_step - min_step)
        )
    return 0


def _bounds_key(state: SaveStripState) -> tuple[int, int, int, int]:
    s, e = state.start_word, state.end_word
    return (s.line_key, s.word_index, e.line_key, e.word_index)


class _WordStripBar(QWidget):
    """Painted word strip with 1-caption context, caption breaks, and drag handles."""

    range_changed = Signal()
    drag_finished = Signal()

    def __init__(self, state: SaveStripState, scroll: QScrollArea) -> None:
        super().__init__(scroll)
        self._scroll = scroll
        self.state = state
        self.setObjectName("save_strip.words")
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self._word_rects: list[tuple[StripWord, QRectF]] = []
        self._break_rects: list[QRectF] = []
        self._start_handle = self._end_handle = QRectF()
        self._dragging: Literal["start", "end"] | None = None
        self._drag_context_range: tuple[int, int] | None = None
        self._drag_vp_pos: QPointF | None = None
        self._last_context_expand = float("-inf")
        self._monotonic: Callable[[], float] = time.monotonic
        self._autoscroll_timer = QTimer(self)
        self._autoscroll_timer.setInterval(_AUTOSCROLL_INTERVAL_MS)
        self._autoscroll_timer.timeout.connect(self._on_autoscroll_tick)
        self._bounds = _bounds_key(state)
        self._focus_start = False
        self._font_cache: (
            tuple[tuple[str, int, int], QFont, QFontMetricsF, float] | None
        ) = None
        self._word_widths: dict[str, float] = {}
        self._layout_key: tuple[int, int, int, tuple[str, int, int], int] | None = None

    def _font_metrics(
        self,
    ) -> tuple[tuple[str, int, int], QFont, QFontMetricsF, float]:
        font, px = self.font(), style.px(16)
        key = (font.family(), px, int(QFont.Weight.Medium))
        if self._font_cache is not None and self._font_cache[0] == key:
            return self._font_cache
        word_font = QFont(font)
        word_font.setPixelSize(px)
        word_font.setWeight(QFont.Weight.Medium)
        fm = QFontMetricsF(word_font)
        h = max(float(style.px(28)), fm.height() + 8.0)
        self._font_cache = (key, word_font, fm, h)
        self._word_widths.clear()
        return self._font_cache

    def _update_handles(self, ctx_start: int) -> None:
        self._start_handle = self._end_handle = QRectF()
        rects = self._word_rects
        for attr, idx, offset in (
            ("_start_handle", self.state.start, -_WORD_GAP_X),
            ("_end_handle", self.state.end, 3.0),
        ):
            pos = idx - ctx_start
            if 0 <= pos < len(rects) and rects[pos][0].index == idx:
                r = rects[pos][1]
                hx = (r.left() if offset < 0 else r.right()) + offset
                setattr(
                    self,
                    attr,
                    QRectF(hx, r.top() - 2.0, _HANDLE_WIDTH, r.height() + 4.0),
                )

    def _relayout(self) -> bool:
        ctx_start, ctx_end = self._drag_context_range or self.state.context_range()
        font_key, _, fm, line_h = self._font_metrics()
        layout_key = (ctx_start, ctx_end, self.width(), font_key, self.state.version)
        height_changed = False
        if layout_key != self._layout_key or not self._word_rects:
            self._word_rects.clear()
            self._break_rects.clear()
            words = self.state.words[ctx_start : ctx_end + 1]
            min_h = round(26 + line_h)
            max_h = round(26 + line_h + (_VISIBLE_ROWS - 1) * (line_h + _ROW_GAP_Y))
            if self._scroll.minimumHeight() != min_h:
                self._scroll.setMinimumHeight(min_h)
                height_changed = True
            if self._scroll.maximumHeight() != max_h:
                self._scroll.setMaximumHeight(max_h)
                height_changed = True
            widths = self._word_widths
            x, y, max_x = 12.0, 12.0, self.width() - 12.0
            for pos, word in enumerate(words):
                if pos > 0 and word.line_index != words[pos - 1].line_index:
                    if x + _BREAK_PAD * 2 + _BREAK_WIDTH > max_x:
                        x, y = 12.0, y + line_h + _ROW_GAP_Y
                    self._break_rects.append(
                        QRectF(x + _BREAK_PAD, y + 4.0, _BREAK_WIDTH, line_h - 8.0)
                    )
                    x += _BREAK_PAD * 2 + _BREAK_WIDTH
                if (w_width := widths.get(word.text)) is None:
                    w_width = widths[word.text] = max(
                        14.0, fm.horizontalAdvance(word.text) + 8.0
                    )
                if x + w_width > max_x and x > 12.0:
                    x, y = 12.0, y + line_h + _ROW_GAP_Y
                # Handles occupy the gaps so moving either one never rewraps a word.
                self._word_rects.append((word, QRectF(x, y, w_width, line_h)))
                x += w_width + _WORD_GAP_X
            new_min_h = round(y + line_h + 14.0)
            if self.minimumHeight() != new_min_h:
                self.setMinimumHeight(new_min_h)
                height_changed = True
            self._layout_key = layout_key
        self._update_handles(ctx_start)
        bounds = _bounds_key(self.state)
        if bounds != self._bounds:
            self._focus_start = bounds[:2] != self._bounds[:2]
            self._bounds = bounds
        if self._dragging is None:
            focus = self._start_handle.united(self._end_handle)
            if focus.height() + _ROW_GAP_Y > self._scroll.viewport().height():
                focus = self._start_handle if self._focus_start else self._end_handle
            self._scroll.ensureVisible(
                0,
                round(focus.center().y()),
                0,
                round((focus.height() + _ROW_GAP_Y) / 2),
            )
        self.update()
        return height_changed

    def sizeHint(self) -> QSize:
        return QSize(320, self._scroll.maximumHeight())

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._relayout()

    def _hit_handle(self, pos: QPointF) -> Literal["start", "end"] | None:
        sides: tuple[tuple[Literal["start", "end"], QRectF], ...] = (
            ("start", self._start_handle),
            ("end", self._end_handle),
        )
        hits = [
            (abs(pos.x() - h.center().x()), side)
            for side, h in sides
            if h.adjusted(-_HANDLE_GRAB_PAD, -10.0, _HANDLE_GRAB_PAD, 10.0).contains(
                pos
            )
        ]
        return min(hits)[1] if hits else None

    def _nearest_word(self, pos: QPointF) -> StripWord | None:
        best: tuple[float, StripWord] | None = None
        for word, rect in self._word_rects:
            if rect.contains(pos):
                return word
            dy = max(rect.top() - pos.y(), 0.0, pos.y() - rect.bottom())
            dx = max(rect.left() - pos.x(), 0.0, pos.x() - rect.right())
            dist = dy * 1000.0 + dx
            if best is None or dist < best[0]:
                best = (dist, word)
        return best[1] if best is not None else None

    def _map_viewport(self, pos: QPointF, *, to_viewport: bool) -> QPointF:
        vp = self._scroll.viewport()
        if self.parentWidget() is vp:
            sign = 1.0 if to_viewport else -1.0
            return QPointF(pos.x() + sign * self.x(), pos.y() + sign * self.y())
        mapped = (
            vp.mapFrom(self, pos.toPoint())
            if to_viewport
            else vp.mapTo(self, pos.toPoint())
        )
        return QPointF(mapped)

    def _to_viewport_pos(self, pos: QPointF) -> QPointF:
        return self._map_viewport(pos, to_viewport=True)

    def _from_viewport_pos(self, vp_pos: QPointF) -> QPointF:
        return self._map_viewport(vp_pos, to_viewport=False)

    def _stop_autoscroll(self) -> None:
        if self._autoscroll_timer.isActive():
            self._autoscroll_timer.stop()
        self._drag_vp_pos = None

    def _sync_autoscroll_timer(self) -> None:
        if self._dragging is None or self._drag_vp_pos is None:
            self._stop_autoscroll()
            return
        step = edge_autoscroll_step(
            self._drag_vp_pos.y(), float(self._scroll.viewport().height())
        )
        if step == 0:
            if self._autoscroll_timer.isActive():
                self._autoscroll_timer.stop()
        elif not self._autoscroll_timer.isActive():
            self._last_context_expand = self._monotonic()
            self._autoscroll_timer.start()

    def _sync_scroll_anchor(
        self,
        anchor_key: tuple[int, int] | None,
        anchor_top: float | None,
        old_val: int,
        old_min_h: int,
    ) -> None:
        vp_h, new_min_h = self._scroll.viewport().height(), self.minimumHeight()
        if new_min_h > self.height():
            self.resize(self.width(), max(new_min_h, vp_h))
        vbar = self._scroll.verticalScrollBar()
        if vbar.maximum() < (target_max := max(0, new_min_h - vp_h)):
            vbar.setMaximum(target_max)
        delta = 0
        if anchor_key is not None and anchor_top is not None:
            delta = next(
                (
                    round(r.top() - anchor_top)
                    for w, r in self._word_rects
                    if (w.line_key, w.word_index) == anchor_key
                ),
                0,
            )
        if (delta := delta or max(0, new_min_h - old_min_h)) > 0:
            vbar.setValue(old_val + delta)

    def _set_bound(self, word_index: int) -> None:
        changed = (
            self.state.set_start(word_index)
            if self._dragging == "start"
            else self.state.set_end(word_index)
        )
        if changed:
            self.range_changed.emit()

    def _expand_drag_context(self, direction: int) -> bool:
        if direction < 0:
            if self._dragging != "start" or not self.state.can_add_prev_line:
                return False
            anchor_key: tuple[int, int] | None = None
            anchor_top: float | None = None
            if self._word_rects:
                w0, r0 = self._word_rects[0]
                anchor_key, anchor_top = (w0.line_key, w0.word_index), r0.top()
            old_val = self._scroll.verticalScrollBar().value()
            old_min_h = self.minimumHeight()
        elif self._dragging != "end" or not self.state.can_add_next_line:
            return False
        old_ctx = self._drag_context_range or self.state.context_range()
        loaded, new_ctx = self.state.ensure_context(), self.state.context_range()
        if not loaded and new_ctx == old_ctx:
            return False
        self._drag_context_range = new_ctx
        self.range_changed.emit()
        if direction < 0:
            self._sync_scroll_anchor(anchor_key, anchor_top, old_val, old_min_h)
        return True

    def _on_autoscroll_tick(self) -> None:
        if self._dragging is None or self._drag_vp_pos is None:
            self._stop_autoscroll()
            return
        vp_pos = self._drag_vp_pos
        step = edge_autoscroll_step(vp_pos.y(), float(self._scroll.viewport().height()))
        if step == 0:
            self._autoscroll_timer.stop()
            return
        vbar = self._scroll.verticalScrollBar()
        vbar.setValue(vbar.value() + step)
        at_edge = (step < 0 and vbar.value() == vbar.minimum()) or (
            step > 0 and vbar.value() == vbar.maximum()
        )
        if (word := self._nearest_word(self._from_viewport_pos(vp_pos))) is not None:
            self._set_bound(word.index)
        if (
            at_edge
            and (now := self._monotonic()) - self._last_context_expand
            >= _EXPAND_COOLDOWN_SEC
            and self._expand_drag_context(-1 if step < 0 else 1)
        ):
            self._last_context_expand = now

    def _begin_drag(self, pos: QPointF) -> bool:
        self._dragging = self._hit_handle(pos)
        if self._dragging is None:
            return False
        self._drag_context_range = self.state.context_range()
        self._drag_vp_pos = self._to_viewport_pos(pos)
        self._last_context_expand = self._monotonic()
        return True

    def _end_drag(self) -> None:
        self._stop_autoscroll()
        self._dragging = self._drag_context_range = None
        self.state.ensure_context()
        self.drag_finished.emit()

    def _apply_drag(self, pos: QPointF) -> None:
        self._drag_vp_pos = self._to_viewport_pos(pos)
        if (word := self._nearest_word(pos)) is not None:
            self._set_bound(word.index)
        self._sync_autoscroll_timer()

    def hideEvent(self, event: QHideEvent) -> None:
        self._stop_autoscroll()
        super().hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        pos = event.position()
        if self._begin_drag(pos):
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            event.accept()
            return
        word = self._nearest_word(pos)
        if word is not None:
            if (word.index < self.state.start and self.state.set_start(word.index)) or (
                word.index > self.state.end and self.state.set_end(word.index)
            ):
                self.state.ensure_context()
                self.range_changed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pos = event.position()
        if self._dragging is not None:
            self._apply_drag(pos)
            event.accept()
            return
        self.setCursor(
            Qt.CursorShape.SizeHorCursor
            if self._hit_handle(pos) is not None
            else Qt.CursorShape.ArrowCursor
        )
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging is not None and event.button() == Qt.MouseButton.LeftButton:
            self._end_drag()
            self.unsetCursor()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def event(self, event: QEvent) -> bool:
        if isinstance(event, QTouchEvent):
            if event.type() in (QEvent.Type.TouchEnd, QEvent.Type.TouchCancel):
                if self._dragging:
                    self._end_drag()
            elif event.points():
                pos = event.points()[0].position()
                if event.type() == QEvent.Type.TouchBegin:
                    self._begin_drag(pos)
                elif self._dragging:
                    self._apply_drag(pos)
            event.accept()
            return True
        return super().event(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        theme = style.current()
        dark = QColor(theme["SURFACE"]).lightness() < 128
        text_color = QColor(theme["TEXT"])
        out_color = QColor(text_color)
        out_color.setAlphaF(0.38)
        in_bg = QColor(255, 255, 255, 34) if dark else QColor(0, 0, 0, 20)
        brk_color = QColor(255, 255, 255, 90) if dark else QColor(0, 0, 0, 64)
        handle_color = QColor(_HANDLE_COLOR_DARK if dark else _HANDLE_COLOR_LIGHT)
        ring_color = QColor(theme["SURFACE"])
        painter.setFont(self._font_metrics()[1])
        for brk in self._break_rects:
            painter.fillRect(brk, brk_color)
        for word, rect in self._word_rects:
            if self.state.start <= word.index <= self.state.end:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(in_bg)
                painter.drawRoundedRect(rect, 5.0, 5.0)
                painter.setPen(text_color)
            else:
                painter.setPen(out_color)
            painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, word.text)
        for handle, is_start in ((self._start_handle, True), (self._end_handle, False)):
            if handle.isNull():
                continue
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(handle_color)
            painter.drawRoundedRect(handle, 2.0, 2.0)
            cx = handle.center().x()
            cy = handle.top() - 3.0 if is_start else handle.bottom() + 3.0
            painter.setPen(QPen(ring_color, 2.0))
            painter.drawEllipse(QPointF(cx, cy), 5.5, 5.5)
        painter.end()
