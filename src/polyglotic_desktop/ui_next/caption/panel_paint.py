"""Caption panel chrome, listening cues and lock geometry."""

from __future__ import annotations

import math
from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QPaintEngine,
    QPainter,
    QPen,
    QPixmap,
    QTextLayout,
    QTextOption,
    QTransform,
)
from PySide6.QtWidgets import QApplication

from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.glyphs import Glyph, paint
from polyglotic_desktop.ui_next.render.caption_layout import draw_text_edge
from polyglotic_desktop.ui_next.render.caption_paint import MARK_RADIUS
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views.caption_window import (
    LIGHT_ICON,
    LIGHT_PANEL,
    LIGHT_SAVED,
    CaptionLook,
    TextEdge,
)
from polyglotic_desktop.ui_next.views.card_window_defaults import CAPTION_HOVER_ALPHA
from polyglotic_desktop.ui_next.views.contrast import (
    AA_TEXT,
    contrast,
    contrast_alpha,
    minimum_panel_opacity,
    readable_on,
)

if TYPE_CHECKING:
    from PySide6.QtCore import QRect

    from polyglotic_desktop.core.listening.sources import SourceId

GLYPH_PX = 12

BAND_HEIGHT = 28
"""The hover band over the top of the canvas, in pixels at 100 % text size:
it grows with Windows' text size (`band_height`), as does all the window's
chrome - its captions keep the window's own text size (A- / A+)."""


def band_height() -> int:
    """The hover band's height at the text size now."""
    return style.px(BAND_HEIGHT)


BAND_ALPHA = 0.6
"""Normal hover bar opacity (0–1). Its controls can need more on a clear panel."""

MARK_THICK = 4.0
"""The listening mark's reference thickness at 100% text size."""
MARK_TRACK_ALPHA = 0.22
"""The dots' faint and lit alpha, in the window's original colour."""
MARK_LIT_ALPHA = 0.8
LOCKED_ALPHA = 0.55
"""The locked corner's words: faint, to be seen when looked for."""
LOCK_SPOT_AROUND = 10
"""How far past the locked corner's lock and hotkey resting the mouse
offers Unlock (`UnlockSpot`)."""
TEXT = "#e9ecf2"
TEXT_DIM = "#a0a8b6"
ACCENT = "#7c9cff"
HOVER_BLOCK_PAD_X = 6.0
"""Horizontal padding of the soft tint around a hovered caption block, in px."""
HOVER_BLOCK_PAD_Y = 3.0
"""Vertical padding of the soft tint around a hovered caption block, in px."""
HIT_TESTED = QColor(0, 0, 0, 1)
"""Under an unlocked window's panel, to its square corners: Windows passes
the mouse through a translucent window's pixels that have no alpha at all,
and the panel's rounded corners left a third of each corner's resize zone
(`placement.CORNER_ZONE`) bare - a press on a window's very corner reached
the app underneath instead. One step of alpha is too little to see.
"""


def _tr(text: str) -> str:
    return QApplication.translate("CaptionWindow", text)


LOADING_PERIOD = 1.2
"""Seconds for the listening mark's dots to light up in turn once."""
DOT_PX = 3.0
"""A dot's radius at 100 % text size."""


def _back_cue(painter: QPainter, box: QRectF) -> None:
    """The cues straddle Light's edge and shadow even at full panel opacity."""
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(LIGHT_PANEL))
    painter.drawRoundedRect(box, MARK_RADIUS, MARK_RADIUS)


def paint_loading(
    painter: QPainter,
    at: QPointF,
    scale: float,
    color: QColor,
    now: float | None,
    *,
    light: bool = False,
) -> QRect:
    """Draw the three-dot listening mark for a caption on its way."""
    phase = 0.0 if now is None else now / LOADING_PERIOD
    middle = at.y() + MARK_THICK * scale / 2
    return paint_dots(painter, at.x(), middle, scale, color, phase, light=light)


def dot_inks(
    phase: float, track: float = MARK_TRACK_ALPHA
) -> tuple[float, float, float]:
    """The three dots' ink at `phase`: each lights up in turn."""
    inks = []
    for i in range(3):
        t = (phase - i / 3.0) % 1.0
        lit = max(0.0, 1.0 - 2.0 * t)
        inks.append(track + (MARK_LIT_ALPHA - track) * lit)
    return inks[0], inks[1], inks[2]


