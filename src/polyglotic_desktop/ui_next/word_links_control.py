"""Shared word-links toolbar toggle and paired-line arrow overlay."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPaintEvent, QPen
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.listening.display import (
    LinkedWords,
    LinkGap,
    LinkLine,
    WordLinks,
)
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.contrast import AA_TEXT, readable_on
from polyglotic_desktop.ui_next.views.panels import LINKS_WHEN_ON
from polyglotic_desktop.ui_next.views.sentence_links import (
    effective_word_links,
    remembered_word_links,
    toggled_links_look,
    word_links_active,
)

LINK_CONTRAST_LIGHT = 4.5
"""Link-colour contrast on light themes (matches caption_marks.LINK_CONTRAST)."""
LINK_ARROW_PX = 1.7
"""Arrow stroke width at 21 px text (matches caption_layout.ARROW_PX)."""
LINK_LINE_PX = {LinkLine.THIN: 1.4, LinkLine.MEDIUM: 2.2, LinkLine.THICK: 3.4}
"""Underline stroke width at 21 px text (matches caption_layout.LINK_PX)."""
LINK_LINE_GAP_PX = {LinkGap.CLOSE: 0.5, LinkGap.MEDIUM: 2.0, LinkGap.FAR: 4.0}
"""Underline gap below font descent at 21 px text (matches caption_layout.LINK_GAP_PX)."""
DEFAULT_LINK_LINE_PX = LINK_LINE_PX[LinkLine.MEDIUM]
DEFAULT_LINK_GAP_PX = LINK_LINE_GAP_PX[LinkGap.MEDIUM]


def word_links_label() -> str:
    """The caption window's translated wording for the word-links toggle."""
    return QApplication.translate("CaptionWindow", "Word links")


def word_links_button(
    parent: QWidget | None = None,
    object_name: str = "",
) -> GlyphButton:
    """Plain checkable word-links toolbar button matching the caption window."""
    label = word_links_label()
    button = GlyphButton(Glyph.LINKS, parent)
    if object_name:
        button.setObjectName(object_name)
    button.setCheckable(True)
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.setToolTip(label)
    button.setAccessibleName(label)
    return button


class WordLinksToggle:
    """Tracks a transcript surface's current CaptionLook and preferred link mode."""

    def __init__(self, look: CaptionLook | None = None) -> None:
        self.look = look or CaptionLook()
        self.preferred = remembered_word_links(self.look, LINKS_WHEN_ON)
        self.before: CaptionLook | None = None

    @property
    def is_on(self) -> bool:
        return self.look.word_links is not WordLinks.OFF

    @property
    def active(self) -> bool:
        return word_links_active(self.look)

    @property
    def mode(self) -> WordLinks:
        return effective_word_links(self.look)

    def sync(self, look: CaptionLook) -> bool:
        """Follow an external look update; return True if anything changed."""
        if look == self.look:
            return False
        self.look = look
        self.preferred = remembered_word_links(look, self.preferred)
        if look.word_links is WordLinks.OFF:
            self.before = None
        return True

    def toggle(self, on: bool) -> CaptionLook:
        """Toggle word links locally using the caption window's learning_view rules."""
        self.look, self.preferred, self.before = toggled_links_look(
            self.look, on, self.preferred, self.before
        )
        return self.look


def link_paint_spans(
    original_links: Sequence[LinkedWords],
    translation_links: Sequence[LinkedWords],
    theme: style.Theme,
    seed: int = 0,
) -> tuple[
    tuple[tuple[int, int, QColor], ...],
    tuple[tuple[int, int, QColor], ...],
    dict[int, QColor],
]:
    """Resolve readable link colours for a paired sentence on ``theme``."""
    from polyglotic_desktop.ui_next.caption_marks import Panel, link_colour

    background = theme["SURFACE"]
    panel = Panel(background, theme["TEXT"], theme["TEXT_DIM"])
    min_contrast = (
        LINK_CONTRAST_LIGHT if QColor(background).lightnessF() > 0.5 else AA_TEXT
    )
    colours: dict[int, QColor] = {}
    for link in (*original_links, *translation_links):
        if link.link not in colours:
            raw = link_colour(panel, link.link, seed)
            colours[link.link] = QColor(readable_on(raw, background, min_contrast))
    orig = tuple((link.start, link.end, colours[link.link]) for link in original_links)
    trans = tuple(
        (link.start, link.end, colours[link.link]) for link in translation_links
    )
    return orig, trans, colours


