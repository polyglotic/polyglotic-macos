"""Caption window controls, their measurements and their styles."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QRect, QRectF, QSize, Qt
from PySide6.QtGui import QAction, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QScrollBar,
    QSizePolicy,
    QStyle,
    QStyleOptionSlider,
    QToolButton,
    QWidget,
)

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.caption.canvas import (
    ACCENT,
    GLYPH_PX,
    TEXT,
    BarInk,
    bar_ink,
    shade,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.above_all import CAPTION_TASKBAR
from polyglotic_desktop.ui_next.kit.glyphs import Glyph, icon, text_width
from polyglotic_desktop.ui_next.render.live_pill import LivePill
from polyglotic_desktop.ui_next.strip_tips import NoticeLabel
from polyglotic_desktop.ui_next.views.caption_window import NOTICE_EDGE, CaptionLook
from polyglotic_desktop.ui_next.views.card_window_defaults import CARD_BAR_PX
from polyglotic_desktop.ui_next.views.respeaking import MIC_METER_WIDTH

if TYPE_CHECKING:
    from PySide6.QtGui import QPaintEvent
    from PySide6.QtWidgets import QLabel

STRIP = ("links", "lock", "report", "settings") + (
    ("minimise", "stop") if CAPTION_TASKBAR else ("stop",)
)
"""The hover strip's buttons at its right.
Report a problem is shown for alpha testers."""
DESTINATIONS = ("transcript", "saved_sentences")
"""The strip's single way out, after Word links: never folded
away, so the window's least width has room for it. A joined window shows it
once, on its first column: its last holds the window's own lock and settings,
about as wide, so the joined window is no wider for it - at 200 % three
columns with one in every column outgrew a 1920 px screen
(`test_no_column_is_narrower_than_its_strip_needs`)."""
STRIP_BUTTONS = (STRIP[0], *DESTINATIONS, *STRIP[1:])
"""The strip's buttons left to right: Word links, the way out, then
lock, report, settings and close - close stays at the far right."""


STRIP_GAP_PX = 2
"""Pixels between adjacent strip items, at least 0. Matches the button gaps."""
SHORT_SOURCE_PX = 40
"""Source-name text to keep before changing tier, at 100% text size.
From 0 px (dot alone) to the natural name width. Leaves a readable prefix."""


NOTICE_GAP = 8
"""The least room between the notice line and the strip's label and
buttons either side of it; half of it between the line and the captions
under it."""


ACCENT_TEXT = "#0d1220"


class _CaptionAction(QAction):
    """A Caption action owns its optional strip presentation.

    The strip's button uses its glyph when it is an icon. The popover
    shows the action's text.
    """

    def __init__(self, text: str, parent: QWidget, glyph: Glyph | None) -> None:
        super().__init__(text, parent)
        self.glyph = glyph
        self.button: QToolButton | None = None


class SourceTag(QWidget):
    """The source's dot and name. Only the dot remains at icon widths."""

    DOT_WIDTH = 14
    """Pixels for the 8 px dot and its inset, at least 10 px so it fits."""
    END_PAD = 4
    """Pixels after the source tag's content, at least 0."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.label = SourceLabel("", ACCENT)
        self.elapsed_text = ""
        self.dot_only = False
        self.ink = bar_ink(CaptionLook().background)
        """Its words' colours, on its window's panel."""
        self._font = style.ui_font()
        self._font.setWeight(QFont.Weight.DemiBold)
        self.restyle()

    def restyle(self) -> None:
        """Its font at the text size now."""
        self._font.setPixelSize(style.px(12))
        self.updateGeometry()
        self.update()

    def show_label(self, label: SourceLabel) -> None:
        if label == self.label:
            return
        self.label = label
        self.setToolTip(label.name)
        self.setAccessibleName(label.name)
        self.updateGeometry()
        self.update()

    def set_elapsed(self, text: str) -> None:
        if text == self.elapsed_text:
            return
        self.elapsed_text = text
        self.updateGeometry()
        self.update()

    def _display_text(self) -> str:
        if self.elapsed_text:
            return (
                f"{self.label.name} · {self.elapsed_text}"
                if self.label.name
                else self.elapsed_text
            )
        return self.label.name

    def show_dot(self, dot_only: bool) -> None:
        if self.dot_only != dot_only:
            self.dot_only = dot_only
            self.updateGeometry()
            self.update()

    @property
    def dot_width(self) -> int:
        return self.DOT_WIDTH + self.END_PAD

    @property
    def name_width(self) -> int:
        return QFontMetrics(self._font).horizontalAdvance(self._display_text())

    def short_width(self) -> int:
        return self.dot_width + min(self.name_width, style.px(SHORT_SOURCE_PX))

    def whole_width(self) -> int:
        return self.dot_width + self.name_width

    def sizeHint(self) -> QSize:
        width = self.dot_width if self.dot_only else self.whole_width()
        return QSize(width, style.px(22))

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.label.color))
        painter.drawEllipse(QRectF(2, self.height() / 2 - 4, 8, 8))
        if not self.dot_only:
            room = self.width() - self.dot_width
            painter.setPen(QColor(self.ink.text))
            painter.setFont(self._font)
            name = QFontMetrics(self._font).elidedText(
                self._display_text(), Qt.TextElideMode.ElideRight, room
            )
            painter.drawText(
                QRectF(self.DOT_WIDTH, 0, room, self.height()),
                Qt.AlignmentFlag.AlignVCenter,
                name,
            )
        painter.end()


def notice_style() -> str:
    """The notice line's look, at the text size now."""
    return (
        f"background: rgba(25,29,36,0.92); color: {TEXT}; border: 1px solid #262b34;"
        f" font-family: {style._UI_FAMILY_CSS};"
        f" border-radius: 8px; padding: 2px 12px; font-size: {style.px(12)}px;"
    )