def paint_dots(
    painter: QPainter, left: float, middle: float, scale: float, color: QColor,
    phase: float, *, light: bool = False,
) -> QRect:  # fmt: skip
    """The Lab's three dots, from `left`, centred on `middle`; still at
    phase 0 (Windows' animations off: the first lit)."""
    radius = DOT_PX * scale
    step = radius * 3.2
    bounds = QRectF(left, middle - radius, 2 * (radius + step), 2 * radius)
    bounds.adjust(-2, -2, 2, 2)
    if light:
        _back_cue(painter, bounds)
        track = contrast_alpha(color.name(), LIGHT_PANEL, 0.0)
    else:
        painter.setPen(Qt.PenStyle.NoPen)
        track = MARK_TRACK_ALPHA
    for i, ink in enumerate(dot_inks(phase, track)):
        dot = QColor(color)
        dot.setAlphaF(ink)
        painter.setBrush(dot)
        centre = QPointF(left + radius + i * step, middle)
        painter.drawEllipse(centre, radius, radius)
    return bounds.toAlignedRect()


LABEL_CONTRAST = 7.0
"""A label's colour against the look's panel at least: WCAG's 7:1 for small
type, so it still clears 4.5:1 drawn a little faint over a panel that
isn't quite solid (Paper's: 94 %)."""


def whose_captions(source: SourceId, name: str) -> str:
    """An empty window's second line: whose captions will appear in it -
    for everything the PC plays, a new learner's first window, that
    anything it plays
    is captioned there ("Everything the PC
    plays's captions" doesn't read)."""
    if source == WHOLE_SYSTEM:
        return pc_or_mac(
            _tr("Everything the PC plays is captioned here"),
            _tr("Everything the Mac plays is captioned here"),
        )
    return _tr("{app}'s captions appear here").format(app=name)


BAR_CONTRAST = 4.5
"""Use text contrast for the bar so icons stay legible over
translucent panels."""

LIGHT_DANGER = "#b42318"
"""High-contrast crimson for Stop on light panels (MARGIN.light.DANGER)."""
DARK_DANGER = "#ff5050"
"""Recording Stop red on dark panels."""


@dataclass(frozen=True, slots=True)
class BarInk:
    """The colours of a window's own chrome on its panel - the top bar's
    words and icons, the hover behind its buttons and the locked corner -
    following the panel's colour (`bar_ink`)."""

    text: str
    dim: str
    disabled: str
    accent: str
    shade: str
    """"r,g,b" of what lightens or darkens a button under the mouse:
    white on a dark panel, black on a light one."""
    danger: str = DARK_DANGER
    light: bool = False


@lru_cache(maxsize=64)
def bar_ink(background: str) -> BarInk:
    """The chrome's colours on a panel of `background` ("#rrggbb"): the
    usual light ones on a dark panel, darkened until readable on a light
    one."""
    light = contrast("#000000", background) > contrast("#ffffff", background)
    return BarInk(
        text=LIGHT_ICON
        if background == LIGHT_PANEL
        else readable_on(TEXT, background, BAR_CONTRAST),
        dim=readable_on(TEXT_DIM, background, BAR_CONTRAST),
        disabled=readable_on(TEXT_DIM, background, 3.0),
        accent=readable_on(ACCENT, background, BAR_CONTRAST if light else 3.0),
        shade="0,0,0" if light else "255,255,255",
        danger=readable_on(
            LIGHT_DANGER if light else DARK_DANGER, background, BAR_CONTRAST
        ),
        light=light,
    )


@lru_cache(maxsize=256)
def band_alpha(background: str, panel_opacity: float) -> float:
    """Opacity for the controls alone over the learner's chosen panel."""
    ink = bar_ink(background)
    required = max(
        minimum_panel_opacity(background, ink.text, ink.dim, BAR_CONTRAST),
        minimum_panel_opacity(background, ink.accent, ink.disabled, 3.0),
        minimum_panel_opacity(background, ink.danger, ink.text, BAR_CONTRAST),
    )
    if panel_opacity >= required:
        return BAND_ALPHA
    # Combined alpha = panel + band * (1 - panel).
    return max(BAND_ALPHA, (required - panel_opacity) / (1 - panel_opacity))


def shade(ink: BarInk, alpha: int) -> QColor:
    """What lightens or darkens on the panel at `alpha` (0-255): white on a
    dark panel, black on a light one (`BarInk.shade`) - a hovered word, the
    hovered window's edge, a joined window's dividers."""
    red, green, blue = (int(c) for c in ink.shade.split(","))
    return QColor(red, green, blue, alpha)


