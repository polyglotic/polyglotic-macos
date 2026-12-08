""" "Fade after silence" is off for a learner who hasn't chosen (the user's
rehearsal feedback F15, polyglotic-hq 249, 2026-11-08); a learner who
chose a time keeps it."""

from polyglotic_desktop.main import caption_look
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook


def test_a_new_learner_s_captions_never_fade() -> None:
    assert AppSettings().fade_after is None
    assert CaptionLook().fade_after is None
    assert caption_look(AppSettings()).fade_after is None


def test_a_saved_choice_is_kept_and_the_window_never_fades() -> None:
    """Fade is an F row fixed at never (decision 0306): a saved time stays
    on disk, and the window reads the default."""
    for seconds in (5.0, 8.0, 30.0):
        stored = AppSettings(fade_after=seconds).to_stored()
        assert AppSettings.from_stored(stored).fade_after == seconds
        assert caption_look(AppSettings.from_stored(stored)).fade_after is None
    assert AppSettings.from_stored({"fade_after": None}).fade_after is None
