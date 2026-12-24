"""Shared tinted language tag pills for History and Words.

One palette, one contrast calculation and one variety formatting helper so
History rows and Words' saved sentence cards draw the same language pill in
both themes without redefining colours or labels.
"""

from __future__ import annotations

from collections.abc import Sequence
from functools import lru_cache

from PySide6.QtCore import QEvent, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPaintEvent
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget

from polyglotic_desktop.core.learning.languages import learned_code
from polyglotic_desktop.core.listening.spoken import SPOKEN_LANGUAGES
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.languages import spoken_name
from polyglotic_desktop.ui_next.lookup_card import dialect_name
from polyglotic_desktop.ui_next.views.contrast import readable_on
from polyglotic_desktop.ui_next.views.history_tiles import TAG_ALPHA

TAG_DARK: dict[str, str] = {
    "ja": "#ff9aa6",
    "zh": "#f2b866",
    "zh-hant": "#f2b866",
    "en": "#8fb4ff",
    "yue": "#c3a6ff",
    "es": "#f2a97e",
    "fr": "#9cb8ff",
    "de": "#e6c373",
    "ko": "#7bd4b8",
    "pt": "#82d49c",
    "it": "#85d0c8",
    "ru": "#e89ec8",
}

TAG_LIGHT: dict[str, str] = {
    "ja": "#b0303f",
    "zh": "#96580a",
    "zh-hant": "#96580a",
    "en": "#2d5cc0",
    "yue": "#6a3fc0",
    "es": "#a84a16",
    "fr": "#3656b8",
    "de": "#8a620b",
    "ko": "#157a5c",
    "pt": "#1f7a3f",
    "it": "#15756c",
    "ru": "#9c3370",
}

_MANDARIN_CODES = frozenset({"zh", "zh-hans", "zh-cn", "zh-hant", "zh-tw", "zh-hk"})

_ARABIC_VARIETIES = {
    "eg": "arz",
    "egy": "arz",
    "egyptian": "arz",
    "lb": "apc",
    "sy": "apc",
    "levant": "apc",
    "levantine": "apc",
    "gulf": "afb",
    "ma": "ary",
    "moroccan": "ary",
}


def blend_hex(foreground: str, background: str, alpha: float) -> str:
    """Blend `foreground` over `background` at `alpha` (0-1)."""
    fg, bg = QColor(foreground), QColor(background)
    r = round(fg.red() * alpha + bg.red() * (1.0 - alpha))
    g = round(fg.green() * alpha + bg.green() * (1.0 - alpha))
    b = round(fg.blue() * alpha + bg.blue() * (1.0 - alpha))
    return QColor(r, g, b).name()


def base_language_code(code: str) -> str:
    """Normalised primary code for palette sharing across varieties."""
    raw = code.strip().lower().replace("_", "-")
    if not raw:
        return ""
    if raw in _MANDARIN_CODES:
        return "zh"
    return raw.split("-", 1)[0]


def filter_language_code(code: str) -> str:
    """Spoken language code used by Words' spoken-language filter, or ''."""
    raw = code.strip()
    if not raw:
        return ""
    learned = learned_code(raw)
    if learned in SPOKEN_LANGUAGES:
        return learned
    base = base_language_code(raw)
    return base if base in SPOKEN_LANGUAGES else ""


def spoken_tag_text(code: str) -> str:
    """Display label for a spoken-language pill, or '' if unknown/empty."""
    raw = code.strip().lower().replace("_", "-")
    if not raw:
        return ""
    if raw in _MANDARIN_CODES:
        return spoken_name("zh")
    if raw in SPOKEN_LANGUAGES:
        return spoken_name(raw)
    base, sep, sub = raw.partition("-")
    if base not in SPOKEN_LANGUAGES:
        return ""
    name = spoken_name(base)
    if not sep or not sub:
        return name
    variety = dialect_name(_ARABIC_VARIETIES.get(sub, sub)) if base == "ar" else ""
    return f"{name} · {variety}" if variety else name


