"""Quiet theme words were retired from the caption strip (2521)."""

from polyglotic_desktop.ui_next.caption_window import CaptionWindow


def _theme_words_are_retired() -> None:
    assert (
        CaptionWindow.theme_words.__doc__
        == "No theme words: the Quiet selection was retired."
    )