class PairedLinkOverlay(QWidget):
    """Draws curved Arrows link paths between an original and translation label."""

    def __init__(
        self,
        parent: QWidget,
        original: QWidget,
        translation: QWidget,
        original_links: Sequence[LinkedWords],
        translation_links: Sequence[LinkedWords],
        colours: dict[int, QColor],
    ) -> None:
        super().__init__(parent)
        self.setObjectName("word_links.overlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._original = original
        self._translation = translation
        self._original_links = tuple(original_links)
        self._translation_links = tuple(translation_links)
        self._colours = colours
        parent.installEventFilter(self)
        original.installEventFilter(self)
        translation.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.raise_()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.Show):
            parent = self.parentWidget()
            if parent is not None:
                if self.geometry() != parent.rect():
                    self.setGeometry(parent.rect())
                self.raise_()
                self.update()
        return super().eventFilter(watched, event)

    def paintEvent(self, event: QPaintEvent) -> None:
        if not (self._original.isVisible() and self._translation.isVisible()):
            return
        span_orig = getattr(self._original, "span_rects_for", None)
        span_trans = getattr(self._translation, "span_rects_for", None)
        if not callable(span_orig) or not callable(span_trans):
            return
        parent = self.parentWidget()
        if parent is None:
            return
        orig_offset = self._original.mapTo(parent, QPoint(0, 0))
        trans_offset = self._translation.mapTo(parent, QPoint(0, 0))
        scale = max(0.5, self._original.font().pixelSize() / 21.0)
        bands: list[tuple[float, float]] = []
        for widget, offset in (
            (self._original, orig_offset),
            (self._translation, trans_offset),
        ):
            line_bands = getattr(widget, "line_bands", None)
            if callable(line_bands):
                for top, bottom in line_bands():
                    bands.append((top + offset.y(), bottom + offset.y()))
        said: dict[int, list[QPointF]] = {}
        for link in self._original_links:
            for rect in span_orig(link.start, link.end):
                mapped = rect.translated(orig_offset.x(), orig_offset.y())
                said.setdefault(link.link, []).append(
                    QPointF(mapped.center().x(), mapped.bottom() + 1.0 * scale)
                )
        if not said:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        pen = QPen()
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setWidthF(LINK_ARROW_PX * scale)
        for link in self._translation_links:
            starts = said.get(link.link)
            color = self._colours.get(link.link)
            if not starts or color is None:
                continue
            tint = QColor(color)
            tint.setAlphaF(tint.alphaF() * 0.9)
            pen.setColor(tint)
            painter.setPen(pen)
            for rect in span_trans(link.start, link.end):
                mapped = rect.translated(trans_offset.x(), trans_offset.y())
                end = QPointF(mapped.center().x(), mapped.top() - 1.0 * scale)
                for start in starts:
                    if end.y() <= start.y():
                        continue
                    if any(
                        band_top >= start.y() - 1.0 and band_bottom <= end.y() + 1.0
                        for band_top, band_bottom in bands
                    ):
                        continue
                    bend = (end.y() - start.y()) * 0.6
                    curve = QPainterPath(start)
                    curve.cubicTo(
                        QPointF(start.x(), start.y() + bend),
                        QPointF(end.x(), end.y() - bend),
                        end,
                    )
                    painter.drawPath(curve)
        painter.end()
