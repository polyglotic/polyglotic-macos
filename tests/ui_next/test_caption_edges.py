"""Caption outlines and contrast."""

from dataclasses import replace

import pytest
from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore
from tests.ui_next.colour_palettes import BY_KEY, PRESETS
from tests.ui_next.made_up import EN, finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.main import caption_look, look_settings
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.caption_window import look_ink
from polyglotic_desktop.ui_next.render.caption_layout import CaptionLayout, Ink
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, TextEdge
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.tone import edge_colour


def test_the_edge_stands_furthest_from_the_text() -> None:
    for preset in PRESETS:
        for text in (preset.original, preset.translation):
            dark = preset.key == "paper"
            assert edge_colour(text) == ("#ffffff" if dark else "#000000"), (
                preset.key,
                text,
            )


def test_nothing_is_drawn_around_the_letters_until_chosen() -> None:
    assert CaptionLook().edge is TextEdge.NONE
    assert look_ink(Ink(), CaptionLook()).edge is TextEdge.NONE
    for edge in (TextEdge.SHADOW, TextEdge.OUTLINE):
        assert look_ink(Ink(), CaptionLook(edge=edge)).edge is edge
        assert look_ink(Ink(), CaptionLook(edge=edge)).edge is edge


def test_the_edge_is_kept_and_read_leniently() -> None:
    """An F row fixed at none (decision 0306): a saved outline stays on
    disk, and the window reads the default."""
    store = MemorySettingsStore({"caption_edge": "outline"})
    settings = Settings(store)
    settings.update(opacity=0.51)
    assert store.values["caption_edge"] == "outline"
    assert caption_look(settings.value).edge is TextEdge.NONE
    assert caption_look(AppSettings()).edge is TextEdge.NONE
    assert "caption_edge" not in look_settings(
        replace(CaptionLook(), edge=TextEdge.OUTLINE)
    )
    for wrong in ("glow", 1, None, True):
        assert (
            caption_look(AppSettings.from_stored({"caption_edge": wrong})).edge
            is TextEdge.NONE
        )


def _line() -> Line:
    view = CaptionLines((APP,), EN, keep=10, yours=(MIC,))
    view.apply(finished_updates(1, APP)[0])
    return view.lines[0]


def _painted(edge: TextEdge, panel: str, text: str) -> QImage:
    line = _line()
    engine = CaptionLayout()
    laid = engine.laid(line, 600, 1.0)
    image = QImage(640, int(laid.height) + 40, QImage.Format.Format_ARGB32)
    image.fill(QColor(panel))
    painter = QPainter(image)
    ink = Ink(QColor(text), QColor(text), panel=panel, edge=edge)
    engine.paint(painter, line, laid, QPointF(20, 20), ink)
    painter.end()
    return image


def _count(image: QImage, halo: str) -> int:
    """Pixels moved well towards `halo` from the mid grey under them: the
    text itself moves the other way."""
    darker = QColor(halo).lightness() < 128
    return sum(
        1
        for x in range(image.width())
        for y in range(image.height())
        if (image.pixelColor(x, y).lightness() < 98) == darker
        and abs(image.pixelColor(x, y).lightness() - 128) > 30
    )


@pytest.mark.parametrize("edge", [TextEdge.SHADOW, TextEdge.OUTLINE])
@pytest.mark.parametrize("key", ["classic", "paper"])
def test_an_edge_draws_round_the_letters_on_a_dark_panel_and_a_light_one(
    qapp: QApplication, edge: TextEdge, key: str
) -> None:
    """Over a mid grey (a video seen through the panel): an edge in black
    around light text (Classic's), white around dark (Paper's); an outline
    more of it than a shadow."""
    preset = BY_KEY[key]
    grey, text = "#808080", preset.original
    halo = edge_colour(text)
    plain = _count(_painted(TextEdge.NONE, grey, text), halo)
    edged = _count(_painted(edge, grey, text), halo)
    assert edged > plain + 200, (plain, edged)
    if edge is TextEdge.OUTLINE:
        shadow = _count(_painted(TextEdge.SHADOW, grey, text), halo)
        assert edged > shadow


