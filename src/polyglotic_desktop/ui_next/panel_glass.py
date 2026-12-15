"""Option A docked glass surface, resize grip, and recording-coverage helpers for SidePanel."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter
from PySide6.QtWidgets import QStyle, QWidget

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.above_all import CaptionTopLevel
from polyglotic_desktop.ui_next.caption_window import LivePill
from polyglotic_desktop.ui_next.transcript_window import TranscriptColors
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
    """Paint Option A translucent caption glass and 1 px hairline seam facing `host`."""
    g = docked_glass_palette(look)
    fill = QColor(g.background)
    fill.setAlphaF(g.opacity)
    seam = QColor(20, 24, 32, 31) if g.light else QColor(255, 255, 255, 26)
    painter = QPainter(panel)
    painter.fillRect(panel.rect(), fill)
    cap, geo = host.caption_rect(), panel.geometry()
    if geo.left() >= cap.right():
        painter.fillRect(0, 0, 1, panel.height(), seam)
    elif geo.right() <= cap.left():
        painter.fillRect(panel.width() - 1, 0, 1, panel.height(), seam)
    elif geo.top() >= cap.bottom():
        painter.fillRect(0, 0, panel.width(), 1, seam)
    else:
        painter.fillRect(0, panel.height() - 1, panel.width(), 1, seam)
    painter.end()


def panel_stylesheet(
    theme: style.Theme,
    *,
    look: CaptionLook | None = None,
    docked: bool = False,
) -> str:
    """Stylesheet for SidePanel: Option A caption glass when docked, app theme when wide."""
    g = docked_glass_palette(look) if docked and look is not None else None
    bg = "transparent" if g else theme["BG"]
    card_bg = g.tint(0.06, 0.05) if g else theme["SURFACE"]
    card_hover = g.tint(0.10, 0.09) if g else theme["SURFACE_2"]
    card_sel = g.tint(0.16, 0.14) if g else theme["SURFACE_2"]
    border = g.tint(0.12, 0.14) if g else theme["BORDER"]
    chip_on = g.tint(0.18, 0.15) if g else theme["SURFACE_3"]
    text = g.text if g else theme["TEXT"]
    dim = g.dim if g else theme["TEXT_DIM"]
    accent = g.accent if g else theme["ACCENT"]
    accent_text = g.accent_text if g else theme["ACCENT_TEXT"]
    focus = g.focus if g else theme["FOCUS"]
    key_ink = QColor(accent_text)
    ink_rgb = f"{key_ink.red()},{key_ink.green()},{key_ink.blue()}"
    glass_extra = (
        f"""
QWidget[objectName="caption.side_panel"] {{ color: {g.text}; }}
QLabel {{ color: {g.text}; background: transparent; }}
QLabel[role="Dim"] {{ color: {g.dim}; }}
QLabel[role="Faint"], QLabel[foot="true"] {{ color: {g.faint}; }}
QLabel#side_panel\\.saved_card\\.translation {{ color: {g.translation}; }}
QFrame[segmented="true"] {{ background: {g.tint(0.06)}; border: 1px solid {border}; border-radius: 7px; }}
QFrame[segmented="true"] QPushButton {{ background: transparent; color: {g.dim}; border: none; border-radius: 5px; padding: 3px 8px; }}
QFrame[segmented="true"] QPushButton:hover {{ color: {g.text}; }}
QFrame[segmented="true"] QPushButton:checked {{ background: {card_sel}; color: {g.text}; font-weight: 600; }}
QPushButton, QToolButton {{ color: {g.text}; background: transparent; border: 1px solid {border}; border-radius: 6px; padding: 3px 8px; }}
QPushButton:hover:enabled, QToolButton:hover:enabled {{ background: {card_hover}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {g.faint}; }}
QToolButton[kind="icon"] {{ border: none; padding: 3px; }}
QLineEdit {{ background: {g.tint(0.08, 0.06)}; color: {g.text}; border: 1px solid {border}; border-radius: 6px; padding: 4px 8px; placeholder-text-color: {g.faint}; }}
QLineEdit:focus {{ border-color: {g.focus}; }}
QCheckBox {{ color: {g.text}; }}
QWidget#SessionPlayback {{ background: transparent; border: none; }}
QPushButton#SessionPlay {{ background: {g.accent}; color: {g.accent_text}; border: none; border-radius: 10px; min-width: {style.px(36)}px; padding: 3px 10px; font-weight: 600; }}
"""
        if g
        else ""
    )
    return (
        style.stylesheet(theme)
        + f"""
QWidget[objectName="caption.side_panel"] {{ background: {bg}; }}
QScrollArea#caption\\.side_panel\\.saved_scroll, QWidget#caption\\.side_panel\\.saved_container {{ background: transparent; border: none; }}
QListWidget#caption\\.side_panel\\.words {{ background: transparent; border: none; padding: 0px; }}
QListWidget#caption\\.side_panel\\.words::item {{ padding: 0px; border-radius: 8px; }}
QListWidget#caption\\.side_panel\\.words::item:hover, QListWidget#caption\\.side_panel\\.words::item:selected {{ background: transparent; }}
QFrame[panelCard="true"] {{ background: {card_bg}; border: 1px solid {border}; border-radius: 8px; }}
QFrame[panelCard="true"]:hover {{ background: {card_hover}; }}
QFrame[panelCard="true"][selected="true"] {{ background: {card_sel}; border: 1px solid {accent}; }}
QFrame[panelCard="true"]:focus {{ border: 1px solid {focus}; }}
QPushButton[sourceChip="true"] {{ background: {card_bg}; color: {dim}; border: 1px solid {border}; border-radius: 10px; padding: 2px 9px; }}
QPushButton[sourceChip="true"]:hover {{ background: {card_hover}; color: {text}; }}
QPushButton[sourceChip="true"]:checked {{ background: {chip_on}; color: {text}; border-color: {accent}; font-weight: 600; }}
QPushButton[sourceChip="true"]:focus {{ border-color: {focus}; }}
QPushButton#side_panel\\.back_to_live {{ background: {accent}; border: none; border-radius: 10px; }}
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


def glass_canvas_colors(
    look: CaptionLook, theme: style.Theme, *, docked: bool
) -> tuple[CaptionLook | None, TranscriptColors, float, tuple[str, str, str] | None]:
    """Return `(glass_look, canvas_colors, opacity, icon_ink)` for docked vs wide panel."""
    if not docked:
        return None, TranscriptColors.of(theme), 1.0, None
    g = docked_glass_palette(look)
    colors = TranscriptColors(
        background=g.background,
        text=g.text,
        translation=g.translation,
        dim=g.dim,
        faint=g.faint,
        accent=g.accent,
        accent_text=g.accent_text,
        focus=g.focus,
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
