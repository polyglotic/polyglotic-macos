"""Read and draw pronunciation above the original text of a saved sentence."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPaintEvent,
    QResizeEvent,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import QLabel, QWidget

from polyglotic_desktop.core.lexicon.readings import Reading
from polyglotic_desktop.core.listening.display import JapaneseReading
from polyglotic_desktop.ui_next import reading_lines, style
from polyglotic_desktop.ui_next.views.lookup import Learner

ReadingColorizer = Callable[
    [str, Sequence[reading_lines.Placed], QColor, style.Theme],
    Sequence[QColor | None],
]


@dataclass(frozen=True, slots=True)
class ReadingAppearance:
    """Appearance hook for saved-sentence readings and 2866's Colour readings."""

    colour_readings: bool = False
    reading_colour: str | None = None
    colour_for: ReadingColorizer | None = None
    share: float = reading_lines.SHARE


DEFAULT_READING_APPEARANCE = ReadingAppearance()
_METRICS_KEPT = 32
"""Per-label cached (width -> (widest, height)) entries before clearing."""


class SentenceReadings:
    """Manages reading-line lookup and 2866 Colour readings options for Words."""

    def __init__(self, learner: Learner | None, default_language: str = "") -> None:
        self._learner = learner
        self.default_language = default_language
        self.enabled_languages: frozenset[str] | None = None
        self.japanese = JapaneseReading.KANA
        self.reading_past = False
        self.respelling_past = True
        self.appearance = ReadingAppearance()
        self._source = self._build_source()

    def _build_source(self) -> reading_lines.Readings | None:
        if self._learner is None:
            return None
        return reading_lines.source_of(
            self._learner,
            past=self.reading_past,
            respelling_past=self.respelling_past,
            japanese=self.japanese,
        )

    def configure(
        self,
        *,
        enabled_languages: Iterable[str] | None = None,
        japanese: JapaneseReading | None = None,
        reading_past: bool | None = None,
        respelling_past: bool | None = None,
        appearance: ReadingAppearance | None = None,
    ) -> bool:
        changed = False
        if enabled_languages is not None:
            languages = frozenset(enabled_languages)
            if languages != self.enabled_languages:
                self.enabled_languages = languages
                changed = True
        rebuild = False
        if japanese is not None and japanese is not self.japanese:
            self.japanese = japanese
            rebuild = True
        if reading_past is not None and reading_past != self.reading_past:
            self.reading_past = reading_past
            rebuild = True
        if respelling_past is not None and respelling_past != self.respelling_past:
            self.respelling_past = respelling_past
            rebuild = True
        if rebuild:
            self._source = self._build_source()
            changed = True
        if appearance is not None and appearance != self.appearance:
            self.appearance = appearance
            changed = True
        return changed

    def for_sentence(self, text: str, spoken_code: str) -> tuple[Reading, ...]:
        if self._source is None or not text:
            return ()
        lang = spoken_code or self.default_language
        code = reading_lines.language_of(lang)
        if code is None:
            return ()
        if self.enabled_languages is None:
            if code == "en":
                return ()
        elif code not in self.enabled_languages:
            return ()
        found = self._source(text, lang)
        return tuple(found) if found else ()


