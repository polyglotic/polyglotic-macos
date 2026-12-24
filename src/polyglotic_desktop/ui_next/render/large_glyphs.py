"""Byte- and entry-bounded glyph pixmap cache for text above Qt's 64 px cache.

Qt 6's `QRasterPaintEngine` stops caching glyph bitmaps above 64 physical
pixels (`font.pixelSize() * dpr > 64`) and software-rasterizes each glyph
from its vector outline on every paint. Caching each
large glyph once as a tight premultiplied `QPixmap` at full RGB opacity and
blitting with `painter.setOpacity` restores glyph caching across arrivals,
glides, live updates, outlines and word-link colours.

- Translucent runs (`painter.opacity() * alpha < 1.0`) whose glyphs overlap
  (Arabic cursive joins, Devanagari shirorekha, combining marks) composite
  into one run-sized scratch `QImage` at full opacity and blit once, avoiding
  double-blended join seams.
- The byte ceiling scales with `dpr ** 2` up to `LARGE_GLYPH_CACHE_MAX_MB`
  (preserving glyph count at 2.0x DPR where ARGB32 glyphs cost 4x bytes;
  Format_Alpha8 masks proved too slow per frame in Qt 6's raster engine),
  and solid outline passes fuse into one cached halo pixmap per glyph.
- Entry count is capped by `LARGE_GLYPH_CACHE_ENTRIES` so 0-byte empty rects
  cannot grow unbounded, and the oversized-glyph fallback restores the pen.
"""

from __future__ import annotations

import math
from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import (
    QColor,
    QGlyphRun,
    QGuiApplication,
    QImage,
    QPaintEngine,
    QPainter,
    QPixmap,
    QTransform,
)

from polyglotic_desktop.ui_next.kit import caption_faces
from polyglotic_desktop.ui_next.views.card_window_defaults import (
    LARGE_GLYPH_CACHE_ENTRIES,
    LARGE_GLYPH_CACHE_MAX_MB,
    LARGE_GLYPH_CACHE_MB,
    LARGE_GLYPH_MIN_PX,
)

if TYPE_CHECKING:
    from PySide6.QtGui import QRawFont, QTextLayout

_UNTURNED = (
    QTransform.TransformationType.TxNone,
    QTransform.TransformationType.TxTranslate,
    QTransform.TransformationType.TxScale,
)
_PAD_PX = 2.0
_AA_OVERLAP_PX = 0.5
_SUBPIXEL_BINS = 4


@dataclass(slots=True)
class _GlyphBitmap:
    pixmap: QPixmap
    origin_x: float
    origin_y: float
    tight_left: float
    tight_top: float
    tight_right: float
    tight_bottom: float
    nbytes: int


def _copies_exactly(painter: QPainter) -> bool:
    """True when `painter` blits pixel-for-pixel on Qt's raster engine."""
    engine = painter.paintEngine()
    if engine is None or engine.type() is not QPaintEngine.Type.Raster:
        return False
    ratio = painter.device().devicePixelRatioF()
    to_device = painter.deviceTransform()
    return (
        to_device.type() in _UNTURNED
        and to_device.m11() == ratio
        and to_device.m22() == ratio
        and to_device.dx() == round(to_device.dx())
        and to_device.dy() == round(to_device.dy())
    )


def _byte_limit(dpr: float) -> int:
    """Byte ceiling scaled by physical pixel area (`dpr ** 2`), bounded by MAX_MB."""
    scaled_mb = min(
        LARGE_GLYPH_CACHE_MB.value * max(1.0, dpr * dpr),
        LARGE_GLYPH_CACHE_MAX_MB.value,
    )
    return int(scaled_mb * 1024 * 1024)


def _has_overlap(boxes: list[tuple[float, float, float, float]]) -> bool:
    """True when any two tight glyph boxes intersect (LTR, RTL, or marks)."""
    ordered = sorted(boxes)
    for i in range(len(ordered)):
        _, y0, x1, y1 = ordered[i]
        for j in range(i + 1, len(ordered)):
            bx0, by0, _, by1 = ordered[j]
            if bx0 >= x1:
                break
            if by0 < y1 and y0 < by1:
                return True
    return False


