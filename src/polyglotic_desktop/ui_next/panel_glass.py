"""Option A docked glass surface, resize grip, and recording-coverage helpers for SidePanel."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QMouseEvent, QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLayout,
    QPushButton,
    QSizePolicy,
    QStyle,
    QWidget,
)

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.caption.panel_paint import PANEL_RADIUS
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.line_actions import attach_icon_tooltip
from polyglotic_desktop.ui_next.live_pill import LivePill
from polyglotic_desktop.ui_next.transcript_canvas import TranscriptColors
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.side_panel import (
    Coverage,
    PanelTranscript,
    docked_glass_palette,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession
    from polyglotic_desktop.ui_next.session_playback import SessionPlayback


class SegmentTabButton(QPushButton):
    """Segmented tab button whose sizeHint always reserves its DemiBold label width."""

    _PAD_X = 8
    """Allow 3 px padding on each side and 2 px for glyph overhang."""

    def __init__(
        self, text: str, parent: QWidget | None = None, *, font_px: int = 12
    ) -> None:
        super().__init__(text, parent)
        self._font_px = font_px
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def _bold_font(self) -> QFont:
        bold = QFont(self.font())
        bold.setPixelSize(self._font_px)
        bold.setWeight(QFont.Weight.DemiBold)
        return bold

    def sizeHint(self) -> QSize:
        base = super().sizeHint()
        fm = QFontMetrics(self._bold_font())
        text = self.text()
        width = max(fm.horizontalAdvance(text), fm.boundingRect(text).width())
        height = max(base.height(), fm.height() + 8)
        return QSize(width + self._PAD_X, height)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


def build_tab_strip(
    parent: QWidget,
    items: tuple[tuple[str, str], ...],
    on_click: Callable[[], None],
) -> tuple[QFrame, dict[str, QPushButton]]:
    """Build the segmented tab strip with bold-aware SegmentTabButtons."""
    frame = QFrame(parent)
    frame.setProperty("segmented", True)
    tab_layout = QHBoxLayout(frame)
    tab_layout.setContentsMargins(1, 2, 1, 2)
    tab_layout.setSpacing(1)
    group = QButtonGroup(parent)
    buttons: dict[str, QPushButton] = {}
    for key, title in items:
        button = SegmentTabButton(title, frame)
        button.clicked.connect(on_click)
        button.setProperty("tabKey", key)
        button.setCheckable(True)
        group.addButton(button)
        tab_layout.addWidget(button)
        buttons[key] = button
    return frame, buttons


def header_glyph_button(
    glyph: Glyph,
    parent: QWidget,
    object_name: str,
    accessible_name: str,
    on_click: Callable[[], None],
) -> GlyphButton:
    """Compact square header GlyphButton sized to fit 320 px docked panels."""
    button = GlyphButton(glyph, parent)
    button.setObjectName(object_name)
    button.setAccessibleName(accessible_name)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setFixedSize(GlyphButton.TARGET, GlyphButton.TARGET)
    button.clicked.connect(on_click)
    attach_icon_tooltip(button)
    return button


class PanelResizeGrip(QWidget):
    """Outer-edge drag grip for resizing a docked side panel."""

    resized = Signal(int)

    def __init__(self, panel: QWidget, host: CaptionTopLevel) -> None:
        super().__init__(panel)
        self.panel, self.host = panel, host
        self.setCursor(Qt.CursorShape.SizeHorCursor)
        self._drag: tuple[int, int, int] | None = None
        self._moved = False

    def place(self) -> None:
        side = self.style().pixelMetric(QStyle.PixelMetric.PM_SplitterWidth)
        x = 0 if self._left() else self.panel.width() - side
        self.setGeometry(x, 0, side, self.panel.height())
        self.raise_()

    def _left(self) -> bool:
        return self.panel.geometry().right() < self.host.caption_rect().left()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = (
                event.globalPosition().toPoint().x(),
                self.panel.width(),
                -1 if self._left() else 1,
            )
            self._moved = False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None:
            x, width, direction = self._drag
            self.host.set_panel_width(
                width + direction * (event.globalPosition().toPoint().x() - x)
            )
            self._moved = True

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None and self._moved:
            self.resized.emit(self.panel.width())
        self._drag, self._moved = None, False


def paint_glass_surface(
    panel: QWidget, host: CaptionTopLevel, look: CaptionLook
) -> None:
    """Paint Option A translucent caption glass with outer rounded corners and a 1 px seam."""
    g = docked_glass_palette(look)
    fill = QColor(g.background)
    fill.setAlphaF(g.opacity)
    seam = QColor(20, 24, 32, 46) if g.light else QColor(255, 255, 255, 40)
    w, h = float(panel.width()), float(panel.height())
    r = min(float(PANEL_RADIUS), w / 2.0, h / 2.0)
    cap, geo = host.caption_rect(), panel.geometry()
    if geo.left() >= cap.right():
        surface = QRectF(-r, 0.0, w + r, h)
        seam_rect = QRect(0, 0, 1, panel.height())
    elif geo.right() <= cap.left():
        surface = QRectF(0.0, 0.0, w + r, h)
        seam_rect = QRect(panel.width() - 1, 0, 1, panel.height())
    elif geo.top() >= cap.bottom():
        surface = QRectF(0.0, -r, w, h + r)
        seam_rect = QRect(0, 0, panel.width(), 1)
    else:
        surface = QRectF(0.0, 0.0, w, h + r)
        seam_rect = QRect(0, panel.height() - 1, panel.width(), 1)
    painter = QPainter(panel)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setClipRect(panel.rect())
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill)
    painter.drawRoundedRect(surface, r, r)
    painter.restore()
    painter.fillRect(seam_rect, seam)
    painter.end()


_CHIP_SHADE = 0.14
"""Ink fraction (0.12 to 0.16) to distinguish wide chips from the panel and its dividers."""


def panel_stylesheet(
    theme: style.Theme,
    *,
    look: CaptionLook | None = None,
    docked: bool = False,
) -> str:
    """Stylesheet for SidePanel: Option A caption glass when docked, app theme when wide."""
    g = docked_glass_palette(look) if docked and look is not None else None
    bg = "transparent" if g else theme["BG"]
    card_bg = g.tint(0.09, 0.07) if g else theme["SURFACE"]
    card_hover = g.tint(0.15, 0.12) if g else theme["SURFACE_2"]
    card_sel = g.tint(0.22, 0.18) if g else theme["SURFACE_2"]
    border = g.tint(0.22, 0.22) if g else theme["BORDER"]
    chip_on = g.tint(0.24, 0.20) if g else theme["SURFACE_3"]
    chip_edge = border if g else style.rgba(theme["TEXT"], _CHIP_SHADE)
    footer_bg = g.tint(0.14, 0.11) if g else theme["SURFACE"]
    footer_border = g.tint(0.30, 0.28) if g else "transparent"
    text = g.text if g else theme["TEXT"]
    dim = g.dim if g else theme["TEXT_DIM"]
    accent = g.accent if g else theme["ACCENT"]
    accent_text = g.accent_text if g else theme["ACCENT_TEXT"]
    focus = g.focus if g else theme["FOCUS"]
    key_ink = QColor(accent_text)
    ink_rgb = f"{key_ink.red()},{key_ink.green()},{key_ink.blue()}"
    tab_px = 12
    faint_px = style.px(12)
    play_px = min(style.px(13), 14)
    play_h = max(24, play_px + 10)
    glass_extra = ""
    if g:
        tick_path = style.tick(g.accent_text)
        tick_img = f' image: url("{tick_path}");' if tick_path else ""
        scroll_handle = g.tint(0.32, 0.28)
        scroll_hover = g.tint(0.48, 0.44)
        glass_extra = f"""
