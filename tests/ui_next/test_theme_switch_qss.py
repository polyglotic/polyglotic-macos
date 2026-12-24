"""Reusing themed QSS and applying it at the caption popover boundary."""

from typing import TYPE_CHECKING
from unittest.mock import patch

from polyglotic_desktop.ui_next import panel_glass
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook

if TYPE_CHECKING:
    from PySide6.QtWidgets import QApplication


def test_repeated_theme_stylesheet_lookup_reuses_built_strings() -> None:
    dark = style.Theme()
    light = style.Theme({"BG": "#ffffff", "ACCENT_TEXT": "#ffffff"}, dark=False)
    look = CaptionLook()

    def sheets(theme: style.Theme) -> tuple[str, ...]:
        return (
            style.stylesheet(theme),
            panel_glass.panel_stylesheet(theme, look=look, docked=False),
            panel_glass.panel_stylesheet(theme, look=look, docked=True),
        )

    with patch.object(style, "tick", lambda colour: f"/{colour[1:]}.svg"):
        first = sheets(dark), sheets(light)
        assert all(a != b for a, b in zip(*first, strict=True))
        assert first[0][1] != first[0][2]
        for theme, expected in zip((dark, light), first, strict=True):
            window, wide, docked = sheets(theme)
            assert window is expected[0]
            assert wide is expected[1]
            assert docked is expected[2]
        # Evict both themes, then check fresh builds through the same entry points.
        for index in range(style.SHEET_CACHE_SIZE):
            sheets(style.Theme(heading_family=f"Face {index}"))
        fresh = sheets(dark), sheets(light)
        assert fresh == first
        for before, after in zip(first, fresh, strict=True):
            assert all(a is not b for a, b in zip(before, after, strict=True))


def test_theme_stylesheet_tracks_scale_tokens_fonts_look_and_ticks() -> None:
    tokens = {"BG": "#123456", "ACCENT_TEXT": "#eeeeee"}
    theme = style.Theme(tokens)
    look = CaptionLook()
    scale = style.windows_text_scale()

    def panel() -> str:
        return panel_glass.panel_stylesheet(theme, look=look, docked=True)

    try:
        style.use_text_scale(1.0)
        with patch.object(style, "tick", return_value="") as tick:
            small = panel()
            assert "#123456" in small and "image: url(" not in small
            tokens["BG"] = "#654321"
            assert "#654321" in panel()
            tick.side_effect = lambda colour: (
                "/glass.svg" if colour == "#11151d" else ""
            )
            assert 'image: url("/glass.svg")' in panel()
            tick.side_effect = lambda colour: f"/{colour[1:]}.svg"
            assert 'image: url("/eeeeee.svg")' in style.stylesheet(theme)
            with patch.object(style, "_UI_FAMILY_CSS", "'Test Family'"):
                assert "font-family: 'Test Family'" in panel()
            dark = panel()
            look = look.with_panel("light", False)
            light = panel()
            assert light != dark and light.startswith(style.stylesheet(theme))
            style.use_text_scale(2.25)
            large = panel()
            assert large != light
            assert "QWidget { color: #e9ecf1; font-size: 29px;" in large
    finally:
        style.use_text_scale(scale)


def test_hidden_popovers_defer_set_stylesheet_until_shown(qapp: "QApplication") -> None:
    """Native offscreen test through the caption window's settings button."""
    from tests.ui_next.test_caption_window import window_of

    from polyglotic_desktop.ui_next.settings_popover import DARK_PALETTE, LIGHT_PALETTE

    dark = CaptionLook()
    light = dark.with_panel("light", False)
    scale = style.windows_text_scale()
    window = window_of(qapp, captions=0, look=light)
    try:
        style.use_text_scale(1.0)
        window.toggle_settings()
        popover = window.popover
        assert popover is not None and popover.isVisible()
        popover.hide()
        assert not popover.isVisible()
        with patch.object(
            popover, "setStyleSheet", wraps=popover.setStyleSheet
        ) as apply:
            for look in (dark, light, dark):
                window.set_look(look)
                popover.refresh()
            style.use_text_scale(2.25)
            popover.refresh()
            apply.assert_not_called()
            assert LIGHT_PALETTE.text in popover.styleSheet()
            window.toggle_settings()
            assert popover.isVisible()
            assert DARK_PALETTE.text in popover.styleSheet()
            assert "font-size: 27px" in popover.styleSheet()
            popover.refresh()
            apply.assert_called_once()
            window.set_look(light)
            assert LIGHT_PALETTE.text in popover.styleSheet()
            window.set_look(dark)
            assert apply.call_count == 3
            assert apply.call_args_list[0].args[0] is apply.call_args_list[2].args[0]

            # A direct show (as in set-up) also catches a scale-only change.
            popover.hide()
            style.use_text_scale(1.0)
            popover.refresh()
            assert apply.call_count == 3
            popover.show()
            assert apply.call_count == 4
            assert "font-size: 27px" not in popover.styleSheet()
            popover.hide()
            window.set_look(light)
            popover.refresh()
            window.set_look(dark)
            popover.show()
            assert apply.call_count == 4
    finally:
        style.use_text_scale(scale)
        window.close()