@lru_cache(maxsize=128)
def _tag_colours_cached(
    norm: str, dark: bool, surface_bg: str, fallback_dim: str
) -> tuple[str, str]:
    palette = TAG_DARK if dark else TAG_LIGHT
    base = palette.get(norm) or palette.get(base_language_code(norm)) or fallback_dim
    pill_bg = blend_hex(base, surface_bg, TAG_ALPHA.value)
    return pill_bg, readable_on(base, pill_bg)


def tag_colours_for(
    code: str, *, dark: bool, surface_bg: str, fallback_dim: str
) -> tuple[str, str]:
    """Return `(pill_bg, pill_fg)` for an explicit dark/light surface."""
    norm = code.strip().lower().replace("_", "-")
    return _tag_colours_cached(norm, dark, surface_bg, fallback_dim)


def tag_colours(code: str, theme: style.Theme, surface_bg: str) -> tuple[str, str]:
    """Return `(pill_bg, pill_fg)` matching History's tinted pill palette."""
    return tag_colours_for(
        code, dark=theme.dark, surface_bg=surface_bg, fallback_dim=theme["TEXT_DIM"]
    )


class LanguageTag(QLabel):
    """Tinted rounded language pill shared with History's session rows."""

    def __init__(
        self, code: str, text: str | None = None, parent: QWidget | None = None
    ) -> None:
        super().__init__(text if text is not None else spoken_tag_text(code), parent)
        self.code = code.strip()
        self.pill_bg = self.pill_fg = ""
        self._px = 0
        self._surface: tuple[bool, str, str] | None = None
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._apply_style()

    def set_surface(self, surface: tuple[bool, str, str] | None) -> None:
        """Override theme detection for docked glass (`(dark, surface_bg, dim)`)."""
        if self._surface != surface:
            self._surface = surface
            self._apply_style()

    def sizeHint(self) -> QSize:
        fm = QFontMetrics(pill_font(self.font(), 12))
        return QSize(fm.horizontalAdvance(self.text()) + 14, fm.height() + 2)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def _apply_style(self) -> None:
        if self._surface is not None:
            dark, surface_bg, fallback_dim = self._surface
            colours = tag_colours_for(
                self.code, dark=dark, surface_bg=surface_bg, fallback_dim=fallback_dim
            )
        else:
            theme = style.current()
            colours = tag_colours(self.code, theme, theme["SURFACE"])
        px = style.px(12)
        if colours != (self.pill_bg, self.pill_fg) or px != self._px:
            self.pill_bg, self.pill_fg = colours
            self._px = px
            self.updateGeometry()
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        del event
        radius = float(max(8, ((self._px or style.px(12)) + 6) // 2))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self.pill_bg))
        painter.drawRoundedRect(QRectF(self.rect()), radius, radius)
        painter.setFont(pill_font(self.font(), 12))
        painter.setPen(QColor(self.pill_fg))
        painter.drawText(self.rect(), int(self.alignment()), self.text())

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._apply_style()


TAG_PAD_X = 6
"""Horizontal padding inside a painted row language tag pill (100 % text size)."""
TAG_GAP = 6
"""Space between a row's heard-count text and its painted language tag pill."""


def pill_font(base: QFont, size: int = 11) -> QFont:
    font = QFont(base)
    font.setPixelSize(style.px(size))
    font.setWeight(QFont.Weight.DemiBold)
    return font


@lru_cache(maxsize=32)
def _note_pill_colours_cached(base: str, surface_bg: str) -> tuple[str, str]:
    pill_bg = blend_hex(base, surface_bg, TAG_ALPHA.value)
    return pill_bg, readable_on(base, pill_bg)


def note_pill_colours(theme: style.Theme, surface_bg: str) -> tuple[str, str]:
    """Return `(pill_bg, pill_fg)` for the quiet closed-row `"note"` mark."""
    return _note_pill_colours_cached(theme["TEXT_DIM"], surface_bg)


def details_with_pills_layout(
    details: str,
    pills: Sequence[str],
    width: int,
    details_metrics: QFontMetrics,
    pill_metrics: QFontMetrics,
    *,
    pad_x: int,
    gap: int,
) -> tuple[str, int, tuple[tuple[int, int], ...]]:
    """Reserve every pill's full width before eliding `details`.

    Returns `(elided_details, details_room, ((pill_x, pill_w), ...))`.
    Pill text is never elided.
    """
    shown = [pill for pill in pills if pill]
    if not shown:
        elided = (
            details_metrics.elidedText(details, Qt.TextElideMode.ElideRight, width)
            if details
            else ""
        )
        return elided, width, ()
    widths = [pill_metrics.horizontalAdvance(pill) + 2 * pad_x for pill in shown]
    pills_total = sum(widths) + gap * (len(widths) - 1)
    details_room = max(0, width - pills_total - gap) if details else 0
    elided = (
        details_metrics.elidedText(details, Qt.TextElideMode.ElideRight, details_room)
        if details and details_room > 0
        else ""
    )
    if elided and details_metrics.horizontalAdvance(elided) > details_room:
        elided = ""
    x = (details_metrics.horizontalAdvance(elided) + gap) if elided else 0
    placed: list[tuple[int, int]] = []
    for pill_w in widths:
        placed.append((x, pill_w))
        x += pill_w + gap
    return elided, details_room, tuple(placed)


def details_row_height(
    details: str,
    tag: str,
    details_font: QFont,
    tag_font: QFont,
    *,
    note_pill: str = "",
    details_metrics: QFontMetrics | None = None,
    tag_metrics: QFontMetrics | None = None,
) -> int:
    if not (details or tag or note_pill):
        return 0
    dm = details_metrics if details_metrics is not None else QFontMetrics(details_font)
    tm = tag_metrics if tag_metrics is not None else QFontMetrics(tag_font)
    return max(dm.height(), tm.height() + 2)


def paint_details_with_tag(
    painter: QPainter,
    rect: QRect,
    details: str,
    language: str,
    tag: str,
    details_font: QFont,
    tag_font: QFont,
    theme: style.Theme,
    *,
    note_pill: str = "",
    details_metrics: QFontMetrics | None = None,
    tag_metrics: QFontMetrics | None = None,
    pad_x: int | None = None,
    gap: int | None = None,
    faint_color: QColor | None = None,
) -> None:
    """Paint faint details and optional non-elided language and note pills."""
    dm = details_metrics if details_metrics is not None else QFontMetrics(details_font)
    tm = tag_metrics if tag_metrics is not None else QFontMetrics(tag_font)
    pills: list[tuple[str, tuple[str, str]]] = []
    surface = theme["SURFACE"]
    if tag:
        pills.append((tag, tag_colours(language, theme, surface)))
    if note_pill:
        pills.append((note_pill, note_pill_colours(theme, surface)))
    elided, details_room, placed = details_with_pills_layout(
        details,
        [text for text, _ in pills],
        rect.width(),
        dm,
        tm,
        pad_x=pad_x if pad_x is not None else style.px(TAG_PAD_X),
        gap=gap if gap is not None else style.px(TAG_GAP),
    )
    flags = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
    if elided:
        painter.setFont(details_font)
        painter.setPen(
            faint_color if faint_color is not None else QColor(theme["TEXT_FAINT"])
        )
        painter.drawText(
            QRect(rect.left(), rect.top(), details_room, rect.height()), flags, elided
        )
    if pills:
        pill_h = min(rect.height(), tm.height() + 2)
        pill_y = rect.top() + (rect.height() - pill_h) // 2
        radius = max(6, pill_h // 2)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setFont(tag_font)
        for (pill_text, (pill_bg, pill_fg)), (pill_x_off, pill_w) in zip(
            pills, placed, strict=True
        ):
            pill_rect = QRect(rect.left() + pill_x_off, pill_y, pill_w, pill_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(pill_bg))
            painter.drawRoundedRect(pill_rect, radius, radius)
            painter.setPen(QColor(pill_fg))
            painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, pill_text)