QWidget[objectName="caption.side_panel"] {{ color: {g.text}; }}
QMenu, QToolTip {{ background: {g.background}; color: {g.text}; border: 1px solid {border}; }}
QMenu::item:selected {{ background: {card_sel}; color: {g.text}; }}
QMenu::item:disabled {{ color: {g.faint}; }}
QMenu::separator {{ background: {border}; }}
QLabel {{ color: {g.text}; background: transparent; selection-background-color: {card_sel}; selection-color: {g.text}; }}
QLabel[role="Dim"] {{ color: {g.dim}; }}
QLabel[role="Faint"] {{ color: {g.faint}; font-size: {faint_px}px; }}
QLabel[foot="true"] {{ color: {g.dim}; font-size: {tab_px}px; }}
QLabel#side_panel\\.saved_card\\.translation {{ color: {g.translation}; }}
QFrame[segmented="true"] {{ background: {g.tint(0.09, 0.08)}; border: none; border-radius: 8px; }}
QFrame[segmented="true"] QPushButton {{ background: transparent; color: {g.dim}; border: none; border-radius: 8px; }}
QFrame[segmented="true"] QPushButton:hover {{ color: {g.text}; background: {g.tint(0.08, 0.06)}; }}
QFrame[segmented="true"] QPushButton:checked {{ background: {card_sel}; color: {g.text}; font-weight: 600; }}
QPushButton, QToolButton {{ color: {g.text}; background: {card_bg}; border: 1px solid {border}; border-radius: 8px; padding: 3px 8px; }}
QPushButton:hover:enabled, QToolButton:hover:enabled {{ background: {card_hover}; }}
QPushButton:pressed:enabled, QToolButton:pressed:enabled {{ background: {card_sel}; }}
QPushButton:checked, QToolButton:checked {{ background: {chip_on}; color: {g.text}; border-color: {g.accent}; font-weight: 600; }}
QPushButton:focus, QToolButton:focus {{ border-color: {g.focus}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {g.faint}; background: transparent; }}
QPushButton[kind="quiet"], QToolButton[kind="quiet"] {{ background: transparent; color: {g.dim}; border: 1px solid {border}; padding: 3px 8px; }}
QPushButton[kind="quiet"]:hover:enabled, QToolButton[kind="quiet"]:hover:enabled {{ background: {card_hover}; color: {g.text}; }}
QPushButton[kind="quiet"]:pressed:enabled, QToolButton[kind="quiet"]:pressed:enabled {{ background: {card_sel}; color: {g.text}; }}
QPushButton[kind="quiet"]:focus, QToolButton[kind="quiet"]:focus {{ border-color: {g.focus}; }}
QPushButton[kind="primary"], QToolButton[kind="primary"] {{ background: {g.accent}; color: {g.accent_text}; border: 1px solid {g.accent}; font-weight: 600; }}
QPushButton[kind="primary"]:hover:enabled, QToolButton[kind="primary"]:hover:enabled {{ background: {g.text}; color: {g.accent_text}; border-color: {g.text}; }}
QPushButton[kind="primary"]:disabled, QToolButton[kind="primary"]:disabled {{ background: {card_bg}; color: {g.faint}; border-color: {border}; }}
QToolButton[kind="icon"] {{ background: transparent; border: 1px solid transparent; border-radius: 8px; padding: 2px; }}
QToolButton[kind="icon"]:hover:enabled {{ background: {card_hover}; border-color: {border}; }}
QToolButton[kind="icon"]:pressed:enabled {{ background: {card_sel}; border-color: {border}; }}
QToolButton[kind="icon"]:checked {{ background: {card_sel}; border-color: {border}; }}
QToolButton[kind="icon"]:checked:hover:enabled {{ background: {chip_on}; border-color: {g.accent}; }}
QToolButton[kind="icon"]:focus {{ border-color: {g.focus}; }}
QLineEdit {{ background: {g.tint(0.10, 0.08)}; color: {g.text}; border: 1px solid {border}; border-radius: 8px; padding: 4px 8px; placeholder-text-color: {g.dim}; selection-background-color: {card_sel}; selection-color: {g.text}; }}
QLineEdit:focus {{ border-color: {g.focus}; }}
QCheckBox {{ color: {g.text}; }}
QCheckBox::indicator {{ border: 1px solid {g.dim}; background: transparent; }}
QCheckBox::indicator:hover {{ border-color: {g.text}; }}
QCheckBox::indicator:checked {{ background: {g.accent}; border-color: {g.accent};{tick_img} }}
QScrollBar:vertical {{ background: transparent; width: 8px; margin: 2px; }}
QScrollBar::handle:vertical {{ background: {scroll_handle}; border-radius: 3px; min-height: 28px; }}
QScrollBar::handle:vertical:hover {{ background: {scroll_hover}; }}
QSlider::groove:horizontal {{ height: 4px; background: {g.track_color}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {g.accent}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; background: {g.accent}; border: 1px solid {g.accent_text}; }}
QFrame[panelFooter="true"] {{ background: {footer_bg}; border: 1px solid {footer_border}; border-radius: 12px; }}
QWidget#SessionPlayback {{ background: transparent; border: none; }}
QPushButton#SessionPlay {{ background: {g.accent}; color: {g.accent_text}; border: none; border-radius: 8px; min-width: 48px; min-height: {play_h}px; padding: 2px 12px; font-size: {play_px}px; font-weight: 600; }}
QPushButton#SessionPlay:hover:enabled {{ background: {g.text}; color: {g.accent_text}; }}
QPushButton#SessionPlay:pressed:enabled {{ background: {g.dim}; color: {g.accent_text}; }}
QPushButton#SessionPlay:focus {{ border: 1px solid {g.focus}; }}
"""
    return (
        style.stylesheet(theme)
        + f"""