PANEL_RADIUS = 12  # logical px, shared with its shadow
LIGHT_EDGE = "#141820"
LIGHT_EDGE_ALPHA = 0.14
LIGHT_SHADOW_ALPHA = 0.18
LIGHT_SHADOW_WIDTH = 5  # logical px inside the window, outside the panel


@dataclass(frozen=True, slots=True)
class PanelInsets:
    """Insets (logical px) from the widget rect to the painted panel border."""

    left: int = 0
    top: int = 0
    right: int = 0
    bottom: int = 0


def panel_insets(
    background: str,
    *,
    inner_left: bool = False,
    inner_right: bool = False,
) -> PanelInsets:
    """Reserve the shadow ring in every theme, keeping joined seams flush."""
    margin = LIGHT_SHADOW_WIDTH
    return PanelInsets(
        left=0 if inner_left else margin,
        top=margin,
        right=0 if inner_right else margin,
        bottom=margin,
    )


def band_bottom_y(background: str) -> int:
    """Bottom y-coordinate (logical px in canvas coords) of the painted band."""
    return panel_insets(background).top + band_height()


def draw_panel(
    painter: QPainter,
    area: QRectF,
    color: QColor,
    edge: QColor | None,
    divider: QColor | None,
) -> None:
    """A caption window's panel over `area` (a joined window's column's
    runs on past its inner sides): a rounded rectangle in `color`, with a 1
    px `edge` if one, and a 1 px `divider` down the window's own left side
    from the column before, if one."""
    if color.name() == LIGHT_PANEL:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        shadow = QColor(LIGHT_EDGE)
        for offset in range(1, LIGHT_SHADOW_WIDTH + 1):
            shadow.setAlphaF(
                LIGHT_SHADOW_ALPHA * (1 - offset / (LIGHT_SHADOW_WIDTH + 1)) ** 2
            )
            painter.setPen(QPen(shadow, 1))
            painter.drawRoundedRect(
                area.adjusted(-offset, -offset, offset, offset),
                PANEL_RADIUS,
                PANEL_RADIUS,
            )
    painter.setBrush(color)
    painter.setPen(QPen(edge, 1) if edge is not None else Qt.PenStyle.NoPen)
    painter.drawRoundedRect(
        area.adjusted(0.5, 0.5, -0.5, -0.5), PANEL_RADIUS, PANEL_RADIUS
    )
    if divider is not None:
        painter.setPen(QPen(divider, 1))
        painter.drawLine(QPointF(0.5, area.top() + 1), QPointF(0.5, area.bottom() - 1))


def copies_exactly(painter: QPainter) -> bool:
    """Whether a picture copied with `painter` lands pixel for pixel: Qt's
    own raster drawing, at the screen's scale alone and moved by whole
    pixels - a window's own paint. A window drawn smaller (the UI lab's
    screen of windows: the scale is in the device's transform, not the
    painter's own) or a painter recording what's drawn rather than
    drawing it gets the drawing itself."""
    engine = painter.paintEngine()
    if engine is None or engine.type() is not QPaintEngine.Type.Raster:
        return False
    ratio = painter.device().devicePixelRatioF()
    to_device = painter.deviceTransform()
    return (
        to_device.type() in UNTURNED
        and to_device.m11() == ratio
        and to_device.m22() == ratio
        and to_device.dx() == round(to_device.dx())
        and to_device.dy() == round(to_device.dy())
    )


UNTURNED = (
    QTransform.TransformationType.TxNone,
    QTransform.TransformationType.TxTranslate,
    QTransform.TransformationType.TxScale,
)


def panel_picture(
    size: QSize,
    ratio: float,
    area: QRectF,
    color: QColor,
    edge: QColor | None,
    divider: QColor | None,
    hit_tested: bool = False,
) -> QPixmap:
    """The panel (`draw_panel`) drawn once into a transparent picture
    `size` wide and high at the screen's scale `ratio`: copied onto a
    window painted at that scale, the same pixels as drawn there."""
    picture = QPixmap(math.ceil(size.width() * ratio), math.ceil(size.height() * ratio))
    picture.setDevicePixelRatio(ratio)
    picture.fill(HIT_TESTED if hit_tested else Qt.GlobalColor.transparent)
    painter = QPainter(picture)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    draw_panel(painter, area, color, edge, divider)
    painter.end()
    return picture


