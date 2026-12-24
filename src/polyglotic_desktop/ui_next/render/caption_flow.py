"""Row-model shaping, script detection, line breaking, and visible-row flow."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, Qt, QTextBoundaryFinder
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QPainter,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)

from polyglotic_desktop.core.listening.caption_model import (
    ELLIPSIS,
    CaptionModel,
    ClauseModel,
    units,
)
from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.shared.language_rules import rules
from polyglotic_desktop.ui_next.kit import fonts, languages
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.render.caption_ink import _label_colour
from polyglotic_desktop.ui_next.render.caption_types import (
    CaptionStyle,
    Ink,
    LaidLine,
    LaidRow,
    _codepoints,
    _ComposedLineLayout,
    _units,
    cursor_x,
)
from polyglotic_desktop.ui_next.render.reading_lines import Placed, Ruby
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.flow import CONTINUATION

if TYPE_CHECKING:
    from PySide6.QtGui import QFont, QTextLine

    from polyglotic_desktop.core.listening.display import CaptionRow

OWN_BAR_PX, OWN_BAR_GAP_PX = 3.0, 8.0
"""The bar at its side: how wide, and how far from the text (in the
window's padding, so nothing is laid out again)."""


def _own_bar(
    painter: QPainter,
    line: Line,
    laid: LaidLine,
    at: QPointF,
    ink: Ink,
    *,
    right: bool,
) -> None:
    """The side bar uses the label's colour and follows the line's alignment."""
    colour = _label_colour(line, ink)
    colour.setAlphaF(0.9 * ink.alpha)
    x = (
        at.x() + laid.width + OWN_BAR_GAP_PX - OWN_BAR_PX
        if right
        else at.x() - OWN_BAR_GAP_PX
    )
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(colour)
    painter.drawRoundedRect(
        QRectF(x, at.y(), OWN_BAR_PX, laid.height), OWN_BAR_PX / 2, OWN_BAR_PX / 2
    )
    painter.restore()


def _above(
    layout: QTextLayout, row: CaptionRow, ruby: Ruby | None
) -> tuple[
    tuple[Placed, ...], QFont | None, float, tuple[Placed, ...], QFont | None, float
]:
    """Reading positions, font and reserved band on each side of the text."""
    if ruby is None:
        return (), None, 0.0, (), None, 0.0
    secondary = ruby.below
    return (
        reading_lines.placed(layout, row.text, ruby) if ruby.readings else (),
        ruby.font if ruby.readings else None,
        ruby.band,
        reading_lines.placed(layout, row.text, secondary) if secondary else (),
        secondary.font if secondary else None,
        ruby.below_band,
    )


def _row_model(line: Line) -> CaptionModel:
    """Adapt supported text-only rows to the retained caption composer."""
    grouped: dict[int, dict[RowKind, CaptionRow]] = {}
    for row in line.rows:
        grouped.setdefault(row.clause, {})[row.kind] = row
    clauses = []
    for rows in grouped.values():
        original = rows.get(RowKind.ORIGINAL)
        translated = rows.get(RowKind.TRANSLATION)
        original_text = original.text if original is not None else ""
        translated_text = translated.text if translated is not None else None
        language = translated.language if translated is not None else None
        clauses.append(
            ClauseModel(
                original_text,
                translated_text,
                language,
                not line.live,
                units(original_text),
                units(translated_text) if translated_text is not None else (),
                (),
                (),
                Clause(original_text),
            )
        )
    return CaptionModel(
        line.key,
        line.caption_id,
        line.source,
        line.by_you,
        line.live,
        line.heard[0] if line.heard else None,
        tuple(clauses),
        (),
    )


def _formatted(
    layout: QTextLayout, text: str, ruby: Ruby | None, latin: QFont | None
) -> None:
    """`layout` (not yet begun) given its formats: the Latin runs of a
    brushed line in `latin` (`fonts.latin_runs`), and the room its
    readings need (`reading_lines.rooms`)."""
    ranges = [] if latin is None else _latin_ranges(text, latin)
    if ruby is not None:
        ranges += reading_lines.rooms(ruby)
    if ranges:
        layout.setFormats(ranges)


def _latin_ranges(text: str, latin: QFont) -> list[QTextLayout.FormatRange]:
    """`text`'s Latin runs, in `latin`: only what `latin` sets - its
    families, size, weight and slant - so a run's room for a reading
    beside it stays (`reading_lines.rooms`)."""
    runs = fonts.latin_runs(text)
    if not runs:
        return []
    face = QTextCharFormat()
    face.setFont(
        latin,
        QTextCharFormat.FontPropertiesInheritanceBehavior.FontPropertiesSpecifiedOnly,
    )
    found = []
    for start, end in runs:
        part = QTextLayout.FormatRange()
        part.start = _units(text, 0, start)
        part.length = _units(text, start, end)
        part.format = face
        found.append(part)
    return found


def _advance(metrics: QFontMetricsF, latin: QFontMetricsF | None, text: str) -> float:
    """`text`'s width in a row's font (`metrics`), its Latin runs in their
    own (`latin`) - as the row's layout draws it."""
    runs = fonts.latin_runs(text) if latin is not None else ()
    if latin is None or not runs:
        return metrics.horizontalAdvance(text)
    width, at = 0.0, 0
    for start, end in runs:
        width += metrics.horizontalAdvance(text[at:start])
        width += latin.horizontalAdvance(text[start:end])
        at = end
    return width + metrics.horizontalAdvance(text[at:])


def _cjk_share(text: str) -> float:
    """How much of `text` is Chinese or Japanese characters."""
    if not text:
        return 0.0
    cjk = sum(1 for c in text if "⺀" <= c <= "鿿" or "豈" <= c <= "﫿")
    return cjk / len(text)


def caption_language(row: CaptionRow) -> str | None:
    """Choose fonts by row language, falling back to the script.

    Use the Traditional face for Mandarin in Traditional characters.
    The Simplified face lacks some of those glyphs."""
    language = row.language if row.language is not None else _script(row.text)
    traditional = rules(language).traditional
    if traditional is not None and languages.mandarin_in_traditional():
        return traditional
    return language


_SCRIPT_RANGES = (("ar", "؀", "ۿ"), ("th", "฀", "๿"), ("hi", "ऀ", "ॿ"))
"""Scripts told by their letters when a row's language isn't known, and a
language written in each (its faces are the script's: `LanguageRules.face`)."""


def _script(text: str) -> str | None:
    """The fonts for text in a language not known, by its script: "ja" with
    kana, "zh" for other Chinese characters; Arabic's, Thai's or
    Devanagari's for a line mostly in one; None for none of them.
    Han characters are one script in Chinese and Japanese; only the kana
    say it's Japanese."""
    if _cjk_share(text) > 0.3:
        return "ja" if any(_is_kana(c) for c in text) else "zh"
    letters = [c for c in text if c.isalpha()]
    for language, low, high in _SCRIPT_RANGES:
        if letters and sum(low <= c <= high for c in letters) > len(letters) / 2:
            return language
    return None


def _is_kana(c: str) -> bool:
    """Hiragana, katakana (and its extensions), half-width katakana."""
    return "぀" <= c <= "ヿ" or "ㇰ" <= c <= "ㇿ" or "ｦ" <= c <= "ﾟ"


def _italic(line: Line, style: CaptionStyle) -> bool:
    return (style.italic_provisional if line.provisional else style.italic_live) and (
        line.provisional or line.live
    )


def _begun(
    text: str,
    font: QFont,
    ruby: Ruby | None = None,
    latin: QFont | None = None,
    *,
    no_wrap: bool = False,
) -> QTextLayout:
    """Begin a layout for `_flowed` to place one line at a time, with
    room for readings and the chosen font for Latin runs."""
    layout = QTextLayout(text, font)
    _formatted(layout, text, ruby, latin)
    option = QTextOption()
    option.setWrapMode(
        QTextOption.WrapMode.NoWrap
        if no_wrap
        else QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere
    )
    layout.setTextOption(option)
    layout.setCacheEnabled(True)
    layout.beginLayout()
    return layout


def _rest(
    layout: QTextLayout,
    y: float,
    top: float,
    width: int,
    right: bool,
    ruby: Ruby | None,
) -> float:
    """Lay out any text left when Qt and the composer count characters
    differently so the last words of a caption are never lost."""
    while True:
        text_line = layout.createLine()
        if not text_line.isValid():
            return y
        text_line.setLineWidth(max(10, width))
        x = max(0.0, width - text_line.naturalTextWidth()) if right else 0.0
        if ruby:
            y += ruby.band
        text_line.setPosition(QPointF(x, y - top))
        y += text_line.height() + (ruby.below_band if ruby else 0.0)


def _break_at(line: QTextLine, text: str, end: int) -> None:
    """End a shaped line at the word boundary chosen by the composer.
    Qt counts shaped columns for setNumColumns, but returns textLength in
    UTF-16 units. A ligature can otherwise pull the next word's first
    letter onto this line."""
    length = _units(text, 0, end) - line.textStart()
    if length <= 0:
        line.setLineWidth(1)
        return
    line.setNumColumns(length)
    if end == len(text) or line.textLength() <= length:
        return
    low, high = 1, length - 1
    while low < high:
        middle = (low + high + 1) // 2
        line.setNumColumns(middle)
        if line.textLength() > length:
            high = middle - 1
        else:
            low = middle
    line.setNumColumns(low)


def moving_layout(full: QTextLayout) -> QTextLayout:
    """A private copy of the shaped lines whose positions a glide can change."""
    text = full.text()
    copy = QTextLayout(text, full.font())
    copy.setTextOption(full.textOption())
    copy.setFormats(full.formats())
    copy.setPosition(full.position())
    copy.setCacheEnabled(True)
    copy.beginLayout()
    for n in range(full.lineCount()):
        source = full.lineAt(n)
        line = copy.createLine()
        line.setLineWidth(source.width())
        end = source.textStart() + source.textLength()
        if line.textStart() + line.textLength() != end:
            _break_at(line, text, _codepoints(text, end))
        line.setPosition(source.position())
    copy.endLayout()
    return copy


def graphemes(text: str) -> Iterable[str]:
    """Qt grapheme boundaries are UTF-16 offsets; yield Python strings."""
    boundary = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Grapheme, text)
    encoded = text.encode("utf-16-le")
    previous = 0
    while (end := boundary.toNextBoundary()) >= 0:
        yield encoded[2 * previous : 2 * end].decode("utf-16-le")
        previous = end