QWidget[objectName="caption.side_panel"] {{ background: {bg}; }}
QFrame[segmented="true"] QPushButton {{ padding: 4px 3px; font-size: {tab_px}px; }}
QFrame[segmented="true"] QPushButton:checked {{ font-weight: 600; }}
QFrame[panelFooter="true"] {{ background: {footer_bg}; border: 1px solid {footer_border}; border-radius: 12px; }}
QWidget#SessionPlayback {{ background: transparent; border: none; }}
QPushButton#SessionPlay {{ min-height: {play_h}px; padding: 2px 12px; font-size: {play_px}px; }}
QScrollArea#caption\\.side_panel\\.saved_scroll, QWidget#caption\\.side_panel\\.saved_container {{ background: transparent; border: none; }}
QListWidget#caption\\.side_panel\\.words {{ background: transparent; border: none; padding: 0px; }}
QListWidget#caption\\.side_panel\\.words::item {{ padding: 0px; border-radius: 8px; }}
QListWidget#caption\\.side_panel\\.words::item:hover, QListWidget#caption\\.side_panel\\.words::item:selected {{ background: transparent; }}
QFrame[panelCard="true"] {{ background: {card_bg}; border: 1px solid transparent; border-radius: 12px; }}
QFrame[panelCard="true"]:hover {{ background: {card_hover}; }}
QFrame[panelCard="true"][selected="true"] {{ background: {card_sel}; border: 1px solid {accent}; }}
QFrame[panelCard="true"]:focus {{ border: 1px solid {focus}; }}
QPushButton[sourceChip="true"] {{ background: {card_hover}; color: {dim}; border-top-color: {chip_edge}; border-radius: 8px; padding: 2px 9px; }}
QPushButton[sourceChip="true"]:hover:enabled {{ background: {chip_on}; color: {text}; }}
QPushButton[sourceChip="true"]:checked {{ background: {chip_on}; color: {text}; border-color: {accent}; font-weight: 600; }}
QPushButton[sourceChip="true"]:focus {{ border-color: {focus}; }}
QPushButton#side_panel\\.back_to_live {{ background: {accent}; border: none; border-radius: 8px; padding: 0px; min-height: 0px; }}
QPushButton#side_panel\\.back_to_live QLabel#live_pill\\.words {{ color: {accent_text}; background: transparent; font-weight: 600; }}
QPushButton#side_panel\\.back_to_live QLabel#live_pill\\.keycap {{ color: rgba({ink_rgb},{LivePill.KEY_INK_ALPHA}); background: rgba({ink_rgb},24); border: 1px solid rgba({ink_rgb},95); border-radius: {LivePill.KEY_RADIUS_PX}px; padding: 0px 4px; font-weight: 400; }}
"""
        + glass_extra
    )


def merge_stream_coverage(
    stream: Coverage,
    coverage: Coverage,
    audio: RecordedSession,
    parts: dict[SourceId, RecordedSession],
) -> tuple[RecordedSession | None, Coverage]:
    """Append newly recorded spans beyond the active stream's captured end."""
    end = max(spans[-1][1] for spans in stream.values() if spans)
    merged: Coverage = {}
    for src, spans in stream.items():
        merged[src] = spans + tuple(
            (max(start, end), stop)
            for start, stop in coverage.get(src, ())
            if stop > end
        )
    for src, spans in coverage.items():
        if src in merged:
            continue
        beyond = tuple((max(start, end), stop) for start, stop in spans if stop > end)
        if beyond:
            merged[src] = beyond
    continuation: RecordedSession | None = audio
    if coverage.keys() - merged.keys():
        paired = tuple(
            s for src in merged if src in parts for s in parts[src].stretches
        )
        continuation = replace(audio, stretches=paired) if paired else None
    return continuation, merged