type PanelCache = tuple[tuple[object, ...], QPixmap]


def _sides(inner_left: bool, inner_right: bool) -> tuple[float, float]:
    """Extend joined columns under their neighbours to square the seams."""
    return (16.0 if inner_left else 0.0), (16.0 if inner_right else 0.0)


def paint_panel(
    painter: QPainter,
    rect: QRect,
    top: float,
    bottom: float,
    look: CaptionLook,
    bar: BarInk,
    inner: tuple[bool, bool],
    kept: PanelCache | None,
    *,
    hovered: bool,
    hit_tested: bool,
    dragging: bool,
) -> PanelCache | None:
    """Cache only raster paints at the screen scale. Drag sizes are transient."""
    color = QColor(look.background)
    color.setAlphaF(look.text_opacity)
    edge = shade(bar, 46) if hovered else None
    if look.background == LIGHT_PANEL:
        edge = QColor(LIGHT_EDGE)
        edge.setAlphaF(LIGHT_EDGE_ALPHA)
    left, right = _sides(*inner)
    divider = shade(bar, 38) if left else None
    width = rect.width()
    area = QRectF(-left, top, width + left + right, bottom - top)
    insets = panel_insets(look.background, inner_left=inner[0], inner_right=inner[1])
    area.adjust(insets.left, insets.top, -insets.right, -insets.bottom)
    if copies_exactly(painter):
        ratio = painter.device().devicePixelRatioF()
        height = max(rect.height(), math.ceil(bottom))
        drawn = (
            width, height, top, bottom, ratio, color.rgba(),
            edge.rgba() if edge else None, left, right,
            divider.rgba() if divider else None, hit_tested,
        )  # fmt: skip
        if kept is not None and kept[0] == drawn:
            painter.drawPixmap(QPointF(), kept[1])
            return kept
        if not dragging:
            picture = panel_picture(
                QSize(width, height), ratio, area, color, edge, divider, hit_tested
            )
            painter.drawPixmap(QPointF(), picture)
            return drawn, picture
    if hit_tested:
        painter.fillRect(rect, HIT_TESTED)
    draw_panel(painter, area, color, edge, divider)
    return kept


def paint_band(
    painter: QPainter, look: CaptionLook, width: int, inner: tuple[bool, bool]
) -> None:
    """Paint the band above the caption clip edge."""
    color = QColor(look.background)
    color.setAlphaF(band_alpha(look.background, look.opacity))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    inner_left, inner_right = inner
    left, right = _sides(*inner)
    insets = panel_insets(
        look.background,
        inner_left=inner_left,
        inner_right=inner_right,
    )
    painter.drawRoundedRect(
        QRectF(
            insets.left + 1 - left,
            insets.top + 1,
            max(0.0, width - 2 - insets.left - insets.right + left + right),
            band_height(),
        ),
        PANEL_RADIUS - 1,
        PANEL_RADIUS - 1,
    )


def paint_empty(
    painter: QPainter,
    size: QSize,
    face: QFont,
    look: CaptionLook,
    source: SourceId,
    name: str,
    text: str,
    listening: bool,
) -> None:
    """Show a capture message or the listening status and source."""
    waiting = QColor(readable_on(look.original, look.background, LABEL_CONTRAST))
    whose = QColor(waiting)
    whose.setAlphaF(0.75)
    font = QFont(face)
    font.setPixelSize(style.px(15))
    font.setWeight(QFont.Weight.DemiBold)
    small = QFont(face)
    small.setPixelSize(style.px(13))
    width = size.width() - 2 * PAD
    if text and not listening:
        layout = QTextLayout(text, small)
        option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        layout.beginLayout()
        height = 0.0
        while (line := layout.createLine()).isValid():
            line.setLineWidth(max(1, width))
            line.setPosition(QPointF(0, height))
            height += line.height()
        layout.endLayout()
        at = QPointF(PAD, max(0.0, (size.height() - height) / 2))
        painter.save()
        if look.opacity < minimum_panel_opacity(
            look.background, waiting.name(), waiting.name(), AA_TEXT
        ):
            draw_text_edge(painter, layout, at, waiting, TextEdge.OUTLINE)
        painter.setPen(waiting)
        layout.draw(painter, at)
        painter.restore()
        return
    middle = size.height() / 2
    tall = QFontMetrics(font).height()
    heading = _tr("Listening…") if listening else _tr("Waiting for audio…")
    subtitle = whose_captions(source, name)
    painter.save()
    if look.opacity < minimum_panel_opacity(
        look.background, waiting.name(), whose.name(), AA_TEXT
    ):
        whose.setAlphaF(1.0)
        option = QTextOption(Qt.AlignmentFlag.AlignHCenter)
        for label, font_face, colour, top in (
            (heading, font, waiting, middle - tall),
            (subtitle, small, whose, middle + 2),
        ):
            layout = QTextLayout(label, font_face)
            layout.setTextOption(option)
            layout.beginLayout()
            line = layout.createLine()
            if line.isValid():
                line.setLineWidth(width)
                line.setPosition(QPointF(0.0, 0.0))
            layout.endLayout()
            at = QPointF(PAD, top)
            draw_text_edge(painter, layout, at, colour, TextEdge.OUTLINE)
            painter.setPen(colour)
            layout.draw(painter, at)
    else:
        painter.setPen(waiting)
        painter.setFont(font)
        painter.drawText(
            QRectF(PAD, middle - tall, width, tall),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom,
            heading,
        )
        painter.setPen(whose)
        painter.setFont(small)
        painter.drawText(
            QRectF(PAD, middle + 2, width, tall),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            subtitle,
        )
    painter.restore()