def _glyph_box(
    left: float, top: float, right: float, bottom: float, dpr: float
) -> tuple[float, float, int, int]:
    ox = math.floor((left - _PAD_PX) * dpr) / dpr
    oy = math.floor((top - _PAD_PX) * dpr) / dpr
    pw = math.ceil((right + _PAD_PX - ox) * dpr)
    ph = math.ceil((bottom + _PAD_PX - oy) * dpr)
    return ox, oy, pw, ph


def _rasterize_glyph(
    raw: QRawFont,
    gid: int,
    ox: float,
    oy: float,
    pw: int,
    ph: int,
    dpr: float,
    rgb: int,
    sub_x: float = 0.0,
    sub_y: float = 0.0,
) -> QPixmap:
    """Rasterize one glyph at full RGB opacity into a tight premultiplied pixmap."""
    pm = QPixmap(pw, ph)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    single = QGlyphRun()
    single.setRawFont(raw)
    single.setGlyphIndexes([gid])
    single.setPositions([QPointF(sub_x - ox, sub_y - oy)])
    with QPainter(pm) as pm_painter:
        pm_painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pm_painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        pm_painter.setPen(QColor.fromRgb(rgb))
        pm_painter.drawGlyphRun(QPointF(0.0, 0.0), single)
    return pm


def _draw_fallback_glyph(
    painter: QPainter,
    at: QPointF,
    raw: QRawFont,
    gid: int,
    pos: QPointF,
    rgb: int,
    offsets: Sequence[tuple[float, float]],
) -> None:
    """Draw one oversized glyph directly while preserving the painter's pen."""
    single = QGlyphRun()
    single.setRawFont(raw)
    single.setGlyphIndexes([gid])
    single.setPositions([pos])
    old_pen = painter.pen()
    try:
        painter.setPen(QColor.fromRgb(rgb))
        if offsets:
            ax, ay = at.x(), at.y()
            for dx, dy in offsets:
                painter.drawGlyphRun(QPointF(ax + dx, ay + dy), single)
        else:
            painter.drawGlyphRun(at, single)
    finally:
        painter.setPen(old_pen)