def test_dark_outlined_word_links_stay_bright_and_consistent_across_opacity(
    qapp: QApplication,
) -> None:
    """When Dark mode activates a dark glyph outline at low opacity, word-link
    and saved-word colors match solid Dark mode instead of darkening against white."""
    from tests.ui_next.test_caption_window import window_of
    from tools.recorded_captions import clause, finished

    from polyglotic_desktop.core.listening.display import WordLinks
    from polyglotic_desktop.ui_next.caption.appearance import marks_panel
    from polyglotic_desktop.ui_next.render.caption_layout import (
        LIGHT_LINK_CONTRAST,
        LINK_CONTRAST,
        link_ink,
    )
    from polyglotic_desktop.ui_next.render.caption_marks import (
        LINK_COLORS,
        CaptionMarks,
        link_colours,
    )
    from polyglotic_desktop.ui_next.views.caption_window import LIGHT_PANEL
    from polyglotic_desktop.ui_next.views.contrast import contrast

    dark_solid = CaptionLook(
        opacity=1.0,
        word_links=WordLinks.COLOURS,
        said_in_link_colours=True,
        translation_in_link_colours=True,
    )
    dark_clear = replace(dark_solid, opacity=0.0)
    dark_explicit = replace(dark_solid, opacity=0.88, edge=TextEdge.OUTLINE)

    ink_solid = look_ink(Ink(), dark_solid)
    ink_clear = look_ink(Ink(), dark_clear)
    ink_explicit = look_ink(Ink(), dark_explicit)
    assert ink_solid.edge is TextEdge.NONE
    assert ink_clear.edge is TextEdge.OUTLINE
    assert ink_explicit.edge is TextEdge.OUTLINE

    # Palette selection and link ink colors match solid Dark mode identically.
    assert link_colours(marks_panel(dark_clear)) == link_colours(
        marks_panel(dark_solid)
    )
    assert link_colours(marks_panel(dark_explicit)) == link_colours(
        marks_panel(dark_solid)
    )
    for swatch in LINK_COLORS:
        solid_col = link_ink(QColor(swatch), ink_solid, ink_solid.original).name()
        clear_col = link_ink(QColor(swatch), ink_clear, ink_clear.original).name()
        explicit_col = link_ink(
            QColor(swatch), ink_explicit, ink_explicit.original
        ).name()
        assert clear_col == solid_col, (swatch, clear_col, solid_col)
        assert explicit_col == solid_col, (swatch, explicit_col, solid_col)
        assert contrast(clear_col, dark_solid.background) >= LINK_CONTRAST

    # Light mode preserves its dark-on-light contrast rules even with an explicit outline.
    light_clear = dark_clear.with_panel("light", app_dark=False)
    light_outlined = replace(light_clear, edge=TextEdge.OUTLINE)
    ink_light = look_ink(Ink(), light_outlined)
    for swatch in LINK_COLORS:
        light_col = link_ink(QColor(swatch), ink_light, ink_light.original).name()
        assert contrast(light_col, LIGHT_PANEL) >= LIGHT_LINK_CONTRAST

    # Production CaptionWindow path: opacity 0.0 -> 1.0 keeps identical bright link inks.
    window = window_of(qapp)
    try:
        window.set_look(dark_clear)
        window.view.apply(
            finished(
                "dl-1",
                clause(
                    "我的电脑", "My computer", (("我的", "My"), ("电脑", "computer"))
                ),
                source=APP,
            )
        )
        qapp.processEvents()
        line = window.canvas.view.lines[-1]
        assert window.canvas.ink.edge is TextEdge.OUTLINE
        marks_clear = window.marks(line, 0)
        assert marks_clear
        clear_inks = [
            link_ink(
                fmt.underlineColor(), window.canvas.ink, window.canvas.ink.original
            ).name()
            for _, _, fmt in marks_clear
            if fmt.underlineColor().isValid()
        ]
        assert clear_inks

        window.set_look(dark_solid)
        qapp.processEvents()
        marks_solid = window.marks(line, 0)
        solid_inks = [
            link_ink(
                fmt.underlineColor(), window.canvas.ink, window.canvas.ink.original
            ).name()
            for _, _, fmt in marks_solid
            if fmt.underlineColor().isValid()
        ]
        assert clear_inks == solid_inks
        saved_marks_clear = CaptionMarks(None)
        saved_marks_clear.set_look(WordLinks.COLOURS, marks_panel(dark_clear))
        saved_marks_solid = CaptionMarks(None)
        saved_marks_solid.set_look(WordLinks.COLOURS, marks_panel(dark_solid))
        assert (
            saved_marks_clear._format("saved", "#5c9dff").foreground().color().name()
            == saved_marks_solid._format("saved", "#5c9dff").foreground().color().name()
        )
    finally:
        window.close()