def fit_notice(notice: QLabel, width: int) -> None:
    """`notice` sized for a window `width` px wide: on one line where that
    keeps NOTICE_EDGE free each side, else wrapped to that room. Measured only
    when its words, font or room change: it's placed at every caption."""
    room = max(1, width - 2 * style.px(NOTICE_EDGE.value))
    key = notice.key() if isinstance(notice, NoticeLabel) else ""
    fitted = f"{room}|{notice.styleSheet()}|{notice.font().key()}|{notice.text()}|{key}"
    if notice.property("fitted") == fitted:
        return
    notice.setProperty("fitted", fitted)
    if notice.wordWrap():
        notice.setWordWrap(False)  # its one line, measured again
    size = notice.sizeHint()
    if size.width() > room:
        notice.setWordWrap(True)
        size = QSize(room, max(notice.heightForWidth(room), size.height()))
    if notice.size() != size:
        notice.resize(size)


def laid_width(widget: QWidget) -> int:
    """How wide the strip's layout makes `widget`: its size hint, or its
    least width where that's more (`fit_glyph`'s buttons: 10 px more
    at 100 %, so the
    strip's sums came short)."""
    return max(widget.sizeHint().width(), widget.minimumWidth())


def fit_glyph(button: QToolButton, side: int) -> None:
    """`button`'s icon `side` pixels square, the button as wide as Windows'
    icon font made it (its words' size, `px(12)`), so the band keeps its
    layout."""
    button.setIconSize(QSize(side, side))
    button.setMinimumWidth(0)
    margins = button.sizeHint().width() - side
    button.setMinimumWidth(margins + text_width(style.px(12)))


