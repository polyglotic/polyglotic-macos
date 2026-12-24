"""Live session return strips in the main window (sidebar + top bar)."""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from functools import partial

from PySide6.QtCore import QEvent, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QCloseEvent,
    QColor,
    QFocusEvent,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QGuiApplication,
    QHideEvent,
    QPainter,
    QPaintEvent,
    QPen,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QMenu,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QStyleOptionToolButton,
    QStylePainter,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.core.shared.tunables import tunable
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import WrapButton
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.kit.glyphs import paint as paint_glyph
from polyglotic_desktop.ui_next.views.contrast import readable_on

SIDEBAR_LIVE_DOT_PX = 7
"""Logical pixels (range 5–10) for the live indicator dot on the sidebar strip."""

LIVE_DOT_PULSE_MS = tunable(
    "live_strip.pulse_interval_ms",
    60,
    "ms",
    (33, 120),
    source="smooth low-CPU repaint cadence for the live indicator pulse",
)
LIVE_DOT_PULSE_SEC = tunable(
    "live_strip.pulse_period_sec",
    2.0,
    "seconds",
    (1.0, 4.0),
    source="calm breathing period for the live indicator glow",
)
LIVE_DOT_HALO_SCALE = tunable(
    "live_strip.halo_scale",
    2.3,
    "ratio",
    (1.4, 3.0),
    source="outer glow diameter relative to the live dot diameter",
)


def live_pulse_phase(seconds: float) -> float:
    """Smooth breathing phase in [0.0, 1.0] for the live dot glow."""
    return 0.5 - 0.5 * math.cos(2.0 * math.pi * seconds / LIVE_DOT_PULSE_SEC.value)


def _tr(text: str) -> str:
    return QApplication.translate("MainWindow", text)


def _trn(text: str, n: int) -> str:
    return QApplication.translate("MainWindow", text, None, n)


def _os_reduced_motion() -> bool:
    """Whether the OS reduced-motion accessibility preference is active."""
    hints = QGuiApplication.styleHints()
    if hints is None or not hasattr(hints, "accessibility"):
        return False
    acc = hints.accessibility()
    return (
        acc is not None and acc.motionPreference() == Qt.MotionPreference.ReducedMotion
    )


class _LiveDotPulse(QObject):
    """Lifecycle-safe pulse timer for live indicators (never ticks while hidden)."""

    def __init__(self, target: QWidget) -> None:
        super().__init__(target)
        self._target = target
        self._timer = QTimer(self)
        self._timer.setInterval(LIVE_DOT_PULSE_MS.value)
        self._timer.timeout.connect(self._tick)
        self._started = 0.0
        self.phase = 0.5
        self.reduced_motion = False

    @property
    def active(self) -> bool:
        return self._timer.isActive()

    def _reduced_motion_active(self) -> bool:
        return bool(self.reduced_motion or _os_reduced_motion())

    def set_reduced_motion(self, on: bool) -> None:
        self.reduced_motion = on
        self.sync(self._target.isVisible())

    def sync(self, visible: bool) -> None:
        if visible and not self._reduced_motion_active():
            if not self._timer.isActive():
                self._started = time.monotonic()
                self._timer.start()
        else:
            self.stop()

    def stop(self) -> None:
        if self._timer.isActive():
            self._timer.stop()
        self.phase = 0.5

    def _tick(self) -> None:
        if not self._target.isVisible():
            self.stop()
            return
        if self._reduced_motion_active():
            self.stop()
        else:
            self.phase = live_pulse_phase(time.monotonic() - self._started)
        self._target.update()


def _paint_live_dot(
    painter: QPainter,
    cx: float,
    cy: float,
    dot: float,
    theme: style.Theme,
    pulse: float,
) -> None:
    """Draw a glowing green live dot with a subtle breathing halo."""
    color = QColor(theme["SUCCESS"])
    halo = dot * (1.25 + (LIVE_DOT_HALO_SCALE.value - 1.25) * pulse)
    color.setAlphaF(0.14 + 0.30 * pulse)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawEllipse(QRectF(cx - halo / 2.0, cy - halo / 2.0, halo, halo))
    color.setAlphaF(0.86 + 0.14 * pulse)
    painter.setBrush(color)
    painter.drawEllipse(QRectF(cx - dot / 2.0, cy - dot / 2.0, dot, dot))


