"""How a caption window sizes its panel and draws its captions."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont

from polyglotic_desktop.core.listening.display import LongLines, WordLinks
from polyglotic_desktop.ui_next.caption.canvas import (
    LINE_ACTION_BORDER,
    LINE_ACTION_MARGIN,
    shown_links,
)
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.render.caption_layout import (
    LINK_GAP_PX,
    LINK_PX,
    CaptionStyle,
    Ink,
)
from polyglotic_desktop.ui_next.render.caption_marks import Panel
from polyglotic_desktop.ui_next.render.caption_paint import MARK_RADIUS
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, TextEdge
from polyglotic_desktop.ui_next.views.contrast import luminance, minimum_panel_opacity
from polyglotic_desktop.ui_next.views.flow import Cut, FlowOptions
from polyglotic_desktop.ui_next.views.lab import Join
from polyglotic_desktop.ui_next.views.placement import Size
from polyglotic_desktop.ui_next.views.tone import (
    caption_text_colour,
    reading_weight,
    vibrant,
)

if TYPE_CHECKING:
    from PySide6.QtWidgets import QWidget

CORRECTION = "#f0a070"
"""Warm highlight for quiet corrections (decision 0228).

Hold the highlight briefly, then fade back to the row colour over
`CORRECTION_SEC`.
"""


# The corners of a word's box under the mouse and of the strip's buttons:
# the interface's small radius (`style`'s small buttons and list items, the
# transcript's hovered word). Both were 5 px, on no scale.
def line_action_radius() -> int:
    """The hover Save/Copy buttons' corners: the pill's, inside its border
    and margin (`LINE_ACTION_MARGIN`)."""
    return MARK_RADIUS - LINE_ACTION_BORDER - LINE_ACTION_MARGIN


def least_size(least: Size) -> Size:
    """A window's minimum (`MIN_PANEL`) at the text size now:
    wide enough for its hover band."""
    return Size(style.px(least.width), least.height)


def one_layout(
    look: CaptionLook, long_lines: LongLines = LongLines.GROUPED
) -> FlowOptions:
    """The one layout's options for `look`.

    Every caption-window mode uses the composer. In particular, the
    translation must be split into composed rows just like the original;
    falling back to Qt's old clause-row pour lets a long translation wrap
    inside one painted row.
    """
    if long_lines is LongLines.DISPLAY_NEW_LINES:
        return FlowOptions(
            Cut.PAIRED,
            share=True,
            split=True,
            join=Join.SPACE,
            show_original=look.show_original,
        )
    return FlowOptions(show_original=look.show_original)


def caption_style(
    look: CaptionLook,
    translation_size: float | None = None,
    mine_only: bool = False,
    long_lines: LongLines = LongLines.GROUPED,
) -> CaptionStyle:
    """The caption layout's style for `look`: its font, and a word link's
    underline - with room under each row while links are underlined -
    and how your own speech looks. A window's own `translation_size`: its
    translation's independent scale (None: follow the caption's size).
    `mine_only`: the window captions the mic alone - your speech on the right
    there would be every line, like a chat with no one, so it stays on the
    left."""
    links = shown_links(look)
    style = CaptionStyle(
        family=look.font,
        faces=look.faces,
        weight=QFont.Weight(look.thickness),
        reading_weight=QFont.Weight(reading_weight(look.thickness)),
        link_px=LINK_PX[look.link_line],
        link_gap=LINK_GAP_PX[look.link_gap],
        link_room=look.show_original and links in (WordLinks.COLOURS, WordLinks.ARROWS),
        arrows=look.show_original and links is WordLinks.ARROWS,
        translation_size=translation_size,
        own_right=not mine_only,
        own_bar=True,
        flow=one_layout(look, long_lines),
        reading_lines=frozenset(look.reading_lines),
        reading_share=reading_lines.SHARES[look.reading_size],
        reading_past=look.reading_past,
        respelling_past=look.respelling_past,
        reading_system=look.reading_system,
        japanese_reading=look.japanese_reading,
    )

    return style


def _effective_edge(look: CaptionLook, original: str, translation: str) -> TextEdge:
    if look.edge is TextEdge.NONE and look.text_opacity < minimum_panel_opacity(
        look.background, original, translation
    ):
        return TextEdge.OUTLINE
    return look.edge


def marks_panel(look: CaptionLook) -> Panel:
    """What the supported link and deck marks are drawn on."""
    outlined = (
        luminance(look.background) <= 0.5
        and _effective_edge(look, look.original, look.translation) is TextEdge.OUTLINE
    )
    return Panel(
        look.background,
        look.original,
        look.translation,
        opacity=1.0 if outlined else look.text_opacity,
        vibrance=look.vibrance,
    )


def unfinished_ink(ink: Ink) -> Ink:
    """`ink` with text still being spoken at its own faintness: a
    provisional line dim, a live caption a little dim."""
    return replace(
        ink,
        provisional_alpha=Ink.provisional_alpha,
        live_alpha=Ink.live_alpha,
        unfinished=None,
    )


def look_ink(ink: Ink, look: CaptionLook) -> Ink:
    """`ink` as the look draws it: text still being spoken at its own
    faintness (`unfinished_ink`), pinyin in the colour chosen and linked
    words in their link's colour, readable on the panel. Its contrast and vibrance are
    applied by `toned`."""
    return toned(
        replace(
            unfinished_ink(ink),
            reading_colour=look.reading_colour,
            reading=QColor(look.reading_custom),
            said_in_link_colours=look.said_in_link_colours,
            translation_in_link_colours=look.translation_in_link_colours,
            readings_in_link_colours=look.readings_in_link_colours,
            panel=look.background,
            panel_opacity=look.text_opacity,
        ),
        look,
    )


def toned(ink: Ink, look: CaptionLook) -> Ink:
    """`ink` at the look's contrast and vibrance (`views.tone`): its
    colours - what was said, the translation, a reading's picked colour,
    text still being spoken's - at the vibrance;
    the contrast for the layout to draw every line's ink at
    (`caption_layout.drawn_ink`). Word links' colours keep theirs: no
    vibrance keeps every two told apart (`caption_marks.LINK_COLORS`)."""
    edge = _effective_edge(look, ink.original.name(), ink.translation.name())
    if (look.contrast, look.vibrance, edge) == (0, 0, TextEdge.NONE):
        return ink

    def vivid(colour: QColor | None) -> QColor | None:
        return None if colour is None else QColor(vibrant(colour.name(), look.vibrance))

    def row(colour: QColor) -> QColor:
        return QColor(
            caption_text_colour(colour.name(), look.background, look.vibrance)
        )

    return replace(
        ink,
        original=row(ink.original),
        translation=row(ink.translation),
        reading=vivid(ink.reading),
        unfinished=vivid(ink.unfinished),
        contrast=look.contrast,
        vibrance=look.vibrance,
        edge=edge,
    )


def restore_minimised(window: QWidget) -> Callable[[], None]:
    """What brings back a caption or joined window Windows minimised: out of
    the minimised state, and shown, still without activating it."""

    def restore() -> None:
        if window.isMinimized() and window.isVisible():
            # hidden and shown again, as Ctrl+Alt+H twice: shown without
            # activating it - Qt's restore (setWindowState) activated it, on
            # a real window, which a full-screen game can lose to
            window.hide()
            window.setWindowState(
                window.windowState() & ~Qt.WindowState.WindowMinimized
            )
            window.show()

    return restore
