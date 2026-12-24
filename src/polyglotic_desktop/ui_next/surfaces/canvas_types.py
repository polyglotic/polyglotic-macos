"""Shared constants, colours, heading layout, and surface protocol for CaptionLineCanvas."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QGuiApplication, QTextLayout

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.render.caption_layout import CaptionStyle
from polyglotic_desktop.ui_next.render.caption_selection import CaptionDetails
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.scroll import Scroll
from polyglotic_desktop.ui_next.views.sentence_links import word_links_active

PAD = 16
GAP = 14
HEADING_GAP = 3
HEADING_PX = 12
SELECTED = 0.35
WHEEL_STEP = 60
LINES_LAID_OUT = 300
STYLE = CaptionStyle(
    text_px=16.0,
    row_gap=2.0,
    clause_gap=5.0,
    weight=QFont.Weight.Normal,
    own_right=True,
)
YOU = "#7c9cff"
SEARCH_JUMP_FLASH_MS = 1100


def _style_for(look: CaptionLook) -> CaptionStyle:
    """The transcript type with the learner's reading-line and word-link choices."""
    links = word_links_active(look)
    return replace(
        STYLE,
        link_room=links,
        arrows=links and look.word_links is WordLinks.ARROWS,
        reading_lines=frozenset(look.reading_lines),
        reading_share=reading_lines.SHARES[look.reading_size],
        reading_past=look.reading_past,
        respelling_past=look.respelling_past,
        reading_system=look.reading_system,
        japanese_reading=look.japanese_reading,
    )


def reduced_motion() -> bool:
    hints = QGuiApplication.styleHints()
    return hints.accessibility().motionPreference() is Qt.MotionPreference.ReducedMotion


@dataclass(frozen=True, slots=True)
class TranscriptColors:
    background: str = "#11151d"
    surface: str = "#181d27"
    surface_2: str = "#1f2532"
    surface_3: str = "#232b3a"
    border: str = "#2a3140"
    text: str = "#e9ecf1"
    dim: str = "#a3abb9"
    translation: str = "#f2c14e"
    faint: str = "#8c95a5"
    accent: str = "#e9ecf1"
    accent_text: str = "#11151d"
    success: str = "#6fcf97"
    focus: str = "#ff8fbe"
    marker: str = "#5c2440"
    light: bool = False

    @classmethod
    def caption(cls, look: CaptionLook) -> TranscriptColors:
        return cls(
            background=look.background,
            text=look.original,
            translation=look.translation,
            light=QColor(look.background).lightnessF() > 0.5,
        )

    def readable(self, color: str) -> QColor:
        """A bright colour as it reads on this theme."""
        found = QColor(color)
        return found.darker(170) if self.light else found

    @classmethod
    def of(cls, theme: style.Theme) -> TranscriptColors:
        """The colours of a window theme."""
        return cls(
            background=theme["BG"],
            surface=theme["SURFACE"],
            surface_2=theme["SURFACE_2"],
            surface_3=theme["SURFACE_3"],
            border=theme["BORDER"],
            text=theme["TEXT"],
            dim=theme["TEXT_DIM"],
            translation=theme["WARNING"],
            faint=theme["TEXT_FAINT"],
            accent=theme["ACCENT"],
            accent_text=theme["ACCENT_TEXT"],
            success=theme["SUCCESS"],
            focus=theme["FOCUS"],
            marker=theme["MARKER"],
            light=not theme.dark,
        )


@dataclass(frozen=True, slots=True)
class _Heading:
    """A line's heading laid out: what it says, and its layout."""

    said: tuple[object, ...]
    layout: QTextLayout
    height: float
    you: tuple[int, int] | None
    dot: tuple[float, str] | None = None


class CaptionSurface(Protocol):
    @property
    def lines(self) -> Sequence[Line]: ...

    @property
    def scroll(self) -> Scroll: ...

    @property
    def revision(self) -> int: ...

    @property
    def text_size(self) -> float: ...

    @property
    def search_pattern(self) -> re.Pattern[str] | None: ...

    @property
    def captions(self) -> CaptionDetails: ...

    def go_live(self) -> None: ...
