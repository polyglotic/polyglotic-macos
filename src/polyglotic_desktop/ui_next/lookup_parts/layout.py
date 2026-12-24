"""Theme constants and painted layout primitives for LookupCard."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QTextCharFormat,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import glyphs, style
from polyglotic_desktop.ui_next.kit.copying import Painted
from polyglotic_desktop.ui_next.lookup_parts.copy import SMALLEST_HEADWORD
from polyglotic_desktop.ui_next.views.lookup import WordAt
from polyglotic_desktop.ui_next.views.speech import Say
from polyglotic_desktop.ui_next.views.tone import SAVED_WORD_INK

HOVER_MS = 100
FOLLOW_MS = 40
HIDE_MS = 150
LEAVE_MS = 10_000
POLL_MS = 40
WIDTH = 360
HOVER_WIDTHS = (160, 320)
PAD = 14
GAP = 6
SURFACE, LINE, TEXT, DIM, FAINT = "#191d24", "#2a303b", "#e9ecf2", "#a0a8b6", "#848c9c"
ACCENT, ACCENT_TEXT = "#7c9cff", "#0d1220"
SELECTED = 0.35
_DARK_CARD = style.Theme(
    {
        "SURFACE": SURFACE,
        "BORDER": LINE,
        "TEXT": TEXT,
        "TEXT_DIM": DIM,
        "TEXT_FAINT": FAINT,
        "ACCENT": ACCENT,
        "ACCENT_TEXT": ACCENT_TEXT,
        "SUCCESS": SAVED_WORD_INK,
        "WARNING": "#ffd27a",
    }
)
CHENGYU = "#ffb86b"
ROW = "part:"
SAY_KEY = Qt.Key.Key_R
SAY_GLYPHS = {
    Say.READY: (glyphs.Glyph.SPEAKER, "TEXT_DIM"),
    Say.SPEAKING: (glyphs.Glyph.SPEAKING, "ACCENT"),
    Say.NO_VOICE: (glyphs.Glyph.NO_VOICE, "TEXT_FAINT"),
}
_TYPING = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


def _has_selection(widget: QWidget | None) -> bool:
    selected = getattr(widget, "hasSelectedText", None)
    return callable(selected) and bool(selected())


def _alpha(color: str, alpha: float) -> QColor:
    found = QColor(color)
    found.setAlphaF(alpha)
    return found


def fitted(text: str, font: QFont, room: float) -> tuple[QFont, bool]:
    """Shrink `font` one px at a time down to `SMALLEST_HEADWORD` to fit `room`."""
    fitting = QFont(font)
    size = fitting.pixelSize()
    least = max(1, round(size * SMALLEST_HEADWORD))
    while QFontMetricsF(fitting).horizontalAdvance(text) > room:
        if size <= least:
            return fitting, False
        size -= 1
        fitting.setPixelSize(size)
    return fitting, True


@dataclass
class _Run:
    """One line of text, drawn at its baseline."""

    text: str
    font: QFont
    color: QColor
    at: QPointF


@dataclass
class _Block:
    """Text laid out to wrap, drawn from its top left."""

    layout: QTextLayout
    color: QColor
    at: QPointF
    formats: list[QTextLayout.FormatRange] = field(default_factory=list)


@dataclass
class _Box:
    """A chip, a button or a row's background; `hit`: what a click on it does."""

    rect: QRectF
    fill: QColor | None = None
    border: QColor | None = None
    radius: float = 6.0
    hit: str | None = None


@dataclass
class _Piece:
    """Something in a row: words in a font, in a box or not."""

    text: str
    font: QFont
    color: str
    box: tuple[QColor | None, QColor | None] | None = None
    hit: str | None = None
    tooltip: str = ""