class LargeGlyphCache:
    """LRU cache of rasterized large-text glyphs bounded by bytes and entries."""

    def __init__(self) -> None:
        self._entries: OrderedDict[tuple[object, ...], _GlyphBitmap] = OrderedDict()
        self._bytes = 0
        self._app_id: int | None = None
        self._generation = -1

    @property
    def bytes_used(self) -> int:
        return self._bytes

    def __len__(self) -> int:
        return len(self._entries)

    def clear(self) -> None:
        self._entries.clear()
        self._bytes = 0

    def _evict(self, byte_limit: int, entry_limit: int) -> None:
        while len(self._entries) > entry_limit or (
            self._bytes > byte_limit and self._entries
        ):
            _, evicted = self._entries.popitem(last=False)
            self._bytes -= evicted.nbytes

    def _sync_context(self) -> None:
        app = QGuiApplication.instance()
        app_id = id(app) if app is not None else None
        if app_id != self._app_id:
            self.clear()
            self._app_id = app_id
            if app is not None:
                app.aboutToQuit.connect(self.clear)
        if self._generation != caption_faces.generation:
            self.clear()
            self._generation = caption_faces.generation

    def _build_entry(
        self,
        raw: QRawFont,
        gid: int,
        dpr: float,
        rgb: int,
        limit: int,
        offsets: Sequence[tuple[float, float]],
        sub_x: float = 0.0,
        sub_y: float = 0.0,
    ) -> _GlyphBitmap | None:
        """Rasterize one glyph (or fused outline halo); None if oversized."""
        rect = raw.boundingRect(gid)
        if rect.isEmpty():
            return _GlyphBitmap(QPixmap(), 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0)
        left, top = rect.left() + sub_x, rect.top() + sub_y
        right, bottom = rect.right() + sub_x, rect.bottom() + sub_y
        base_ox, base_oy, base_pw, base_ph = _glyph_box(left, top, right, bottom, dpr)
        if offsets:
            min_dx, max_dx = min(dx for dx, _ in offsets), max(dx for dx, _ in offsets)
            min_dy, max_dy = min(dy for _, dy in offsets), max(dy for _, dy in offsets)
            ox, oy, pw, ph = _glyph_box(
                left + min_dx, top + min_dy, right + max_dx, bottom + max_dy, dpr
            )
        else:
            min_dx = max_dx = min_dy = max_dy = 0.0
            ox, oy, pw, ph = base_ox, base_oy, base_pw, base_ph
        nbytes = pw * ph * 4
        if base_pw <= 0 or base_ph <= 0 or pw <= 0 or ph <= 0 or nbytes > limit:
            return None
        base_pm = _rasterize_glyph(
            raw, gid, base_ox, base_oy, base_pw, base_ph, dpr, rgb, sub_x, sub_y
        )
        if offsets:
            # Rasterize the vector glyph once, then stamp the snapped outline offsets.
            pm = QPixmap(pw, ph)
            pm.setDevicePixelRatio(dpr)
            pm.fill(Qt.GlobalColor.transparent)
            with QPainter(pm) as halo_painter:
                for dx, dy in offsets:
                    sx = round((base_ox + dx - ox) * dpr) / dpr
                    sy = round((base_oy + dy - oy) * dpr) / dpr
                    halo_painter.drawPixmap(QPointF(sx, sy), base_pm)
        else:
            pm = base_pm
        return _GlyphBitmap(
            pm,
            ox,
            oy,
            rect.left() + min_dx,
            rect.top() + min_dy,
            rect.right() + max_dx,
            rect.bottom() + max_dy,
            nbytes,
        )

    def draw_run(
        self,
        painter: QPainter,
        at: QPointF,
        run: QGlyphRun,
        colour: QColor,
        *,
        offsets: Sequence[tuple[float, float]] = (),
        _copies_exact: bool | None = None,
    ) -> bool:
        """Draw `run` from cached glyph pixmaps when above the raster threshold.

        Returns True if handled (including fully transparent runs), or False
        when the caller should paint `run` directly through Qt.
        """
        if run.overline() or run.underline() or run.strikeOut():
            return False
        raw = run.rawFont()
        dpr = painter.device().devicePixelRatioF()
        if raw.pixelSize() * dpr <= LARGE_GLYPH_MIN_PX.value:
            return False
        if not (
            _copies_exact if _copies_exact is not None else _copies_exactly(painter)
        ):
            return False
        alpha = colour.alphaF()
        if alpha <= 0.0:
            return True
        self._sync_context()
        rgb = colour.rgb() & 0x00FFFFFF
        offset_key = tuple((round(dx * dpr), round(dy * dpr)) for dx, dy in offsets)
        font_key = (
            raw.familyName(),
            raw.styleName(),
            round(raw.pixelSize(), 2),
            int(raw.weight()),
            int(raw.style().value),
            int(raw.hintingPreference().value),
            round(dpr, 4),
            rgb,
            offset_key,
        )
        gids = run.glyphIndexes()
        positions = run.positions()
        if not gids:
            return True
        limit = _byte_limit(dpr)
        entry_limit = int(LARGE_GLYPH_CACHE_ENTRIES.value)
        if self._bytes > limit or len(self._entries) > entry_limit:
            self._evict(limit, entry_limit)
        ax, ay = at.x(), at.y()
        scale = dpr * _SUBPIXEL_BINS
        base_opacity = painter.opacity()
        faded = alpha < 1.0
        # Cached runs (including COLR/CPAL colour emoji) fade uniformly via
        # painter opacity so emoji dim alongside receding or fading text.
        translucent = base_opacity * alpha < 1.0
        blits: list[tuple[int, int, QPixmap]] | None = [] if translucent else None
        boxes: list[tuple[float, float, float, float]] | None = (
            [] if translucent else None
        )
        if faded:
            painter.setOpacity(base_opacity * alpha)
        try:
            for gid, pos in zip(gids, positions, strict=True):
                gx, gy = ax + pos.x(), ay + pos.y()
                base_x, phase_x = divmod(round(gx * scale), _SUBPIXEL_BINS)
                base_y, phase_y = divmod(round(gy * scale), _SUBPIXEL_BINS)
                key = (font_key, gid, phase_x, phase_y)
                entry = self._entries.get(key)
                if entry is not None:
                    self._entries.move_to_end(key)
                else:
                    sub_x, sub_y = phase_x / scale, phase_y / scale
                    entry = self._build_entry(
                        raw, gid, dpr, rgb, limit, offsets, sub_x, sub_y
                    )
                    if entry is None:
                        _draw_fallback_glyph(painter, at, raw, gid, pos, rgb, offsets)
                        continue
                    self._entries[key] = entry
                    self._bytes += entry.nbytes
                    self._evict(limit, entry_limit)
                if not entry.pixmap.isNull():
                    px = base_x + round(entry.origin_x * dpr)
                    py = base_y + round(entry.origin_y * dpr)
                    if blits is not None and boxes is not None:
                        blits.append((px, py, entry.pixmap))
                        boxes.append(
                            (
                                gx + entry.tight_left - _AA_OVERLAP_PX,
                                gy + entry.tight_top - _AA_OVERLAP_PX,
                                gx + entry.tight_right + _AA_OVERLAP_PX,
                                gy + entry.tight_bottom + _AA_OVERLAP_PX,
                            )
                        )
                    else:
                        painter.drawPixmap(QPointF(px / dpr, py / dpr), entry.pixmap)
            if blits:
                if len(blits) > 1 and boxes is not None and _has_overlap(boxes):
                    min_x = min(px for px, _, _ in blits)
                    min_y = min(py for _, py, _ in blits)
                    max_x = max(px + pm.width() for px, _, pm in blits)
                    max_y = max(py + pm.height() for _, py, pm in blits)
                    scratch = QImage(
                        max_x - min_x,
                        max_y - min_y,
                        QImage.Format.Format_ARGB32_Premultiplied,
                    )
                    scratch.setDevicePixelRatio(dpr)
                    scratch.fill(Qt.GlobalColor.transparent)
                    with QPainter(scratch) as scratch_painter:
                        for px, py, pm in blits:
                            scratch_painter.drawPixmap(
                                QPointF((px - min_x) / dpr, (py - min_y) / dpr), pm
                            )
                    painter.drawImage(QPointF(min_x / dpr, min_y / dpr), scratch)
                else:
                    for px, py, pm in blits:
                        painter.drawPixmap(QPointF(px / dpr, py / dpr), pm)
        finally:
            if faded:
                painter.setOpacity(base_opacity)
        return True