def paint_mark(
    painter: QPainter,
    height: int,
    text_size: float,
    look: CaptionLook,
    now: float | None,
) -> QRect:
    """The listening mark under the newest caption, as the Lab says
    (`paint_loading`). In the window's original colour."""
    scale = min(text_size, 1.6)
    thick = MARK_THICK * scale
    # Centre the dots between the last caption and the painted panel edge.
    middle = height - math.ceil((PAD + LIGHT_SHADOW_WIDTH) / 2)
    return paint_loading(
        painter,
        QPointF(PAD + 3, middle - thick / 2),
        scale,
        QColor(look.original),
        now,
        light=look.background == LIGHT_PANEL,
    )


type LockParts = tuple[QRectF, QRectF, QFont]


def locked_parts(size: QSize, face: QFont, keys: str) -> LockParts:
    font = QFont(face)
    font.setPixelSize(style.px(12))
    width = QFontMetrics(font).horizontalAdvance(keys) if keys else 0
    side = style.px(GLYPH_PX)
    gap = 4 if keys else 0
    right = size.width() - PAD
    middle = size.height() - PAD / 2
    lock = QRectF(right - width - gap - side, middle - side / 2, side, side)
    return lock, QRectF(right - width, middle - side, width, 2 * side), font


def lock_spot(parts: LockParts, rect: QRect) -> QRect:
    lock, keys, _ = parts
    spot = lock.united(keys) if keys.width() else QRectF(lock)
    spot.adjust(-LOCK_SPOT_AROUND, -LOCK_SPOT_AROUND, 0, 0)
    spot.setRight(rect.width())
    spot.setBottom(rect.height())
    return spot.toAlignedRect() & rect


def paint_locked(
    painter: QPainter, parts: LockParts, bar: BarInk, background: str, keys: str
) -> None:
    lock, at, font = parts
    color = QColor(bar.text)
    if background == LIGHT_PANEL:
        hint = QRectF(lock)
        hint.setRight(at.right())
        _back_cue(painter, hint.adjusted(-MARK_RADIUS, -1, MARK_RADIUS, 1))
    else:
        color.setAlphaF(LOCKED_ALPHA)
    paint(painter, Glyph.LOCK, lock, color)
    if keys:
        painter.setPen(color)
        painter.setFont(font)
        painter.drawText(
            at, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, keys
        )


def paint_line_tint(
    painter: QPainter,
    rect: QRectF,
    width: int,
    look: CaptionLook,
    bar: BarInk,
    *,
    saved: bool,
) -> None:
    """Tint a hovered or saved caption block."""
    alpha = round(255 * CAPTION_HOVER_ALPHA.value * look.text_opacity)
    if alpha <= 0:
        return
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(
        QColor(LIGHT_SAVED)
        if saved and look.background == LIGHT_PANEL
        else shade(bar, alpha)
    )
    left = max(2.0, PAD - HOVER_BLOCK_PAD_X)
    block = QRectF(
        left,
        rect.top() - HOVER_BLOCK_PAD_Y,
        max(0.0, width - 2 * left),
        rect.height() + 2.0 * HOVER_BLOCK_PAD_Y,
    )
    painter.drawRoundedRect(block, MARK_RADIUS, MARK_RADIUS)
