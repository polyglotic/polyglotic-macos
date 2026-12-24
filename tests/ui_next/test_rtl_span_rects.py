"""Span rects, underlines, dots, arrows, and lookup boxes for RTL/bidi text."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QTextLayout
from PySide6.QtWidgets import QWidget

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import CaptionRow, RowKind
from polyglotic_desktop.ui_next.render.caption_layout import (
    CaptionStyle,
    LaidRow,
    span_rects,
)
from polyglotic_desktop.ui_next.render.caption_links import (
    arrow_curves,
    link_bars,
    paint_dots,
)
from polyglotic_desktop.ui_next.render.caption_selection import lookup_span
from polyglotic_desktop.ui_next.render.caption_types import _units


def _layout(text: str, width: float = 600.0) -> QTextLayout:
    font = QFont()
    font.setPixelSize(22)
    layout = QTextLayout(text, font)
    layout.beginLayout()
    y = 0.0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(width)
        line.setPosition(QPointF(0.0, y))
        y += line.height()
    layout.endLayout()
    return layout


def _span_of(text: str, needle: str) -> tuple[int, int]:
    start = text.index(needle)
    return _units(text, 0, start), _units(text, 0, start + len(needle))


@pytest.mark.parametrize(
    ("text", "first_word", "last_word"),
    [
        ("مرحبا بالعالم", "مرحبا", "بالعالم"),
        ("سلام دنیا خوبی", "سلام", "خوبی"),
    ],
    ids=["arabic-rtl", "persian-rtl"],
)
def test_rtl_word_and_full_spans_have_positive_width_and_rtl_order(
    qapp: object, text: str, first_word: str, last_word: str
) -> None:
    layout = _layout(text)
    full = span_rects(layout, 0, _units(text, 0, len(text)))
    first = span_rects(layout, *_span_of(text, first_word))
    last = span_rects(layout, *_span_of(text, last_word))

    assert len(full) == 1 and full[0].width() > 0 and full[0].height() > 0
    assert len(first) == 1 and first[0].width() > 0
    assert len(last) == 1 and last[0].width() > 0
    # In RTL, the first logical word sits to the right of the last word.
    assert first[0].left() > last[0].left()
    assert first[0].right() <= full[0].right() + 0.5
    assert last[0].left() >= full[0].left() - 0.5


def test_mixed_bidi_cross_boundary_span_splits_disjoint_positive_rects(
    qapp: object,
) -> None:
    text = "أهلا hello بك"
    layout = _layout(text)
    arabic_first = span_rects(layout, *_span_of(text, "أهلا"))
    latin_mid = span_rects(layout, *_span_of(text, "hello"))
    arabic_last = span_rects(layout, *_span_of(text, "بك"))

    assert len(arabic_first) == 1 and arabic_first[0].width() > 0
    assert len(latin_mid) == 1 and latin_mid[0].width() > 0
    assert len(arabic_last) == 1 and arabic_last[0].width() > 0
    assert arabic_last[0].left() < latin_mid[0].left() < arabic_first[0].left()

    # Logical span crossing from RTL into the first letter of LTR ("لا h").
    start, end = _span_of(text, "لا h")
    cross = span_rects(layout, start, end)
    rest_latin = span_rects(layout, *_span_of(text, "ello"))
    # "hello" must include 'h', extending left of "ello".
    assert latin_mid[0].left() < rest_latin[0].left() - 1.0
    assert len(cross) == 2
    assert all(rect.width() > 0 and rect.height() > 0 for rect in cross)
    # The disjoint segments must not cover the unselected "ello" glyphs.
    for rect in cross:
        overlap = rect.intersected(rest_latin[0])
        assert overlap.width() < 0.5

    # Symmetric case: LTR paragraph with embedded RTL ("hi مرحبا bye").
    ltr_bidi = "hi مرحبا bye"
    ltr_layout = _layout(ltr_bidi)
    ar_word = span_rects(ltr_layout, *_span_of(ltr_bidi, "مرحبا"))
    ar_tail = span_rects(ltr_layout, *_span_of(ltr_bidi, "رحبا"))
    assert len(ar_word) == 1 and ar_word[0].width() > 0
    assert len(ar_tail) == 1 and ar_tail[0].width() > 0
    # "مرحبا" must include 'م' on its right, not collapse at the bidi boundary.
    assert ar_word[0].right() > ar_tail[0].right() + 1.0

    full = span_rects(layout, 0, _units(text, 0, len(text)))
    assert len(full) >= 1
    assert all(rect.width() > 0 and rect.height() > 0 for rect in full)


def test_arabic_with_harakat_spans_stay_positive(qapp: object) -> None:
    text = "مَرْحَباً بِالعَالَم"
    layout = _layout(text)
    first = span_rects(layout, *_span_of(text, "مَرْحَباً"))
    assert len(first) == 1 and first[0].width() > 0 and first[0].height() > 0


@pytest.mark.parametrize(
    ("text", "word"),
    [
        ("hello world", "world"),
        ("こんにちは世界", "世界"),
    ],
    ids=["ascii-ltr", "cjk-ltr"],
)
def test_ltr_spans_stay_single_positive_rect(
    qapp: object, text: str, word: str
) -> None:
    layout = _layout(text)
    rects = span_rects(layout, *_span_of(text, word))
    assert len(rects) == 1 and rects[0].width() > 0 and rects[0].height() > 0


def test_rtl_link_bars_dots_arrows_and_lookup_span(qapp: object) -> None:
    arabic = "مرحبا بالعالم"
    english = "hello world"
    ar_layout = _layout(arabic)
    en_layout = _layout(english)
    style = CaptionStyle()

    ar_span = _span_of(arabic, "مرحبا")
    en_span = _span_of(english, "hello")
    bars = link_bars(ar_layout, [(ar_span[0], ar_span[1], QColor("#7c9cff"), 1)], style)
    assert len(bars) == 1 and bars[0][1].width() > 0 and bars[0][1].height() > 0

    ar_rect = span_rects(ar_layout, *ar_span)[0]
    assert abs(bars[0][1].left() - ar_rect.left()) < 0.5
    assert abs(bars[0][1].right() - ar_rect.right()) < 0.5

    # paint_dots must actually draw pixels beneath an RTL word.
    image = QImage(640, 80, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    paint_dots(
        painter,
        ar_layout,
        QPointF(10.0, 10.0),
        [(ar_span[0], ar_span[1], QColor("#7c9cff"), False)],
        1.0,
    )
    painter.end()
    painted = sum(
        1
        for y in range(image.height())
        for x in range(image.width())
        if QColor.fromRgba(image.pixel(x, y)).alpha() > 0
    )
    assert painted > 0

    # arrow_curves anchors on the RTL word's visual horizontal centre.
    ar_row = LaidRow(
        row=CaptionRow(arabic, RowKind.ORIGINAL, Language("ar"), 0, True),
        layout=ar_layout,
        top=0.0,
        index=0,
    )
    en_row = LaidRow(
        row=CaptionRow(english, RowKind.TRANSLATION, Language("en"), 0, False),
        layout=en_layout,
        top=60.0,
        index=1,
    )
    curves = arrow_curves(
        [
            (ar_row, QPointF(0.0, 0.0), [(ar_span[0], ar_span[1], QColor("#fff"), 1)]),
            (en_row, QPointF(0.0, 60.0), [(en_span[0], en_span[1], QColor("#fff"), 1)]),
        ],
        style,
    )
    assert len(curves) == 1
    start_pt = curves[0][2].pointAtPercent(0.0)
    assert abs(start_pt.x() - ar_rect.center().x()) < 0.5

    # lookup_span returns a positive-width global bounding rect for RTL words.
    widget = QWidget()
    try:
        widget.resize(640, 120)
        anchors = lookup_span(widget, [ar_rect], QPointF(0.0, 0.0))
        assert anchors is not None
        word_rect, line_rect = anchors
        assert word_rect.width > 0 and word_rect.height > 0
        assert line_rect.width == widget.width() and line_rect.height > 0
    finally:
        widget.deleteLater()