_GLYPHS = LargeGlyphCache()


def is_large_layout(painter: QPainter, layout: QTextLayout) -> bool:
    """True when `layout` sits above Qt's raster glyph cache threshold."""
    font = layout.font()
    px = font.pixelSize()
    if px <= 0:
        px = round(font.pointSizeF() * 96 / 72)
    dpr = painter.device().devicePixelRatioF()
    return px * dpr > LARGE_GLYPH_MIN_PX.value and _copies_exactly(painter)


def draw_glyph_runs(
    painter: QPainter,
    at: QPointF,
    runs: Sequence[QGlyphRun],
    colour: QColor,
    *,
    offsets: Sequence[tuple[float, float]] = (),
) -> None:
    """Draw `runs` in `colour`, caching glyphs above `LARGE_GLYPH_MIN_PX`."""
    if not runs:
        return
    if not _copies_exactly(painter):
        painter.setPen(colour)
        if offsets:
            ax, ay = at.x(), at.y()
            for run in runs:
                for dx, dy in offsets:
                    painter.drawGlyphRun(QPointF(ax + dx, ay + dy), run)
        else:
            for run in runs:
                painter.drawGlyphRun(at, run)
        return
    pen_set = False
    for run in runs:
        if not _GLYPHS.draw_run(
            painter, at, run, colour, offsets=offsets, _copies_exact=True
        ):
            if not pen_set:
                painter.setPen(colour)
                pen_set = True
            if offsets:
                ax, ay = at.x(), at.y()
                for dx, dy in offsets:
                    painter.drawGlyphRun(QPointF(ax + dx, ay + dy), run)
            else:
                painter.drawGlyphRun(at, run)