class _Painted:
    """The card laid out top to bottom, ready to paint: boxes, then text."""

    def __init__(self, width: int, ink: style.Theme = _DARK_CARD) -> None:
        self.ink = ink
        self.width = width
        self.y = float(PAD)
        self.boxes: list[_Box] = []
        self.runs: list[_Run] = []
        self.blocks: list[_Block] = []
        self.glyphs: list[tuple[glyphs.Glyph, QRectF, QColor]] = []
        self.texts: list[Painted] = []
        self.tips: list[tuple[QRectF, str]] = []
        self.lines = 0

    def tip_at(self, pos: QPointF) -> tuple[QRectF, str] | None:
        return next(
            ((rect, tip) for rect, tip in self.tips if rect.contains(pos)), None
        )

    def new_line(self) -> int:
        self.lines += 1
        return self.lines

    def selectable(
        self, text: str, font: QFont, x: float, baseline: float, line: int
    ) -> None:
        if not text:
            return
        layout = _one_line(text, font)
        top = baseline - layout.lineAt(0).ascent()
        self.texts.append(Painted(text, layout, QPointF(x, top), line))

    @property
    def right(self) -> float:
        return self.width - PAD

    def row(self, pieces: Sequence[_Piece], gap: float = 8.0, right: float = 0) -> None:
        line: list[tuple[_Piece, float, QFontMetricsF]] = []
        x = float(PAD)
        for piece in pieces:
            metrics = QFontMetricsF(piece.font)
            width = metrics.horizontalAdvance(piece.text) + (16 if piece.box else 0)
            if (
                piece.box is None
                and piece.hit is None
                and width > self.right - right - PAD
            ):
                if line:
                    self._place(line)
                    line, x = [], float(PAD)
                self.text(piece.text, piece.font, piece.color, right=right)
                continue
            if line and x + width > self.right - right:
                self._place(line)
                line, x = [], float(PAD)
            line.append((piece, x, metrics))
            x += width + gap
        if line:
            self._place(line)

    def _place(self, line: list[tuple[_Piece, float, QFontMetricsF]]) -> None:
        ascent = max(m.ascent() + (4 if p.box else 0) for p, _, m in line)
        descent = max(m.descent() + (4 if p.box else 0) for p, _, m in line)
        baseline = self.y + ascent
        number = self.new_line()
        for piece, x, metrics in line:
            text_x = x + (8 if piece.box else 0)
            if piece.box is None and piece.hit is None:
                self.selectable(piece.text, piece.font, text_x, baseline, number)
            if piece.box is not None:
                fill, border = piece.box
                width = metrics.horizontalAdvance(piece.text) + 16
                rect = QRectF(
                    x, baseline - metrics.ascent() - 4, width, metrics.height() + 8
                )
                self.boxes.append(
                    _Box(rect, fill, border, rect.height() / 2, piece.hit)
                )
                if piece.tooltip:
                    self.tips.append((rect, piece.tooltip))
            elif piece.tooltip:
                rect = QRectF(
                    x,
                    baseline - metrics.ascent(),
                    metrics.horizontalAdvance(piece.text),
                    metrics.height(),
                )
                self.tips.append((rect, piece.tooltip))
            at = QPointF(text_x, baseline)
            self.runs.append(_Run(piece.text, piece.font, QColor(piece.color), at))
        self.y = baseline + descent + 2

    def text(
        self,
        text: str,
        font: QFont,
        color: str,
        x: float = PAD,
        formats: Sequence[tuple[int, int, QTextCharFormat]] = (),
        right: float = 0,
        fonts: Sequence[QTextLayout.FormatRange] = (),
    ) -> float:
        layout, height = _laid(text, font, self.right - right - x, fonts)
        self.texts.append(Painted(text, layout, QPointF(x, self.y), self.new_line()))
        ranges = []
        for start, end, format_ in formats:
            selection = QTextLayout.FormatRange()
            selection.start, selection.length = start, end - start
            selection.format = format_
            ranges.append(selection)
        self.blocks.append(_Block(layout, QColor(color), QPointF(x, self.y), ranges))
        self.y += height + 2
        return height

    def space(self, pixels: float) -> None:
        self.y += pixels

    def height(self) -> int:
        return round(self.y + PAD - 2)


def _one_line(text: str, font: QFont) -> QTextLayout:
    layout = QTextLayout(text, font)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.NoWrap)
    layout.setTextOption(option)
    layout.beginLayout()
    line = layout.createLine()
    line.setPosition(QPointF(0, 0))
    layout.endLayout()
    return layout


def _laid(
    text: str,
    font: QFont,
    width: float,
    fonts: Sequence[QTextLayout.FormatRange] = (),
) -> tuple[QTextLayout, float]:
    layout = QTextLayout(text, font)
    if fonts:
        layout.setFormats(fonts)
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    height = 0.0
    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(max(10.0, width))
        line.setPosition(QPointF(0, height))
        height += line.height()
    layout.endLayout()
    return layout, height


def _same_word(shown: WordAt, again: WordAt) -> bool:
    return (
        again.key == shown.key
        and again.word == shown.word
        and again.language == shown.language
    )
