"""Shared word-links toolbar toggle and paired-line arrow overlay."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QTextCharFormat,
)
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.core.listening.display import (
    LinkedWords,
    LinkGap,
    LinkLine,
    RowKind,
    WordLinks,
)
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.caption_paint import paint_marked_pill
from polyglotic_desktop.ui_next.caption_selection import Marked
from polyglotic_desktop.ui_next.controls import GlyphButton
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.contrast import (
    AA_TEXT,
    _mix,
    contrast,
    readable_on,
)
from polyglotic_desktop.ui_next.views.panels import (
    LINKS_WHEN_ON,
)
from polyglotic_desktop.ui_next.views.sentence_links import (
    effective_word_links,
    remembered_word_links,
    toggled_links_look,
    word_links_active,
)

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.caption_layout import (
        CaptionStyle,
        Ink,
        LaidLine,
        Mark,
        Marks,
    )
    from polyglotic_desktop.ui_next.caption_marks import Panel
    from polyglotic_desktop.ui_next.views.captions import Line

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


def hover_link_fill(
    link_hex: str,
    background: str,
    ink_colours: Sequence[str],
    *,
    light: bool,
) -> QColor:
    """Choose the link tint to mix into a solid panel. Zero keeps the panel."""
    fill = QColor(link_hex)
    if ink_colours and all(contrast(c, background) >= AA_TEXT for c in ink_colours):
        # Allow for rounding at glyph edges in Qt's 8-bit rasterizer.
        for step in range(24 if light else 34, 0, -1):
            fill.setAlphaF(step / 100)
            surface = _mix(background, link_hex, fill.alphaF())
            if all(contrast(c, surface) >= AA_TEXT + 0.08 for c in ink_colours):
                return fill
    fill.setAlpha(0)
    return fill


def _merged_partner_spans(
    partners: Sequence[tuple[Marked, int]],
) -> list[tuple[int, int, int, int]]:
    """One pill per overlapping group, using the first link for its outline."""
    merged: list[tuple[int, int, int, int]] = []
    for span, link in sorted(partners, key=lambda pair: (pair[0].row, pair[0].start)):
        if merged and merged[-1][0] == span.row and span.start < merged[-1][2]:
            row, start, end, first = merged[-1]
            merged[-1] = row, start, max(end, span.end), first
        else:
            merged.append((span.row, span.start, span.end, link))
    return merged


def paint_hovered_word(
    painter: QPainter,
    laid: LaidLine,
    at: QPointF,
    marked: Marked,
    row_ink: str,
    surface: str,
    background: str,
) -> None:
    """An unlinked word stays underneath the selection and playback cues."""
    if contrast(row_ink, surface) >= AA_TEXT:
        paint_marked_pill(painter, laid, at, marked, QColor(surface))
    else:
        stroke = QColor(readable_on(row_ink, background, AA_TEXT))
        stroke.setAlphaF(0.75)
        paint_marked_pill(
            painter,
            laid,
            at,
            marked,
            QColor(Qt.GlobalColor.transparent),
            stroke,
            border_width=1.4,
        )


def paint_hovered_links(
    painter: QPainter,
    line: Line,
    laid: LaidLine,
    at: QPointF,
    partners: Sequence[tuple[Marked, int]],
    *,
    panel: Panel,
    ink: Ink,
    link_colours: tuple[bool, bool],
    marks: Marks,
    overlays: Sequence[tuple[int, int, int, str]],
) -> Marks:
    """Finish the background of each linked run just before drawing its text."""
    from polyglotic_desktop.ui_next.caption_layout import (
        LINK_CONTRAST,
        drawn_ink,
        link_ink,
        split_marks,
    )
    from polyglotic_desktop.ui_next.caption_marks import link_colour

    background = panel.background
    light = QColor(background).lightnessF() > 0.5
    adjusted: dict[int, list[Mark]] = {}
    for row, start, end, link in _merged_partner_spans(partners):
        original = line.rows[row].kind is RowKind.ORIGINAL
        base = drawn_ink(ink.original if original else ink.translation, 1.0, ink)
        runs = [(start, end, base)]
        if link_colours[0 if original else 1]:
            # Use the same resolved marks as the layout, including any other
            # links sharing only part of this run.
            _, _, links = split_marks(marks(line, row))
            runs.extend(
                (max(a, start), min(b, end), link_ink(colour, ink, base))
                for a, b, colour, _ in links
                if a < end and start < b
            )

        raw = link_colour(panel, link, line.key)
        accent = next(
            (
                colour
                for r, a, b, colour in reversed(overlays)
                if r == row and a < end and start < b
            ),
            raw,
        )
        tint = hover_link_fill(
            accent, background, [c.name() for _, _, c in runs], light=light
        )
        # A solid local surface makes the SourceOver contribution of glass,
        # focus, selection and karaoke zero on both black and white video.
        # A zero tint still paints the panel. Keep the active cue on the rim.
        surface = _mix(background, accent, tint.alphaF())
        stroke = QColor(readable_on(accent, surface, AA_TEXT if light else 3.0))
        stroke.setAlphaF(0.90 if not tint.alpha() else 0.80)
        paint_marked_pill(
            painter,
            laid,
            at,
            Marked(line.key, row, start, end),
            QColor(surface),
            stroke,
            border_width=1.5 if not tint.alpha() else 1.2,
        )
        # Soft contrast and provisional text can still be faint even on a
        # solid surface. Restore just these runs at full ink in paint order.
        if line.provisional or any(
            c.alpha() < 255 or contrast(c.name(), surface) < AA_TEXT for _, _, c in runs
        ):
            for a, b, colour in runs:
                fmt = QTextCharFormat()
                fmt.setForeground(
                    QColor(readable_on(colour.name(), surface, LINK_CONTRAST))
                )
                adjusted.setdefault(row, []).append((a, b, fmt))

    if not adjusted:
        return marks

    def with_hover_ink(current: Line, index: int) -> Sequence[Mark]:
        return [*marks(current, index), *adjusted.get(index, ())]

    return with_hover_ink


def paint_hovered_link_arcs(
    painter: QPainter,
    line: Line,
    laid: LaidLine,
    at: QPointF,
    partners: Sequence[tuple[Marked, int]],
    *,
    panel: Panel,
    caption_style: CaptionStyle,
    background: str,
    light: bool,
) -> None:
    """Paint emphasized connecting link arc(s) between hovered word and partner(s)."""
    from polyglotic_desktop.ui_next.caption_marks import link_colour

    if not partners:
        return
    bands = [
        (
            at.y() + row.top + row.layout.lineAt(i).y() - row.band,
            at.y()
            + row.top
            + row.layout.lineAt(i).y()
            + row.layout.lineAt(i).height()
            + row.below_band,
        )
        for row in laid.rows
        for i in range(row.layout.lineCount())
    ]
    orig_boxes: dict[tuple[int, int], list[tuple[QRectF, float, float]]] = {}
    trans_boxes: dict[tuple[int, int], list[tuple[QRectF, float, float]]] = {}
    for partner, link in partners:
        for row in laid.rows:
            if row.index != partner.row:
                continue
            scale = max(0.5, (row.full_px or row.layout.font().pixelSize()) / 21.0)
            key = (row.row.clause, link)
            for rect in row.rectangles(partner.start, partner.end):
                box = rect.translated(at.x(), at.y() + row.top)
                if row.row.kind is RowKind.ORIGINAL:
                    drop = (
                        row.below_band
                        + (DEFAULT_LINK_GAP_PX + caption_style.link_px) * scale
                        if caption_style.arrows
                        else row.below_band + 1.0 * scale
                    )
                    orig_boxes.setdefault(key, []).append((box, drop, scale))
                elif row.row.kind is RowKind.TRANSLATION:
                    box.setTop(box.top() - row.band)
                    trans_boxes.setdefault(key, []).append((box, 0.0, scale))
    if not orig_boxes or not trans_boxes:
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    for key, overs in orig_boxes.items():
        unders = trans_boxes.get(key)
        if not unders:
            continue
        _, link = key
        raw_hex = link_colour(panel, link, line.key)
        arc_color = QColor(readable_on(raw_hex, background, AA_TEXT if light else 3.0))
        for over, drop, _ in overs:
            for under, _, scale in unders:
                if under.top() >= over.bottom() - 1.0:
                    if any(
                        band_top >= over.bottom() - 1.0
                        and band_bottom <= under.top() + 1.0
                        for band_top, band_bottom in bands
                    ):
                        continue
                    a = QPointF(
                        over.center().x(), min(over.bottom() + drop, under.top())
                    )
                    b = QPointF(under.center().x(), under.top() + 1.0 * scale)
                elif over.top() >= under.bottom() - 1.0:
                    if any(
                        band_top >= under.bottom() - 1.0
                        and band_bottom <= over.top() + 1.0
                        for band_top, band_bottom in bands
                    ):
                        continue
                    a = QPointF(under.center().x(), under.bottom() + 1.0 * scale)
                    b = QPointF(over.center().x(), over.top() - 1.0 * scale)
                else:
                    continue
                bend = (b.y() - a.y()) * 0.6
                curve = QPainterPath(a)
                curve.cubicTo(
                    QPointF(a.x(), a.y() + bend),
                    QPointF(b.x(), b.y() - bend),
                    b,
                )
                halo = QColor(arc_color)
                halo.setAlphaF(0.28)
                halo_pen = QPen(halo)
                halo_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                halo_pen.setWidthF(max(4.4, LINK_ARROW_PX * 2.8) * scale)
                painter.setPen(halo_pen)
                painter.drawPath(curve)

                core_pen = QPen(arc_color)
                core_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                core_pen.setWidthF(max(2.6, LINK_ARROW_PX * 1.65) * scale)
                painter.setPen(core_pen)
                painter.drawPath(curve)
    painter.restore()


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
