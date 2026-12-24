"""Read and draw pronunciation above the original text of a saved sentence."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import replace

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QWidget

from polyglotic_desktop.core.lexicon.readings import Reading
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.saved_parts.reading_selection import (
    SelectableRubyMixin,
    _word_bounds,
)
from polyglotic_desktop.ui_next.saved_parts.readings_source import (
    DEFAULT_READING_APPEARANCE,
    ReadingAppearance,
    ReadingColorizer,
    SentenceReadings,
)

__all__ = [
    "DEFAULT_READING_APPEARANCE",
    "ReadingAppearance",
    "ReadingColorizer",
    "ReadingSentenceLabel",
    "SentenceReadings",
    "_word_bounds",
]

_METRICS_KEPT = 32
"""Per-label cached (width -> (widest, height)) entries before clearing."""
_MAX_WIDTH = 10**9
_LEFT_BEARINGS_KEPT = 256
_LEFT_BEARINGS: dict[tuple[str, str], float] = {}


def _leading_pad(ruby: reading_lines.Ruby | None) -> float:
    """Keep left-edge pinyin/diacritics (e.g. 'duì') inside the paint rect."""
    if ruby is None or not ruby.readings:
        return 0.0
    pad = float(style.px(4))
    first = ruby.readings[0].text
    if first:
        key = (ruby.font.key(), first[0])
        bearing = _LEFT_BEARINGS.get(key)
        if bearing is None:
            if len(_LEFT_BEARINGS) >= _LEFT_BEARINGS_KEPT:
                _LEFT_BEARINGS.clear()
            bearing = QFontMetricsF(ruby.font).leftBearing(first[0])
            _LEFT_BEARINGS[key] = bearing
        if bearing < 0.0:
            pad = max(pad, math.ceil(-bearing) + 1.0)
    return pad


class ReadingSentenceLabel(SelectableRubyMixin):
    """Original sentence label that draws readings above text and underlines
    spoken words during Listen while staying a plain QLabel for text/selection."""

    def __init__(
        self,
        text: str,
        readings: Sequence[Reading] = (),
        appearance: ReadingAppearance = DEFAULT_READING_APPEARANCE,
        parent: QWidget | None = None,
        *,
        speaker_colour: str | None = None,
        links: Sequence[tuple[int, int, QColor]] = (),
        colour_words: bool = False,
        underline_links: bool = False,
        link_px: float = 2.2,
        underline_gap: float = 2.0,
        text_role: str = "TEXT",
    ) -> None:
        super().__init__(text, parent)
        self.setObjectName("words.sentence_original")
        self.setWordWrap(True)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._readings = tuple(readings)
        self._appearance = appearance
        self._speaker_colour = speaker_colour
        self._links = tuple(links)
        self._colour_words = colour_words
        self._underline_links = underline_links
        self._link_px = link_px
        self._underline_gap = underline_gap
        self._text_role = text_role
        self._surface_colors: tuple[str, str, str, str, bool] | None = None
        self._spoken_spans: tuple[tuple[int, int], ...] = ()
        self._last_colours: tuple[QColor | None, ...] = ()
        self._text_scale: float | None = None
        self._ruby_text = ""
        self._ruby: reading_lines.Ruby | None = None
        self._plain_bmp = True
        self._band = 0.0
        self._below_band = 0.0
        self._min_lead = 0.0
        self._metrics_cache: dict[int, tuple[float, float]] = {}
        self._width_ranges: list[tuple[int, int, float, float]] = []
        self._layout: QTextLayout | None = None
        self._layout_width = -1
        self._layout_range: tuple[int, int] = (0, -1)
        self._layout_metrics: tuple[float, float] = (0.0, 0.0)
        self._placed: (
            tuple[
                tuple[reading_lines.Placed, ...],
                tuple[reading_lines.Placed, ...],
            ]
            | None
        ) = None
        self._min_hint: QSize | None = None
        self._last_height = -1
        self._sel_anchor: int | None = None
        self._sel_head: int | None = None
        self._selecting = False
        self._needs_layout = bool(self._readings) or (
            self._underline_links and bool(self._links)
        )
        if self._needs_layout:
            policy = self.sizePolicy()
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)

    def _underline_extra(self) -> float:
        if not (self._underline_links and self._links):
            return 0.0
        px = self.font().pixelSize()
        if px <= 0:
            px = max(1, round(QFontMetricsF(self.font()).height()))
        scale = max(0.5, px / 21.0)
        return (self._underline_gap + self._link_px) * scale + 1.0

    @property
    def readings(self) -> tuple[Reading, ...]:
        return self._readings

    @property
    def appearance(self) -> ReadingAppearance:
        return self._appearance

    @property
    def links(self) -> tuple[tuple[int, int, QColor], ...]:
        return self._links

    @property
    def spoken_span(self) -> tuple[int, int] | None:
        return self._spoken_spans[0] if self._spoken_spans else None

    @property
    def spoken_spans(self) -> tuple[tuple[int, int], ...]:
        return self._spoken_spans

    @property
    def reading_colours_used(self) -> tuple[QColor | None, ...]:
        """Most recently computed reading colours (for Colour readings hook checks)."""
        return self._last_colours

    def _invalidate_layout(self) -> None:
        self._layout = None
        self._min_hint = None

    def setText(self, text: str) -> None:
        self._clear_custom_selection()
        self._invalidate_layout()
        super().setText(text)

    def set_spoken_span(self, span: tuple[int, int] | None) -> None:
        self.set_spoken_spans((span,) if span is not None else ())

    def set_spoken_spans(self, spans: Sequence[tuple[int, int]]) -> None:
        updated = tuple(spans)
        if updated == self._spoken_spans:
            return
        self._spoken_spans = updated
        self.update()

    def span_rects_for(self, start: int, end: int) -> list[QRectF]:
        from polyglotic_desktop.ui_next.render.caption_layout import span_rects

        layout, _, _, _ = self._text_layout_for(self.width())
        return span_rects(layout, start, end)

    def line_bands(self) -> list[tuple[float, float]]:
        layout, _, _, _ = self._text_layout_for(self.width())
        return [
            (layout.lineAt(i).y(), layout.lineAt(i).y() + layout.lineAt(i).height())
            for i in range(layout.lineCount())
        ]

    def _use_custom_paint(self) -> bool:
        return bool(self._readings) or bool(self._spoken_spans) or bool(self._links)

    def _ensure_ruby(self) -> None:
        # Font and style changes invalidate the layout in changeEvent. Check
        # the global scale and QLabel text (including clear()) on width probes.
        scale = style.text_scale()
        text = self.text()
        if (
            self._layout is not None
            and self._text_scale == scale
            and self._ruby_text == text
        ):
            return
        font = self.font()
        layout = QTextLayout(text, font)
        layout.setCacheEnabled(True)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        ruby: reading_lines.Ruby | None = None
        if self._readings:
            has_band = any(not r.mark for r in self._readings)
            base_px = font.pixelSize()
            if base_px <= 0:
                base_px = max(1, round(QFontMetricsF(font).height()))
            # Match WordTable's 12 px reading scale so readings stay >= 12 px
            # and on the interface's type scale at every text size.
            share = max(self._appearance.share, style.px(12) / base_px)
            ruby = reading_lines.ruby(
                text,
                self._readings,
                font,
                share=share,
                band=has_band,
            )
            if has_band and ruby.band > 0.0:
                min_band = math.ceil(base_px * 1.25)
                if ruby.band < min_band:
                    extra = min_band - ruby.band
                    ruby = replace(ruby, band=ruby.band + extra, drop=ruby.drop + extra)
            layout.setFormats(reading_lines.rooms(ruby))
        self._text_scale = scale
        self._ruby_text = text
        self._ruby = ruby
        self._plain_bmp = text.isascii() or all(ord(c) <= 0xFFFF for c in text)
        self._band = ruby.band if ruby is not None else 0.0
        self._below_band = (
            ruby.below_band if ruby is not None else 0.0
        ) + self._underline_extra()
        self._min_lead = _leading_pad(ruby)
        self._metrics_cache.clear()
        self._width_ranges.clear()
        self._layout = layout
        self._layout_width = -1
        self._layout_range = (0, -1)
        self._placed = None

    def _remember_metrics(self, width: int, widest: float, height: float) -> None:
        if len(self._metrics_cache) >= _METRICS_KEPT:
            self._metrics_cache.clear()
        self._metrics_cache[width] = (widest, height)

    def _build_layout(self, width: int) -> tuple[QTextLayout, float, float]:
        text = self._ruby_text
        ruby = self._ruby
        layout = self._layout
        assert layout is not None
        # Reflow the formatted text in place. Cursor positions belong to
        # the previous line breaks, even though the layout object survives.
        self._placed = None
        band = self._band
        below_band = self._below_band
        min_lead = self._min_lead
        y = 0.0
        widest = 0.0
        plain = self._plain_bmp
        before = ruby.before if ruby is not None else ()
        before_len = len(before)
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            if ruby is not None:
                start = line.textStart()
                if plain:
                    raw_lead = before[start] if 0 <= start < before_len else 0.0
                else:
                    raw_lead = reading_lines.lead(text, ruby, start)
                lead = max(raw_lead, min_lead)
            else:
                lead = 0.0
            line.setLineWidth(max(1.0, width - lead))
            line.setPosition(QPointF(lead, y + band))
            widest = max(widest, lead + line.naturalTextWidth())
            y += band + line.height() + below_band
        layout.endLayout()
        if y == 0.0:
            y = band + QFontMetricsF(layout.font()).height() + below_band
        single = layout.lineCount() <= 1
        lo = width if (single and text[-1:].isspace()) else math.ceil(widest) + 1
        hi = _MAX_WIDTH if single else width
        self._remember_metrics(width, widest, y)
        if lo <= hi:
            if len(self._width_ranges) >= _METRICS_KEPT:
                self._width_ranges.clear()
            self._width_ranges.append((lo, hi, widest, y))
        self._layout_width, self._layout_range = width, (lo, hi)
        self._layout_metrics = (widest, y)
        return layout, widest, y

    def _measure_for(self, width: int) -> tuple[float, float]:
        width = max(1, width)
        if (
            self._layout is not None
            and self._text_scale == style.text_scale()
            and self._ruby_text == self.text()
        ):
            cached = self._metrics_cache.get(width)
            if cached is not None:
                return cached
        self._ensure_ruby()
        cached = self._metrics_cache.get(width)
        if cached is not None:
            return cached
        for lo, hi, widest, height in self._width_ranges:
            if lo <= width <= hi:
                self._remember_metrics(width, widest, height)
                return widest, height
        _, widest, height = self._build_layout(width)
        return widest, height

    def _text_layout_for(
        self, width: int
    ) -> tuple[QTextLayout, reading_lines.Ruby | None, float, float]:
        width = max(1, width)
        self._ensure_ruby()
        if self._layout is not None and (
            self._layout_width == width
            or self._layout_range[0] <= width <= self._layout_range[1]
        ):
            return (
                self._layout,
                self._ruby,
                self._layout_metrics[0],
                self._layout_metrics[1],
            )
        layout, widest, height = self._build_layout(width)
        return layout, self._ruby, widest, height

    def _layout_for(
        self, width: int
    ) -> tuple[
        QTextLayout,
        reading_lines.Ruby | None,
        tuple[reading_lines.Placed, ...],
        tuple[reading_lines.Placed, ...],
        float,
        float,
    ]:
        layout, ruby, widest, y = self._text_layout_for(width)
        if self._placed is None:
            text = self._ruby_text
            above = (
                reading_lines.placed(layout, text, ruby)
                if ruby is not None and ruby.readings
                else ()
            )
            below = (
                reading_lines.placed(layout, text, ruby.below)
                if ruby is not None and ruby.below is not None and ruby.below.readings
                else ()
            )
            self._placed = (above, below)
        above, below = self._placed
        return (layout, ruby, above, below, widest, y)

    def hasHeightForWidth(self) -> bool:
        return True if self._needs_layout else super().hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        if not self._needs_layout:
            return super().heightForWidth(width)
        if width < 0:
            return (self._min_hint or self.minimumSizeHint()).height()
        _, height = self._measure_for(width)
        return max(1, math.ceil(height))

    def _probe_width(self) -> int:
        # Before the label itself is resized, probe at the nearest resized
        # ancestor's width instead of a fixed 360 px guess so mount-time
        # sizeHint() hits the same layout range as the real heightForWidth().
        if self.testAttribute(Qt.WidgetAttribute.WA_Resized) and self.width() > 20:
            return self.width()
        parent = self.parentWidget()
        while parent is not None:
            if (
                parent.testAttribute(Qt.WidgetAttribute.WA_Resized)
                and parent.width() > 20
            ):
                return parent.width()
            parent = parent.parentWidget()
        return style.px(360)

    def sizeHint(self) -> QSize:
        if not self._needs_layout:
            return super().sizeHint()
        widest, height = self._measure_for(self._probe_width())
        return QSize(max(1, math.ceil(widest) + 1), max(1, math.ceil(height)))

    def minimumSizeHint(self) -> QSize:
        if not self._needs_layout:
            return super().minimumSizeHint()
        # Avoid Qt's narrow minimum-height probe wrapping CJK text one char per line.
        min_w = style.px(64)
        if self._min_hint is not None and self._min_hint.width() == min_w:
            return self._min_hint
        font = self.font()
        metrics = QFontMetricsF(font)
        band = (
            reading_lines.band_height(
                reading_lines.reading_font(font, self._appearance.share)
            )
            if self._readings
            else 0.0
        )
        self._min_hint = QSize(
            min_w,
            max(1, math.ceil(band + metrics.height() + self._underline_extra())),
        )
        return self._min_hint

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if self._needs_layout and event.size().width() != event.oldSize().width():
            h = self.heightForWidth(self.width())
            if h != self._last_height:
                self._last_height = h
                self.updateGeometry()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._invalidate_layout()
            self.updateGeometry()
            self.update()

    def _colours_for(
        self, placed: Sequence[reading_lines.Placed], base: QColor, theme: style.Theme
    ) -> Sequence[QColor | None]:
        if not self._appearance.colour_readings or not placed:
            return ()
        if self._appearance.colour_for is not None:
            return self._appearance.colour_for(self.text(), placed, base, theme)
        picked = QColor(
            self._appearance.reading_colour
            if self._appearance.reading_colour is not None
            else theme["ACCENT"]
        )
        return [picked] * len(placed)

    def set_surface_colors(
        self, colors: tuple[str, str, str, str, bool] | None
    ) -> None:
        """Override app theme colours (`(surface, text, dim, accent, dark)`) on glass."""
        if self._surface_colors != colors:
            self._surface_colors = colors
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self._use_custom_paint():
            super().paintEvent(event)
            return
        theme = style.current()
        if self._surface_colors is not None:
            surface_bg, text_ink, dim_ink, accent_ink, is_dark = self._surface_colors
        else:
            surface_bg = theme["SURFACE"]
            text_ink = theme[self._text_role]
            dim_ink = theme["TEXT_DIM"]
            accent_ink = theme["ACCENT"]
            is_dark = theme.dark
        layout, ruby, above, below, _, _ = self._layout_for(self.width())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._spoken_spans:
            from polyglotic_desktop.ui_next.views.karaoke import karaoke_fill

            text_len = len(self.text())
            r, g, b, a = karaoke_fill(
                self._speaker_colour,
                surface_bg,
                text_ink,
                accent_ink,
                dark=is_dark,
            )
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(r, g, b, a))
            from polyglotic_desktop.ui_next.render.caption_layout import span_rects

            for raw_start, raw_end in self._spoken_spans:
                start = max(0, min(raw_start, text_len))
                end = max(start, min(raw_end, text_len))
                if end > start:
                    for rect in span_rects(layout, start, end):
                        painter.drawRoundedRect(rect.adjusted(-2, 0, 2, 0), 6, 6)
        painter.setPen(QColor(text_ink))
        selections: list[QTextLayout.FormatRange] = []
        if self._links and self._colour_words:
            for start, end, color in self._links:
                if end > start:
                    fmt = QTextCharFormat()
                    fmt.setForeground(color)
                    rng = QTextLayout.FormatRange()
                    rng.start, rng.length, rng.format = start, end - start, fmt
                    selections.append(rng)
        if (sel := self._selection_range()) is not None:
            fmt = QTextCharFormat()
            wash = QColor(accent_ink)
            wash.setAlpha(95)
            fmt.setBackground(wash)
            rng = QTextLayout.FormatRange()
            rng.start, rng.length, rng.format = sel[0], sel[1] - sel[0], fmt
            selections.append(rng)
        layout.draw(painter, QPointF(0.0, 0.0), selections)
        if self._links and self._underline_links:
            from polyglotic_desktop.ui_next.render.caption_layout import cursor_x

            px = self.font().pixelSize()
            if px <= 0:
                px = max(1, round(QFontMetricsF(self.font()).height()))
            scale = max(0.5, px / 21.0)
            thick = self._link_px * scale
            painter.setPen(Qt.PenStyle.NoPen)
            for start, end, color in self._links:
                painter.setBrush(color)
                for i in range(layout.lineCount()):
                    text_line = layout.lineAt(i)
                    a = max(start, text_line.textStart())
                    b = min(end, text_line.textStart() + text_line.textLength())
                    if a >= b:
                        continue
                    x1 = cursor_x(text_line, a)
                    x2 = cursor_x(text_line, b)
                    y = (
                        text_line.y()
                        + text_line.ascent()
                        + text_line.descent()
                        + self._underline_gap * scale
                    )
                    bar = QRectF(x1, y, x2 - x1, thick)
                    painter.drawRoundedRect(bar, thick / 2, thick / 2)
        if ruby is not None:
            base = QColor(dim_ink)
            if above:
                colours = self._colours_for(above, base, theme)
                self._last_colours = tuple(colours)
                reading_lines.draw(
                    painter, above, ruby.font, QPointF(0.0, 0.0), base, colours
                )
            if below and ruby.below is not None:
                colours = self._colours_for(below, base, theme)
                reading_lines.draw(
                    painter, below, ruby.below.font, QPointF(0.0, 0.0), base, colours
                )
        painter.end()
