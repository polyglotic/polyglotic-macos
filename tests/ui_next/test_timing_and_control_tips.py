"""Every caption-window control whose name doesn't say enough explains
itself on hover, in plain words (the user's rehearsal feedback F22,
polyglotic-hq 249, 2026-11-08). The timings' own tips went with every
timing but Instant (polyglotic-hq DECISIONS #325)."""

from PySide6.QtWidgets import QApplication
from tests.ui_next.test_caption_window import window_of


def test_the_windows_controls_say_what_they_do(qapp: QApplication) -> None:
    window = window_of(qapp)
    try:
        for name in ("settings", "all_settings", "transcript"):
            control = window.controls[name]
            assert control.toolTip() and control.toolTip() != control.text(), name
        assert window.pill.toolTip()
        window.hovered = True
        window._show_band(True)
        window.toggle_settings()
        popover = window.popover
        assert popover is not None
        assert popover.translation_match.toolTip()
        popover.close()
        window.toggle_languages()
        assert window.languages is not None
        assert window.languages.language.toolTip()
        window.languages.close()
    finally:
        window.close()