class _StripStopButton(QToolButton):
    """Compact trailing stop control on a sidebar live strip."""

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(name)
        self.setProperty("liveStop", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        label = _tr("Stop captioning")
        self.setAccessibleName(label)
        self.setToolTip(label)

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionToolButton()
        self.initStyleOption(option)
        bevel = QStylePainter(self)
        bevel.drawPrimitive(QStyle.PrimitiveElement.PE_PanelButtonTool, option)
        bevel.end()

        theme = style.current()
        surface = theme["SURFACE_2"] if theme.dark else theme["SIDEBAR"]
        ink_hex = (
            readable_on(theme["DANGER"], surface)
            if (self.underMouse() or self.isDown())
            else readable_on(theme["TEXT_DIM"], surface)
        )
        size = float(style.px(13))
        rect = QRectF(
            (self.width() - size) / 2.0, (self.height() - size) / 2.0, size, size
        )
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_glyph(painter, Glyph.STOP, rect, QColor(ink_hex))


class LiveStopButton(QPushButton):
    """Compact Stop captioning button used in the live bar and Study header."""

    def __init__(
        self, object_name: str, label: str, tip: str, parent: QWidget | None = None
    ) -> None:
        super().__init__(label, parent)
        self.setObjectName(object_name)
        self.setProperty("liveBarStop", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName(tip)
        self.setToolTip(tip)

    def _label_font(self) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(style.px(12))
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def sizeHint(self) -> QSize:
        metrics = QFontMetrics(self._label_font())
        text = self.text().replace("&&", "&")
        width = (
            style.px(10) * 2
            + style.px(12)
            + style.px(5)
            + metrics.horizontalAdvance(text)
            + 2
        )
        return QSize(width, max(style.px(26), metrics.height() + style.px(8)))

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        bevel = QStylePainter(self)
        bevel.drawControl(QStyle.ControlElement.CE_PushButtonBevel, option)
        bevel.end()

        theme = style.current()
        surface = theme["SURFACE_2"] if theme.dark else theme["SURFACE"]
        font = self._label_font()
        text = self.text().replace("&&", "&")
        glyph_px, gap = float(style.px(12)), float(style.px(5))
        text_w = QFontMetrics(font).horizontalAdvance(text)
        start_x = max(
            float(style.px(8)), (self.width() - (glyph_px + gap + text_w)) / 2.0
        )

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
            paint_glyph(
                painter,
                Glyph.STOP,
                QRectF(start_x, (self.height() - glyph_px) / 2.0, glyph_px, glyph_px),
                QColor(readable_on(theme["DANGER"], surface)),
            )
            painter.setFont(font)
            painter.setPen(QColor(readable_on(theme["TEXT"], surface)))
            painter.drawText(
                QRectF(
                    start_x + glyph_px + gap, 0.0, text_w + 2.0, float(self.height())
                ),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                text,
            )


class SidebarStartCaptionsButton(WrapButton):
    """Idle sidebar primary tile above Home that starts PC/Mac captions."""

    def __init__(self) -> None:
        super().__init__()
        self._tab_focused = False
        self._compact = False
        self.setObjectName("sidebar.start_captions")
        self.setProperty("startCaptions", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        label = _tr("Start captions")
        source = pc_or_mac(
            _tr("Everything the PC plays"), _tr("Everything the Mac plays")
        )
        self._full_text = style.button_text(label)
        self.setText(self._full_text)
        self.setAccessibleName(f"{label} — {source}")
        self.setToolTip(_tr("Start captions: {source}").format(source=source))

    def set_compact(self, compact: bool) -> None:
        """Switch between the full sidebar tile and a centered icon-only button."""
        self._compact = compact
        self.setText("" if compact else self._full_text)
        self.updateGeometry()
        self.update()

    def focusInEvent(self, event: QFocusEvent) -> None:
        super().focusInEvent(event)
        self._tab_focused = event.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        self.update()

    def focusOutEvent(self, event: QFocusEvent) -> None:
        super().focusOutEvent(event)
        if self._tab_focused:
            self._tab_focused = False
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        theme = style.current()
        body_h = self.height() - 8
        size = float(style.px(11))
        surface = theme["SURFACE_2"] if theme.dark else theme["SIDEBAR"]
        ink = QColor(readable_on(theme["SUCCESS"], surface))
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            left = (self.width() - size) / 2.0 if self._compact else size
            paint_glyph(
                painter,
                Glyph.PLAY,
                QRectF(left, (body_h - size) / 2.0, size, size),
                ink,
            )
            if self._tab_focused and self.hasFocus():
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor(theme["FOCUS"]), 1.0))
                painter.drawRoundedRect(
                    QRectF(
                        0.5, 0.5, max(0.0, self.width() - 1.0), max(0.0, body_h - 1.0)
                    ),
                    8.0,
                    8.0,
                )


class SidebarLiveStrip(WrapButton):
    """Status strip above Home while captioning; hidden when idle."""

    stop_wanted = Signal(str)

    def __init__(self, name: str) -> None:
        super().__init__()
        self.source_key = ""
        self.stop_key: str | None = None
        self._compact = False
        self._full_text = ""
        self.setObjectName(name)
        self.setProperty("liveStrip", True)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pulse = _LiveDotPulse(self)
        self.stop_button = _StripStopButton(f"{name}.stop", self)
        self.stop_button.clicked.connect(
            lambda: self.stop_wanted.emit(
                self.source_key if self.stop_key is None else self.stop_key
            )
        )
        self._position_stop()
        self.hide()

    def set_compact(self, compact: bool) -> None:
        """Switch between the full status strip and a centered pulsing live dot."""
        self._compact = compact
        super().setText("" if compact else self._full_text)
        self.stop_button.setVisible(not compact)
        self.updateGeometry()
        self.update()

    def setText(self, text: str) -> None:
        self._full_text = text
        super().setText("" if self._compact else text)

    def _position_stop(self) -> None:
        size = style.px(22)
        margin = style.px(7)
        body_h = max(size, self.height() - 8)
        x = max(0, self.width() - margin - size)
        y = max(0, (body_h - size) // 2)
        self.stop_button.setGeometry(x, y, size, size)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_stop()

    @property
    def pulsing(self) -> bool:
        return self._pulse.active

    @property
    def pulse_phase(self) -> float:
        return self._pulse.phase

    def set_reduced_motion(self, on: bool) -> None:
        self._pulse.set_reduced_motion(on)
        self.update()

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._pulse.sync(True)
        self.updateGeometry()

    def hideEvent(self, event: QHideEvent) -> None:
        self._pulse.stop()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._pulse.stop()
        super().closeEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        dot = max(SIDEBAR_LIVE_DOT_PX, round(SIDEBAR_LIVE_DOT_PX * style.text_scale()))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self.width() / 2.0 if self._compact else style.px(12) + dot / 2.0
        _paint_live_dot(
            painter,
            cx,
            (self.height() - 8) / 2.0,
            float(dot),
            style.current(),
            self._pulse.phase,
        )
        painter.end()


class LiveSessionBar(QPushButton):
    """Top live bar shown on non-session pages while a session runs."""

    source_chosen = Signal(str)
    stop_wanted = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("main_window.live_bar")
        self.setProperty("liveBar", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._entries: tuple[tuple[str, str], ...] = ()
        self._pulse = _LiveDotPulse(self)
        self.stop_button = LiveStopButton(
            "main_window.live_bar.stop",
            _tr("Stop"),
            _tr("Stop captioning"),
            self,
        )
        self.stop_button.clicked.connect(self.stop_wanted.emit)
        self.clicked.connect(self._activated)
        self._position_stop()
        self.hide()

    def _bar_font(self, size: int) -> QFont:
        font = QFont(self.font())
        font.setPixelSize(style.px(size))
        font.setWeight(QFont.Weight.DemiBold)
        return font

    def _position_stop(self) -> None:
        text_left = self._text_left()
        size = self.stop_button.sizeHint()
        h = min(size.height(), max(1, self.height() - 8))
        label_width = QFontMetrics(self._bar_font(13)).horizontalAdvance(
            self.text().replace("&&", "&")
        )
        x = min(
            text_left + label_width + style.px(8),
            int(self.return_pill_rect.left()) - style.px(8) - size.width(),
        )
        self.stop_button.setGeometry(
            max(text_left, x), (self.height() - h) // 2, size.width(), h
        )

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.StyleChange,
        ) and hasattr(self, "stop_button"):
            self._position_stop()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._position_stop()

    def _text_left(self) -> int:
        return style.px(16) + style.px(SIDEBAR_LIVE_DOT_PX) + style.px(12)

    @staticmethod
    def _cue_text_width(font: QFont, text: str) -> int:
        m = QFontMetricsF(font)
        return (
            math.ceil(max(m.horizontalAdvance(text), m.boundingRect(text).width())) + 2
        )

    @property
    def return_pill_rect(self) -> QRectF:
        font = self._bar_font(12)
        pill_w = self._cue_text_width(font, self.return_cue_text) + self._cue_padding()
        pill_h = min(
            max(style.px(24), QFontMetrics(font).height() + 8),
            max(1, self.height() - 8),
        )
        right = self.width() - style.px(12)
        pill_w = min(pill_w, max(0, right - self._pill_left_limit()))
        return QRectF(right - pill_w, (self.height() - pill_h) / 2.0, pill_w, pill_h)

    def _cue_padding(self) -> int:
        return 2 * style.px(10) + style.px(5) + style.px(12)

    @property
    def pulsing(self) -> bool:
        return self._pulse.active

    @property
    def pulse_phase(self) -> float:
        return self._pulse.phase

    @property
    def return_cue_text(self) -> str:
        return _tr("Return to captions")

    def set_reduced_motion(self, on: bool) -> None:
        self._pulse.set_reduced_motion(on)
        self.update()

    def sync_visibility(self, page: str) -> None:
        self.setVisible(bool(self._entries) and page != "study")

    def set_entries(self, entries: Sequence[tuple[str, str]]) -> None:
        self._entries = tuple(entries)
        if not self._entries:
            self._pulse.stop()
            self.setText("")
            self.setAccessibleName("")
            self.setToolTip("")
            return
        if len(self._entries) == 1:
            _, text = self._entries[0]
            self.setToolTip(_tr("Return to {name}").format(name=text))
        else:
            text = _trn("%n live session(s)", len(self._entries))
            self.setToolTip(_tr("Choose a live session to return to"))
        self.setText(style.button_text(text))
        self.setAccessibleName(f"{text} — {self.return_cue_text}")
        self._position_stop()
        self.updateGeometry()
        self.update()

    def _pill_left_limit(self) -> int:
        return self._text_left() + self.stop_button.sizeHint().width() + style.px(8)

    def minimumSizeHint(self) -> QSize:
        width = self._pill_left_limit() + self._cue_padding() + style.px(12)
        return QSize(width, self.sizeHint().height())

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        return QSize(base.width(), max(base.height(), style.px(38)))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        self._position_stop()
        self._pulse.sync(bool(self._entries))

    def hideEvent(self, event: QHideEvent) -> None:
        self._pulse.stop()
        super().hideEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:
        self._pulse.stop()
        super().closeEvent(event)

    def _activated(self) -> None:
        if not self._entries:
            return
        if len(self._entries) == 1:
            self.source_chosen.emit(self._entries[0][0])
            return
        menu = QMenu(self)
        menu.setObjectName("main_window.live_bar_menu")
        for key, text in self._entries:
            menu.addAction(
                style.button_text(text), partial(self.source_chosen.emit, key)
            )
        try:
            menu.exec(self.mapToGlobal(self.rect().bottomLeft()))
        finally:
            menu.deleteLater()

    def paintEvent(self, event: QPaintEvent) -> None:
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        bevel = QStylePainter(self)
        bevel.drawControl(QStyle.ControlElement.CE_PushButtonBevel, option)
        bevel.end()

        theme = style.current()
        hovered = (
            self.underMouse() and not self.stop_button.underMouse()
        ) or self.isDown()
        body_h = self.height()
        dot = style.px(SIDEBAR_LIVE_DOT_PX)
        text_left = self._text_left()
        pill_rect = self.return_pill_rect
        cue_font = self._bar_font(12)
        pill_pad_x, chev_size = style.px(10), style.px(12)
        cue, pill_h = self.return_cue_text, pill_rect.height()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        _paint_live_dot(
            painter,
            style.px(16) + dot / 2.0,
            body_h / 2.0,
            float(dot),
            theme,
            self._pulse.phase,
        )

        label_text = self.text().replace("&&", "&")
        text_avail = self.stop_button.x() - style.px(8) - text_left
        if label_text and text_avail > 0:
            label_font = self._bar_font(13)
            elided = QFontMetrics(label_font).elidedText(
                label_text, Qt.TextElideMode.ElideRight, text_avail
            )
            bar_surface = theme["SURFACE"] if theme.dark else theme["BG"]
            painter.setFont(label_font)
            painter.setPen(QColor(readable_on(theme["TEXT"], bar_surface)))
            painter.drawText(
                QRectF(text_left, 0, text_avail, body_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided,
            )

        cue_width = int(pill_rect.width()) - self._cue_padding()
        if cue_width >= 0:
            if cue_width < self._cue_text_width(cue_font, cue):
                cue = QFontMetrics(cue_font).elidedText(
                    cue, Qt.TextElideMode.ElideRight, cue_width
                )
            pill_fill, pill_border = QColor(theme["SUCCESS"]), QColor(theme["SUCCESS"])
            pill_fill.setAlphaF(0.30 if hovered else 0.18)
            pill_border.setAlphaF(0.80 if hovered else 0.48)
            painter.setBrush(pill_fill)
            painter.setPen(QPen(pill_border, 1.0))
            painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

            pill_ink_bg = theme["SURFACE_2"] if theme.dark else theme["SURFACE"]
            cue_color = QColor(readable_on(theme["TEXT"], pill_ink_bg))
            painter.setFont(cue_font)
            painter.setPen(cue_color)
            text_rect = QRectF(
                pill_rect.left() + pill_pad_x,
                pill_rect.top(),
                float(max(cue_width, self._cue_text_width(cue_font, cue))),
                pill_h,
            )
            painter.drawText(
                text_rect,
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                cue,
            )
            chev_x = pill_rect.right() - pill_pad_x - chev_size
            paint_glyph(
                painter,
                Glyph.CHEVRON_RIGHT,
                QRectF(
                    chev_x,
                    pill_rect.top() + (pill_h - chev_size) / 2.0,
                    chev_size,
                    chev_size,
                ),
                cue_color,
            )
        painter.end()
