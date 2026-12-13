"""Read and draw pronunciation above the original text of a saved sentence."""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, replace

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
        self._spoken_spans: tuple[tuple[int, int], ...] = ()
        self._last_colours: tuple[QColor | None, ...] = ()
        self._cache_key: tuple[int, str, float, bool] | None = None
        self._cached: (
            tuple[
                QTextLayout,
                reading_lines.Ruby | None,
                tuple[reading_lines.Placed, ...],
                tuple[reading_lines.Placed, ...],
                float,
                float,
            ]
            | None
        ) = None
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

    def setText(self, text: str) -> None:
        self._cache_key = None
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

        layout, _, _, _, _, _ = self._layout_for(self.width())
        return span_rects(layout, start, end)

    def line_bands(self) -> list[tuple[float, float]]:
        layout, _, _, _, _, _ = self._layout_for(self.width())
        return [
            (layout.lineAt(i).y(), layout.lineAt(i).y() + layout.lineAt(i).height())
            for i in range(layout.lineCount())
        ]

    def _use_custom_paint(self) -> bool:
        return bool(self._readings) or bool(self._spoken_spans) or bool(self._links)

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
        width = max(1, width)
        font = self.font()
        under = self._underline_links and bool(self._links)
        key = (width, font.key(), self._appearance.share, under)
        if self._cached is not None and self._cache_key == key:
            return self._cached
        text = self.text()
        ruby: reading_lines.Ruby | None = None
        formats: list[QTextLayout.FormatRange] = []
        if self._readings:
            has_band = any(not r.mark for r in self._readings)
            base_px = font.pixelSize()
            if base_px <= 0:
                base_px = max(1, round(QFontMetricsF(font).height()))
            # Match WordTable's 12 px reading scale so readings stay >= 12 px
            # and on the interface's type scale at every text size.
            target_px = style.px(12)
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
            formats.extend(reading_lines.rooms(ruby))
        layout = QTextLayout(text, font)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        layout.setTextOption(option)
        if formats:
            layout.setFormats(formats)
        band = ruby.band if ruby is not None else 0.0
        below_band = (
            ruby.below_band if ruby is not None else 0.0
        ) + self._underline_extra()
        y = 0.0
        widest = 0.0
        layout.beginLayout()
        while True:
            line = layout.createLine()
            if not line.isValid():
                break
            lead = (
                reading_lines.lead(text, ruby, line.textStart())
                if ruby is not None
                else 0.0
            )
            line.setLineWidth(max(1.0, width - lead))
            line.setPosition(QPointF(lead, y + band))
            widest = max(widest, lead + line.naturalTextWidth())
            y += band + line.height() + below_band
        layout.endLayout()
        if y == 0.0:
            y = band + QFontMetricsF(font).height() + below_band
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
        self._cache_key = key
        self._cached = (layout, ruby, above, below, widest, y)
        return self._cached

    def hasHeightForWidth(self) -> bool:
        return True if self._needs_layout_height() else super().hasHeightForWidth()

    def heightForWidth(self, width: int) -> int:
        if not self._needs_layout_height():
            return super().heightForWidth(width)
        _, _, _, _, _, height = self._layout_for(width)
        return max(1, math.ceil(height))

    def sizeHint(self) -> QSize:
        if not self._needs_layout_height():
            return super().sizeHint()
        avail = self.width() if self.width() > 20 else style.px(360)
        _, _, _, _, widest, height = self._layout_for(avail)
        return QSize(max(1, math.ceil(widest)), max(1, math.ceil(height)))

    def minimumSizeHint(self) -> QSize:
        if not self._needs_layout_height():
            return super().minimumSizeHint()
        metrics = QFontMetricsF(self.font())
        band = (
            reading_lines.band_height(
                reading_lines.reading_font(self.font(), self._appearance.share)
            )
            if self._readings
            else 0.0
        )
        return QSize(
            style.px(32),
            max(1, math.ceil(band + metrics.height() + self._underline_extra())),
        )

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
            self._cache_key = None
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

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self._use_custom_paint():
            super().paintEvent(event)
            return
        theme = style.current()
        layout, ruby, above, below, _, _ = self._layout_for(self.width())
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._spoken_spans:
            from polyglotic_desktop.ui_next.views.karaoke import karaoke_fill

            text_len = len(self.text())
            r, g, b, a = karaoke_fill(
                self._speaker_colour,
                theme["SURFACE"],
                theme["TEXT"],
                theme["ACCENT"],
                dark=theme.dark,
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
        painter.setPen(QColor(theme[self._text_role]))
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
            base = QColor(theme["TEXT_DIM"])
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