class MicButton(QToolButton):
    """The bar's own-speech switch: lit with a live level meter while on,
    dim with a slash while off."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("caption_window.band.mic")
        self.setProperty("mic", True)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.level: float | None = None
        self._side = style.px(GLYPH_PX)
        self._pad = style.px(4)
        self._gap = style.px(2)
        self._track = style.px(MIC_METER_WIDTH.value)
        self._width = self._pad * 2 + self._side + self._gap + self._track

    def set_ink(self, ink: BarInk, side: int) -> None:
        self._side = side
        self._pad = style.px(4)
        self._gap = style.px(2)
        self._track = style.px(MIC_METER_WIDTH.value)
        self._width = self._pad * 2 + side + self._gap + self._track
        self.setFixedWidth(self._width)
        self._on = icon(Glyph.MIC, ink.accent, side)
        self._off = icon(Glyph.MIC_OFF, ink.dim, side)
        self._accent = QColor(ink.accent)
        self._dim = QColor(ink.disabled)
        self._track_idle = QColor(ink.disabled)
        self._track_idle.setAlphaF(0.35)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(self._width, super().sizeHint().height())

    def show_level(self, level: float | None) -> None:
        shown = level if self.isChecked() else None
        if shown != self.level:
            self.level = shown
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        top = (self.height() - self._side) // 2
        if self.isChecked():
            left = self._pad
            self._on.paint(painter, QRect(left, top, self._side, self._side))
            meter_x = left + self._side + self._gap
            speaking = self.level is not None and self.level > 0.0
            painter.fillRect(
                meter_x,
                top,
                self._track,
                self._side,
                self._dim if speaking else self._track_idle,
            )
            if speaking and self.level is not None:
                fill = max(1, round(self.level * self._side))
                painter.fillRect(
                    meter_x, top + self._side - fill, self._track, fill, self._accent
                )
        else:
            left = (self.width() - self._side) // 2
            self._off.paint(painter, QRect(left, top, self._side, self._side))
        painter.end()


def band_style(ink: BarInk | None = None) -> str:
    """The hover band's buttons' look, at the text size now, in `ink` (the
    default panel's if None)."""
    ink = ink or bar_ink(CaptionLook().background)
    # Qt can lose the inherited font family when the panel changes colour.
    base = (
        f"QToolButton {{ background: transparent; color: {ink.text}; border: 1px solid transparent;\n"
        f"  font-family: {style._UI_FAMILY_CSS};\n"
        f"  border-radius: 8px; padding: 0 6px; font-size: {style.px(12)}px;\n"
        f"  min-height: {style.px(20)}px; }}\n"
        f"QToolButton:focus {{ border-color: {ink.text}; }}\n"
    )
    if ink.light:
        return (
            f"\n{base}"
            "QToolButton:hover:enabled { background: rgba(20,24,32,0.07); border-color: rgba(20,24,32,0.12); }\n"
            "QToolButton:pressed:enabled { background: rgba(20,24,32,0.12); border-color: rgba(20,24,32,0.18); }\n"
            "QToolButton:checked { background: rgba(255,255,255,0.82); border-color: rgba(20,24,32,0.20); }\n"
            "QToolButton:checked:hover:enabled { background: rgba(255,255,255,0.94); border-color: rgba(20,24,32,0.28); }\n"
            'QToolButton[mic="true"]:checked { background: rgba(255,255,255,0.78); border-color: rgba(20,24,32,0.18); }\n'
            'QToolButton[mic="true"]:checked:hover:enabled { background: rgba(255,255,255,0.92); border-color: rgba(20,24,32,0.26); }\n'
            'QToolButton[mic="true"]:checked:pressed:enabled { background: rgba(20,24,32,0.10); border-color: rgba(20,24,32,0.24); }\n'
            f'QToolButton[record="true"]:checked {{ color: {ink.danger}; background: rgba(255,244,244,0.92); border-color: rgba(180,35,24,0.34); }}\n'
            'QToolButton[record="true"]:checked:hover:enabled { background: rgba(254,234,234,0.96); border-color: rgba(180,35,24,0.48); }\n'
            "QToolButton:checked:disabled { background: rgba(20,24,32,0.05); border-color: rgba(20,24,32,0.10); }\n"
            "QToolButton::menu-indicator { image: none; width: 0; }\n"
        )
    shade = ink.shade
    return (
        f"\n{base}"
        f"QToolButton:hover:enabled {{ background: rgba({shade},0.16); }}\n"
        f"QToolButton:pressed:enabled {{ background: rgba({shade},0.28); }}\n"
        f"QToolButton:checked {{ background: rgba({shade},0.24); }}\n"
        f'QToolButton[mic="true"]:checked {{ background: rgba({shade},0.12); }}\n'
        f'QToolButton[mic="true"]:checked:hover:enabled {{ background: rgba({shade},0.20); }}\n'
        f'QToolButton[mic="true"]:checked:pressed:enabled {{ background: rgba({shade},0.28); }}\n'
        f'QToolButton[record="true"]:checked {{ color: {ink.danger}; }}\n'
        f"QToolButton:checked:disabled {{ background: rgba({shade},0.08); }}\n"
        "QToolButton::menu-indicator { image: none; width: 0; }\n"
    )


def card_bar_style(ink: BarInk | None = None) -> str:
    ink = ink or bar_ink(CaptionLook().background)
    bar_w = max(2, round(CARD_BAR_PX.value))
    radius = max(1, bar_w // 2)
    return (
        f"QScrollBar:vertical {{ background: transparent; width: {bar_w}px; margin: 0; }}"
        f"QScrollBar::handle:vertical {{ background: rgba({ink.shade},0.36);"
        f" border-radius: {radius}px; min-height: 24px; }}"
        f"QScrollBar::handle:vertical:hover {{ background: rgba({ink.shade},0.58); }}"
        "QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page,"
        " QScrollBar::sub-page { background: transparent; height: 0; }"
    )


class _OverlayScrollBar(QScrollBar):
    """Thin theme-coloured overlay scrollbar that paints over captions with
    smooth fade opacity while preserving native QScrollBar dragging and track paging."""

    def __init__(self, ink: BarInk, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self._ink = ink
        self._opacity = 1.0
        self._transparent_panel = False
        self.setMouseTracking(True)
        self.setStyleSheet(card_bar_style(ink))

    @property
    def opacity(self) -> float:
        return self._opacity

    def set_opacity(self, opacity: float) -> None:
        clamped = max(0.0, min(1.0, opacity))
        if abs(clamped - self._opacity) > 0.001:
            self._opacity = clamped
            self.update()

    def set_ink(self, ink: BarInk, *, transparent_panel: bool = False) -> None:
        changed = ink != self._ink or transparent_panel != self._transparent_panel
        self._ink = ink
        self._transparent_panel = transparent_panel
        if changed:
            self.setStyleSheet(card_bar_style(ink))
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if self._opacity <= 0.001 or self.maximum() <= self.minimum():
            return
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar,
            opt,
            QStyle.SubControl.SC_ScrollBarSlider,
            self,
        )
        if handle.isEmpty():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setOpacity(self._opacity)
        radius = self.width() / 2.0
        if self.underMouse() or self.isSliderDown():
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(shade(self._ink, 26))
            painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        if self.isSliderDown():
            fill = QColor(self._ink.accent)
            fill.setAlpha(215)
        elif self.underMouse():
            fill = shade(self._ink, 155)
        else:
            fill = shade(self._ink, 100)
        handle_rect = QRectF(handle)
        if self._transparent_panel:
            alpha_rgb = 0 if self._ink.shade == "255,255,255" else 255
            painter.setPen(QPen(QColor(alpha_rgb, alpha_rgb, alpha_rgb, 110), 1.0))
            handle_rect = handle_rect.adjusted(0.5, 0.5, -0.5, -0.5)
        else:
            painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(handle_rect, radius, radius)
        painter.end()


def pill_style() -> str:
    """Back to live's look, at the text size now."""
    ink = QColor(ACCENT_TEXT)
    key_ink = f"{ink.red()},{ink.green()},{ink.blue()}"
    return (
        f"QPushButton {{ background: {ACCENT}; border: none; border-radius: 8px; }}"
        f" QLabel {{ font-family: {style._UI_FAMILY_CSS}; }}"
        f" QLabel#live_pill\\.words {{ color: {ACCENT_TEXT}; background: transparent;"
        f" font-size: {style.px(12)}px; font-weight: 600; }}"
        f" QLabel#live_pill\\.keycap {{ color: rgba({key_ink},{LivePill.KEY_INK_ALPHA});"
        f" background: rgba({key_ink},24); border: 1px solid rgba({key_ink},95);"
        f" border-radius: {LivePill.KEY_RADIUS_PX}px; padding: 0px 4px;"
        f" font-size: {style.px(LivePill.KEY_TEXT_PX)}px;"
        " font-weight: 400; }"
    )