class ReadingSentenceLabel(QLabel):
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
        self._ruby_key: tuple[str, float, bool, int] | None = None
        self._ruby_font: QFont | None = None
        self._ruby_text = ""
        self._ruby: reading_lines.Ruby | None = None
        self._formats: list[QTextLayout.FormatRange] = []
        self._plain_bmp = True
        self._band = 0.0
        self._below_band = 0.0
        self._metrics_cache: dict[int, tuple[float, float]] = {}
        self._single_line_min: tuple[int, float, float] | None = None
        self._layout: QTextLayout | None = None
        self._layout_width = -1
        self._layout_single = False
        self._layout_metrics: tuple[float, float] = (0.0, 0.0)
        self._placed_for: QTextLayout | None = None
        self._placed: tuple[
            tuple[reading_lines.Placed, ...],
            tuple[reading_lines.Placed, ...],
        ] = ((), ())
        self._min_hint_key: tuple[str, float, bool, int] | None = None
        self._min_hint: QSize | None = None
        self._last_height = -1
        if self._needs_layout_height():
            policy = self.sizePolicy()
            policy.setHeightForWidth(True)
            self.setSizePolicy(policy)

    def _needs_layout_height(self) -> bool:
        return bool(self._readings) or (self._underline_links and bool(self._links))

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
        self._ruby_key = None
        self._min_hint_key = None

    def setText(self, text: str) -> None:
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
        from polyglotic_desktop.ui_next.caption_layout import span_rects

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
        font = self.font()
        under = self._underline_links and bool(self._links)
        target_px = style.px(12)
        key = (font.key(), self._appearance.share, under, target_px)
        text = self.text()
        if self._ruby_key == key and self._ruby_text == text:
            return
        ruby: reading_lines.Ruby | None = None
        formats: list[QTextLayout.FormatRange] = []
        if self._readings:
            has_band = any(not r.mark for r in self._readings)
            base_px = font.pixelSize()
            if base_px <= 0:
                base_px = max(1, round(QFontMetricsF(font).height()))
            # Match WordTable's 12 px reading scale so readings stay >= 12 px
            # and on the interface's type scale at every text size.
            share = max(self._appearance.share, target_px / base_px)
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
            formats = reading_lines.rooms(ruby)
        self._ruby_key = key
        self._ruby_font = font
        self._ruby_text = text
        self._ruby = ruby
        self._formats = formats
        self._plain_bmp = text.isascii() or all(ord(c) <= 0xFFFF for c in text)
        self._band = ruby.band if ruby is not None else 0.0
        self._below_band = (
            ruby.below_band if ruby is not None else 0.0
        ) + self._underline_extra()
        self._metrics_cache.clear()
        self._single_line_min = None
        self._layout = None
        self._layout_width = -1
        self._layout_single = False
        self._placed_for = None
        self._placed = ((), ())

    def _build_layout(self, width: int) -> tuple[QTextLayout, float, float]:
        text = self._ruby_text
        font = self._ruby_font if self._ruby_font is not None else self.font()
        ruby = self._ruby
        layout = QTextLayout(text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        if self._formats:
            layout.setFormats(self._formats)
        band = self._band
        below_band = self._below_band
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
                    lead = before[start] if 0 <= start < before_len else 0.0
                else:
                    lead = reading_lines.lead(text, ruby, start)
            else:
                lead = 0.0
            line.setLineWidth(max(1.0, width - lead))
            line.setPosition(QPointF(lead, y + band))
            widest = max(widest, lead + line.naturalTextWidth())
            y += band + line.height() + below_band
        layout.endLayout()
        if y == 0.0:
            y = band + QFontMetricsF(font).height() + below_band
        single = layout.lineCount() <= 1
        if len(self._metrics_cache) >= _METRICS_KEPT:
            self._metrics_cache.clear()
        self._metrics_cache[width] = (widest, y)
        if single:
            bound = width if text[-1:].isspace() else min(width, math.ceil(widest) + 1)
            prev = self._single_line_min
            if prev is None or bound < prev[0]:
                self._single_line_min = (bound, widest, y)
        self._layout = layout
        self._layout_width = width
        self._layout_single = single
        self._layout_metrics = (widest, y)
        return layout, widest, y

    def _measure_for(self, width: int) -> tuple[float, float]:
        width = max(1, width)
        self._ensure_ruby()
        cached = self._metrics_cache.get(width)
        if cached is not None:
            return cached
        single = self._single_line_min
        if single is not None and width >= single[0]:
            return single[1], single[2]
        _, widest, height = self._build_layout(width)
        return widest, height

    def _text_layout_for(
        self, width: int
    ) -> tuple[QTextLayout, reading_lines.Ruby | None, float, float]:
        width = max(1, width)
        self._ensure_ruby()
        if self._layout is not None and (
            self._layout_width == width
            or (
                self._layout_single
                and self._single_line_min is not None
                and width >= self._single_line_min[0]
            )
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
        if self._placed_for is not layout:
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
            self._placed_for = layout
        above, below = self._placed
        return (layout, ruby, above, below, widest, y)

    def hasHeightForWidth(self) -> bool:
        return True if self._needs_layout_height() else super().hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        if not self._needs_layout_height():
            return super().heightForWidth(width)
        if width < 0:
            return self.minimumSizeHint().height()
        _, height = self._measure_for(width)
        return max(1, math.ceil(height))

    def sizeHint(self) -> QSize:
        if not self._needs_layout_height():
            return super().sizeHint()
        avail = (
            self.width()
            if self.testAttribute(Qt.WidgetAttribute.WA_Resized) and self.width() > 20
            else style.px(360)
        )
        widest, height = self._measure_for(avail)
        return QSize(max(1, math.ceil(widest)), max(1, math.ceil(height)))

    def minimumSizeHint(self) -> QSize:
        if not self._needs_layout_height():
            return super().minimumSizeHint()
        font = self.font()
        under = self._underline_links and bool(self._links)
        min_w = style.px(32)
        key = (font.key(), self._appearance.share, under, min_w)
        if self._min_hint is not None and self._min_hint_key == key:
            return self._min_hint
        metrics = QFontMetricsF(font)
        band = (
            reading_lines.band_height(
                reading_lines.reading_font(font, self._appearance.share)
            )
            if self._readings
            else 0.0
        )
        self._min_hint_key = key
        self._min_hint = QSize(
            min_w,
            max(1, math.ceil(band + metrics.height() + self._underline_extra())),
        )
        return self._min_hint

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        if (
            self._needs_layout_height()
            and event.size().width() != event.oldSize().width()
        ):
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
            from polyglotic_desktop.ui_next.caption_layout import span_rects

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
        layout.draw(painter, QPointF(0.0, 0.0), selections)
        if self._links and self._underline_links:
            from polyglotic_desktop.ui_next.caption_layout import cursor_x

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