def visible_row(
    row: LaidRow,
    first: int,
    end: int,
    offset: QPointF,
    *,
    continues: bool = False,
) -> LaidRow:
    """Shape the visible characters at their full row's line breaks.

    A page can start at a later visual line. Keep its source offset for
    selection, word links and lookup. A word opening a new visual line
    can move on its own without changing the engine's cached layout.
    """
    original = row.row.text
    text = original[first:end]
    full = row.layout
    display = text.rstrip() + CONTINUATION if continues else text
    layout = _ComposedLineLayout(display, full.font())
    option = QTextOption(full.textOption())
    option.setWrapMode(QTextOption.WrapMode.NoWrap)
    layout.setTextOption(option)
    first_unit = _units(original, 0, first)
    end_unit = _units(original, 0, end)
    format_end = (
        first_unit + _units(text.rstrip(), 0, len(text)) if continues else end_unit
    )
    layout.source_units = format_end - first_unit
    formats = []
    for fmt in full.formats():
        start = max(fmt.start, first_unit)
        stop = min(fmt.start + fmt.length, format_end)
        if stop > start:
            fmt.start, fmt.length = start - first_unit, stop - start
            formats.append(fmt)
    layout.setFormats(formats)
    layout.setPosition(full.position())
    layout.setCacheEnabled(True)
    layout.beginLayout()
    first_line = full.lineForTextPosition(first_unit)
    y = first_line.y() if first and first_line.isValid() else 0.0
    last_start = first
    # Start at the visible line. A long source row is sliced once per line.
    first_number = first_line.lineNumber() if first_line.isValid() else 0
    for i in range(first_number, full.lineCount()):
        source = full.lineAt(i)
        start_unit = source.textStart()
        stop_unit = start_unit + source.textLength()
        if stop_unit <= first_unit:
            continue
        if start_unit >= end_unit:
            break
        qt_line = layout.createLine()
        if not qt_line.isValid():
            break
        if continues:
            qt_line.setNumColumns(format_end - first_unit + len(CONTINUATION))
        elif stop_unit >= end_unit:
            # All remaining text fits. Qt already gave us its UTF-16 limits.
            qt_line.setNumColumns(end_unit - first_unit - qt_line.textStart())
        else:
            last = _codepoints(original, stop_unit)
            _break_at(qt_line, text, last - first)
        pos = source.position() - QPointF(0, y)
        if stop_unit >= end_unit:
            pos += offset
        qt_line.setPosition(pos)
        last_start = (
            first if start_unit == first_unit else _codepoints(original, start_unit)
        )
        if stop_unit >= end_unit:
            break
    layout.endLayout()

    def visible_marks(
        marks: tuple[Placed, ...], font: QFont | None, later: bool
    ) -> tuple[Placed, ...]:
        placed = tuple(
            replace(
                mark,
                start=mark.start - first,
                end=mark.end - first if mark.end >= 0 else -1,
                x=mark.x + (offset.x() if mark.start >= last_start else 0.0),
                y=mark.y - y + (offset.y() if mark.start >= last_start else 0.0),
            )
            for mark in marks
            if first <= mark.start < end
        )
        if (
            continues
            and placed
            and font is not None
            and placed[-1].font is None
            and later
        ):
            # Readings use their own baseline and font. The suffix belongs
            # to no word, so it has no source span or link colour.
            x = cursor_x(layout.lineAt(0), format_end - first_unit)
            x = max(
                x, placed[-1].x + QFontMetricsF(font).horizontalAdvance(placed[-1].text)
            )
            placed += (Placed(x, placed[-1].y, CONTINUATION, len(text)),)
        return placed

    linked_end = first + len(text.rstrip()) if continues else end
    shown = replace(
        row.row,
        text=text,
        links=tuple(
            replace(
                link,
                start=max(first, link.start) - first,
                end=min(linked_end, link.end) - first,
            )
            for link in row.row.links
            if link.start < linked_end and link.end > first
        ),
        established=None
        if row.row.established is None
        else max(0, min(end, row.row.established) - first),
        corrected=tuple(
            (max(first, a) - first, min(end, b) - first)
            for a, b in row.row.corrected
            if a < end and b > first
        ),
    )
    return replace(
        row,
        row=shown,
        layout=layout,
        start=row.start + first,
        continues=continues,
        top=row.top + y,
        above=visible_marks(
            row.above,
            row.above_font,
            row.row.continues or any(m.start >= end for m in row.above),
        ),
        below=visible_marks(
            row.below,
            row.below_font,
            row.row.continues or any(m.start >= end for m in row.below),
        ),
        trails=(),
    )


TRAIL_ALPHA = 0.6
"""A poured caption's ellipses, this much fainter than the text they join:
they part the clauses, they aren't words."""


def _trails(painter: QPainter, row: LaidRow, at: QPointF, color: QColor) -> None:
    """The ellipses after `row`'s text (drawn at `at`): its joins with the
    next clause, and the ends of lines that run on."""
    faint = QColor(color)
    faint.setAlphaF(color.alphaF() * TRAIL_ALPHA)
    painter.save()
    painter.setPen(faint)
    painter.setFont(row.layout.font())
    for point in row.trails:
        painter.drawText(QPointF(at.x() + point.x(), at.y() + point.y()), ELLIPSIS)
    painter.restore()
