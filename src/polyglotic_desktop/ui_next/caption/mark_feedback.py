"""Non-blocking visual feedback and Undo pill for direct word-status toggles."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QBasicTimer, QObject, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.caption.panel_paint import bar_ink
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render.caption_layout import LaidLine
from polyglotic_desktop.ui_next.views.caption_window import LIGHT_PANEL
from polyglotic_desktop.ui_next.views.captions import Line

if TYPE_CHECKING:
    from PySide6.QtCore import QPointF, QTimerEvent

PULSE_MS = 680
FLOAT_MS = 760
DUP_MS = 650
ANIMATION_MS = max(PULSE_MS, FLOAT_MS, DUP_MS)
TICK_MS = 16
UNDO_HOLD_MS = 4500
UNDO_FADE_MS = 350


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


def _ease_out_cubic(t: float) -> float:
    clamped = max(0.0, min(1.0, t))
    return 1.0 - (1.0 - clamped) ** 3


def _undo_style(background: str) -> str:
    ink = bar_ink(background)
    if ink.light:
        surface = "rgba(255,255,255,0.96)"
        border = "rgba(20,24,32,0.16)"
        btn_bg = "rgba(20,24,32,0.08)"
        btn_hover = "rgba(20,24,32,0.14)"
    else:
        surface = "rgba(24,28,36,0.94)"
        border = "rgba(255,255,255,0.14)"
        btn_bg = "rgba(255,255,255,0.12)"
        btn_hover = "rgba(255,255,255,0.20)"
    px = style.px(12)
    return (
        f"QFrame#caption_window\\.mark_undo {{"
        f" background: {surface}; border: 1px solid {border}; border-radius: 999px; }}"
        f"QLabel {{ color: {ink.text}; font-family: {style._UI_FAMILY_CSS};"
        f" font-size: {px}px; background: transparent; border: none; }}"
        f"QPushButton {{ background: {btn_bg}; color: {ink.text};"
        f" font-family: {style._UI_FAMILY_CSS}; font-size: {px}px; font-weight: 600;"
        f" border: none; border-radius: 999px; padding: 2px 10px; }}"
        f"QPushButton:hover {{ background: {btn_hover}; }}"
    )


class UndoMarkPill(QFrame):
    """Auto-fading bottom pill confirming a word mark with one-click Undo."""

    undo_wanted = Signal()

    def __init__(self, parent: QWidget, background: str) -> None:
        super().__init__(parent)
        self.setObjectName("caption_window.mark_undo")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 5, 6, 5)
        row.setSpacing(8)
        self.message = QLabel(self)
        self.message.setObjectName("caption_window.mark_undo.label")
        row.addWidget(self.message)
        self.undo_button = QPushButton(_tr("Undo"), self)
        self.undo_button.setObjectName("caption_window.mark_undo.button")
        self.undo_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.undo_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.undo_button.clicked.connect(self.undo_wanted.emit)
        row.addWidget(self.undo_button)
        self._effect = QGraphicsOpacityEffect(self)
        self._effect.setOpacity(1.0)
        self.setGraphicsEffect(self._effect)
        self.restyle(background)
        self.hide()

    def restyle(self, background: str) -> None:
        sheet = _undo_style(background)
        if self.styleSheet() != sheet:
            self.setStyleSheet(sheet)
        self.adjustSize()

    def show_message(self, word: str, *, known: bool) -> None:
        template = (
            _tr('Marked "{word}" known') if known else _tr('Marked "{word}" unknown')
        )
        self.message.setText(template.format(word=word))
        self._effect.setOpacity(1.0)
        self.adjustSize()
        self.show()
        self.raise_()

    def set_opacity(self, alpha: float) -> None:
        self._effect.setOpacity(max(0.0, min(1.0, alpha)))


@dataclass(frozen=True, slots=True)
class ActiveMark:
    line_key: int
    row_index: int
    start: int
    end: int
    word: str
    known: bool
    started_at: float


def _word_rects_in_line(
    laid: LaidLine, at: QPointF, row_index: int, start: int, end: int
) -> list[QRectF]:
    found: list[QRectF] = []
    for row in laid.rows:
        if row.index != row_index:
            continue
        for rect in row.rectangles(start, end):
            found.append(rect.translated(at.x(), at.y() + row.top))
    return found


def _duplicate_rects(
    placed: Sequence[tuple[Line, LaidLine, QRectF]],
    active: ActiveMark,
) -> list[QRectF]:
    if not active.word:
        return []
    found: list[QRectF] = []
    needle = active.word
    for line, laid, box in placed:
        at = box.topLeft()
        for row in laid.rows:
            if row.row.kind is not RowKind.ORIGINAL:
                continue
            text = row.row.text
            pos = 0
            while (hit := text.find(needle, pos)) != -1:
                end = hit + len(needle)
                if (line.key, row.index, hit, end) != (
                    active.line_key,
                    active.row_index,
                    active.start,
                    active.end,
                ):
                    for rect in row.rectangles(hit, end):
                        found.append(rect.translated(at.x(), at.y() + row.top))
                pos = end
    return found


class MarkFeedback(QObject):
    """Drives word glow, duplicate shimmer, float pill, and Undo pill."""

    def __init__(
        self,
        parent: QWidget,
        *,
        canvas: QWidget,
        clock: Callable[[], float],
        reduced_motion: Callable[[], bool],
        background: Callable[[], str],
        on_undo: Callable[[], object],
    ) -> None:
        super().__init__(parent)
        self._canvas = canvas
        self._clock = clock
        self._reduced_motion = reduced_motion
        self._background = background
        self._active: ActiveMark | None = None
        self._undo_started_at: float | None = None
        self._timer = QBasicTimer()
        self.undo_pill = UndoMarkPill(parent, background())
        self.undo_pill.undo_wanted.connect(lambda: self._handle_undo(on_undo))

    def _handle_undo(self, on_undo: Callable[[], object]) -> None:
        on_undo()
        self.dismiss_undo()

    @property
    def animating(self) -> bool:
        return self._active is not None

    @property
    def undo_visible(self) -> bool:
        return self.undo_pill.isVisible()

    def restyle(self, background: str) -> None:
        if not self.undo_pill.isVisible():
            return
        self.undo_pill.restyle(background)
        self.place_undo()

    def place_undo(self) -> None:
        if not self.undo_pill.isVisible():
            return
        parent = self.parent()
        assert isinstance(parent, QWidget)
        self.undo_pill.adjustSize()
        size = self.undo_pill.size()
        x = max(8, (parent.width() - size.width()) // 2)
        y = max(8, parent.height() - size.height() - 10)
        self.undo_pill.move(x, y)

    def dismiss_undo(self) -> None:
        self._undo_started_at = None
        self.undo_pill.hide()
        self._maybe_stop_timer()

    def stop(self) -> None:
        self._active = None
        self._undo_started_at = None
        self._timer.stop()
        self.undo_pill.hide()

    def trigger(
        self,
        line_key: int,
        row_index: int,
        start: int,
        end: int,
        word: str,
        *,
        known: bool,
    ) -> None:
        now = self._clock()
        self._undo_started_at = now
        self.undo_pill.restyle(self._background())
        self.undo_pill.show_message(word, known=known)
        self.place_undo()
        if self._reduced_motion():
            self._active = None
        else:
            self._active = ActiveMark(line_key, row_index, start, end, word, known, now)
            self._canvas.update()
        self._schedule_timer(now)

    def _schedule_timer(self, now: float) -> None:
        if self._active is not None:
            self._timer.start(TICK_MS, self)
            return
        if self._undo_started_at is None:
            self._timer.stop()
            return
        undo_ms = (now - self._undo_started_at) * 1000.0
        fade_start = UNDO_HOLD_MS - UNDO_FADE_MS
        if not self._reduced_motion() and UNDO_FADE_MS > 0 and undo_ms < fade_start:
            self._timer.start(max(1, round(fade_start - undo_ms)), self)
        elif not self._reduced_motion() and UNDO_FADE_MS > 0 and undo_ms < UNDO_HOLD_MS:
            self._timer.start(TICK_MS, self)
        elif undo_ms < UNDO_HOLD_MS:
            self._timer.start(max(1, round(UNDO_HOLD_MS - undo_ms)), self)
        else:
            self._timer.stop()

    def _maybe_stop_timer(self) -> None:
        if self._active is None and self._undo_started_at is None:
            self._timer.stop()

    def step(self) -> None:
        now = self._clock()
        if self._active is not None:
            elapsed_ms = (now - self._active.started_at) * 1000.0
            if elapsed_ms >= ANIMATION_MS:
                self._active = None
            self._canvas.update()
        if self._undo_started_at is not None:
            undo_ms = (now - self._undo_started_at) * 1000.0
            if undo_ms >= UNDO_HOLD_MS:
                self.dismiss_undo()
            elif (
                not self._reduced_motion()
                and UNDO_FADE_MS > 0
                and undo_ms >= UNDO_HOLD_MS - UNDO_FADE_MS
            ):
                remain = (UNDO_HOLD_MS - undo_ms) / UNDO_FADE_MS
                self.undo_pill.set_opacity(remain)
        self._schedule_timer(now)

    def timerEvent(self, event: QTimerEvent) -> None:
        if event.timerId() == self._timer.timerId():
            self.step()
            return
        super().timerEvent(event)

    def paint(
        self,
        painter: QPainter,
        placed: Sequence[tuple[Line, LaidLine, QRectF]],
    ) -> None:
        active = self._active
        if active is None:
            return
        elapsed_ms = max(0.0, (self._clock() - active.started_at) * 1000.0)
        if elapsed_ms >= ANIMATION_MS:
            return
        light = self._background() == LIGHT_PANEL
        origin_rects: list[QRectF] = []
        for line, laid, box in placed:
            if line.key == active.line_key:
                origin_rects = _word_rects_in_line(
                    laid, box.topLeft(), active.row_index, active.start, active.end
                )
                break
        if not origin_rects:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        # Duplicate shimmer across other visible occurrences (650 ms ease-out).
        if elapsed_ms < DUP_MS:
            dup_t = elapsed_ms / DUP_MS
            dup_alpha = round(62 * (1.0 - _ease_out_cubic(dup_t)))
            if dup_alpha > 0:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(124, 156, 255, dup_alpha))
                for rect in _duplicate_rects(placed, active):
                    painter.drawRoundedRect(rect.adjusted(-1, -1, 1, 1), 4.0, 4.0)

        # Primary word pulse glow (680 ms cubic ease-out).
        if elapsed_ms < PULSE_MS:
            pulse_t = _ease_out_cubic(elapsed_ms / PULSE_MS)
            base_rgb = (74, 222, 128) if active.known else (255, 138, 122)
            if light and not active.known:
                base_rgb = (200, 55, 45)
            fill_alpha = round((72 if active.known else 68) * (1.0 - pulse_t))
            ring_alpha = round(140 * (1.0 - pulse_t))
            spread = 1.0 + 6.0 * pulse_t
            painter.setBrush(QColor(*base_rgb, fill_alpha))
            pen = QPen(QColor(*base_rgb, ring_alpha))
            pen.setWidthF(1.2)
            painter.setPen(pen)
            for rect in origin_rects:
                painter.drawRoundedRect(
                    rect.adjusted(-spread, -spread * 0.5, spread, spread * 0.5),
                    6.0,
                    6.0,
                )

        # Floating micro-pill: ✓ Known / • Unknown (760 ms floatUpFade).
        if elapsed_ms < FLOAT_MS:
            raw_t = elapsed_ms / FLOAT_MS
            if raw_t < 0.2:
                opacity = raw_t / 0.2
            elif raw_t > 0.75:
                opacity = max(0.0, (1.0 - raw_t) / 0.25)
            else:
                opacity = 1.0
            dy = 4.0 - 18.0 * _ease_out_cubic(raw_t)
            label = _tr("✓ Known") if active.known else _tr("• Unknown")
            font = style.ui_font()
            font.setPixelSize(max(10, style.px(11)))
            font.setBold(True)
            painter.setFont(font)
            metrics = QFontMetricsF(font)
            pill_w = metrics.horizontalAdvance(label) + 14.0
            pill_h = metrics.height() + 4.0
            anchor = origin_rects[0]
            px = max(
                2.0,
                min(
                    float(self._canvas.width()) - pill_w - 2.0,
                    anchor.center().x() - pill_w / 2.0,
                ),
            )
            py = max(2.0, anchor.top() - pill_h - 4.0 + dy)
            if light:
                bg = QColor("#ecfdf3" if active.known else "#fef2f2")
                fg = QColor("#15803d" if active.known else "#c8372d")
                bd = (
                    QColor(21, 128, 61, 90) if active.known else QColor(200, 55, 45, 90)
                )
            else:
                bg = QColor("#143624" if active.known else "#3b1919")
                fg = QColor("#6ee7a8" if active.known else "#ff9f92")
                bd = (
                    QColor(110, 231, 168, 115)
                    if active.known
                    else QColor(255, 159, 146, 115)
                )
            bg.setAlphaF(opacity)
            fg.setAlphaF(opacity)
            bd.setAlphaF(bd.alphaF() * opacity)
            painter.setBrush(bg)
            pen = QPen(bd)
            pen.setWidthF(1.0)
            painter.setPen(pen)
            pill = QRectF(px, py, pill_w, pill_h)
            painter.drawRoundedRect(pill, pill_h / 2.0, pill_h / 2.0)
            painter.setPen(fg)
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, label)

        painter.restore()