def apply_player_surface(
    player: SessionPlayback | None, look: CaptionLook, *, docked: bool
) -> None:
    """Style `player` with Option A glass inks when docked, or default theme when wide."""
    if player is None:
        return
    if docked:
        g = docked_glass_palette(look)
        player.set_surface_colors(
            gap=g.faint,
            track=g.track_color,
            played=g.accent,
            icon_ink=(g.dim, g.accent, g.faint),
        )
    else:
        player.set_surface_colors()
    player.sync_live_pill_height()


def fit_panel_live_pill(
    panel: QWidget,
    live: LivePill,
    *,
    player: SessionPlayback | None,
    player_box: QFrame,
    player_slot: QLayout,
    footer_siblings: Sequence[QWidget],
    text: str,
    short: str,
) -> None:
    """Measure the live pill's room (inline in the player transport or in the footer) and fit it."""
    if not live.isVisible():
        return
    layout = panel.layout()
    margins = layout.contentsMargins() if layout is not None else None
    inset = (margins.left() + margins.right()) if margins is not None else 18
    if player is not None and live.parent() is player:
        slot = player_slot.contentsMargins()
        box_chrome = max(
            2 * player_box.frameWidth(),
            player_box.width() - player_box.contentsRect().width(),
            2,
        )
        room = player.live_pill_room(
            panel.width() - inset - box_chrome - slot.left() - slot.right()
        )
    else:
        siblings = sum(
            widget.sizeHint().width() + 6
            for widget in footer_siblings
            if widget.isVisible()
        )
        room = max(48, panel.width() - inset - siblings - 8)
    live.setText(text, short)
    live.fit(room)


