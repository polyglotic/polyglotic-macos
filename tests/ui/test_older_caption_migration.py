"""807: existing learners follow the lighter Older captions default unless
chosen - in the file, where an old app reads it. The Lab's values went in
0.2.0 (2405): the look is the fixed default, and the file keeps each key."""

import pytest
from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.main import caption_look
from polyglotic_desktop.ui.settings import Settings
from polyglotic_desktop.ui_next.views.arrivals import OLDER_ALPHA
from polyglotic_desktop.ui_next.views.contrast import _mix, contrast, contrast_alpha
from polyglotic_desktop.ui_next.views.lab import by_place, ink_between


def loaded(stored: dict[str, object]):
    return Settings(MemorySettingsStore(stored)).value


def test_an_untouched_0_1_10_profile_gets_the_lighter_default() -> None:
    value = loaded({"caption_lab": {}, "changed": []})
    assert not hasattr(value, "caption_lab")
    assert caption_look(value) == caption_look(loaded({}))
    assert OLDER_ALPHA == 0.85


@pytest.mark.parametrize(
    "chosen",
    [{"new_for": 7.0}, {"new_fade": "instant"}, {"older": 0.7}, {"older_steps": 2}],
)
def test_each_chosen_age_value_stays_in_the_file_and_changes_nothing(
    chosen: dict[str, object],
) -> None:
    value = loaded(
        {
            "caption_lab": chosen,
            "caption_lab_version": 7,
            "changed": [],
        }
    )
    assert not hasattr(value, "caption_lab")
    assert caption_look(value) == caption_look(loaded({}))


def test_a_chosen_old_ink_value_keeps_the_original_row_looking_the_same() -> None:
    store = MemorySettingsStore(
        {
            "caption_lab": {"older": 0.75, "future": {"kept": [1, 2]}},
            "changed": ["caption_lab"],
            "original_color": "#ffffff",
            "background_color": "#0a0c10",
        }
    )
    settings = Settings(store)
    assert not hasattr(settings.value, "caption_lab")
    without_lab = {
        key: value for key, value in store.values.items() if key != "caption_lab"
    }
    assert caption_look(settings.value) == caption_look(loaded(without_lab))
    settings.update(whole_system=True)
    assert store.values["caption_lab"] == {
        "older": 0.75,
        "future": {"kept": [1, 2]},
    }
    assert "caption_lab_version" not in store.values


def test_a_preset_carried_choice_is_migrated_as_the_flat_choice() -> None:
    """The presets went in 0.2.0 (DECISIONS #325): the flat choice is
    migrated; the preset's own copy is kept as filed, never read."""
    value = loaded(
        {
            "preset": "everyday",
            "preset_values": {"everyday": {"caption_lab": {"older": 0.75}}},
            "caption_lab": {"older": 0.75},
        }
    )
    assert not hasattr(value, "caption_lab")
    assert caption_look(value) == caption_look(loaded({}))  # kept for rollback (2405)


def test_over_five_captions_never_steps_below_the_85_percent_floor() -> None:
    panel, colour = "#0a0c10", "#ffffff"
    full = contrast(colour, panel)
    floor = contrast_alpha(colour, panel, OLDER_ALPHA)
    for place in range(5):
        alpha = ink_between(floor, by_place(place))
        retained = contrast(_mix(panel, colour, alpha), panel) / full
        assert retained >= 0.85
