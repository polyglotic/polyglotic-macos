"""Read saved display settings, falling back to defaults for invalid values."""

from polyglotic_desktop.ui.settings import AppSettings


def test_display_settings_are_read_leniently() -> None:
    good = AppSettings.from_stored(
        {
            "caption_font": "Georgia",
            "original_color": "#cfe8ff",
            "translation_color": "#ffb347",
            "background_color": "#1b2a41",
            "overlay_position": "top_centre",
            "overlay_width": 0.8,
        }
    )
    assert (good.overlay_position, good.overlay_width) == ("top_centre", 0.8)
    bad = AppSettings.from_stored(
        {
            "caption_font": "",
            "original_color": "white",
            "overlay_position": "middle",
            "overlay_width": 3,
        }
    )
    assert (bad.overlay_position, bad.overlay_width) == ("bottom_centre", None)
    # Older versions saved dragged positions as window geometry.
    moved = AppSettings.from_stored({"overlay_geometry": {"en": [1, 2, 400, 200]}})
    assert moved.overlay_position == "custom"