def glass_widget_surface(
    look: CaptionLook, *, docked: bool
) -> tuple[
    tuple[bool, str, str] | None,
    tuple[str, str, str, str, bool] | None,
]:
    """Return `(tag_surface, reading_surface)` for docked glass vs wide app theme."""
    if not docked:
        return None, None
    g = docked_glass_palette(look)
    return (
        (not g.light, g.background, g.dim),
        (g.background, g.text, g.dim, g.accent, not g.light),
    )


def glass_canvas_colors(
    look: CaptionLook, theme: style.Theme, *, docked: bool
) -> tuple[CaptionLook | None, TranscriptColors, float, tuple[str, str, str] | None]:
    """Return `(glass_look, canvas_colors, opacity, icon_ink)` for docked vs wide panel."""
    if not docked:
        return None, TranscriptColors.of(theme), 1.0, None
    g = docked_glass_palette(look)
    colors = TranscriptColors(
        background=g.background,
        surface="#e2e5eb" if g.light else "#141820",
        surface_2="#d8dce4" if g.light else "#1c222e",
        surface_3="#cfd5e0" if g.light else "#252d3d",
        border="#b8c0ce" if g.light else "#343d4f",
        text=g.text,
        translation=g.translation,
        dim=g.dim,
        faint=g.faint,
        accent=g.accent,
        accent_text=g.accent_text,
        focus=g.focus,
        marker="#f2d68a" if g.light else "#5c2440",
        light=g.light,
    )
    return look, colors, g.opacity, (g.dim, g.accent, g.faint)


def line_copy_text(model: PanelTranscript, line: Line, part: str) -> str:
    """Format `line`'s original, translation, or both for clipboard copy."""
    rows: list[str] = []
    if part != "translation":
        original = join_text([r.text for r in line.rows if r.kind is RowKind.ORIGINAL])
        if not original and (caption := model.caption(line.key)) is not None:
            original = caption.original
        rows.append(original)
    if part != "said":
        rows.append(
            join_text([r.text for r in line.rows if r.kind is RowKind.TRANSLATION])
        )
    return "\n".join(filter(None, rows))
