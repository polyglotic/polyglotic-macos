"""Check the English source text used for translated settings."""

import pytest
from tools.i18n import extract


@pytest.fixture(scope="module")
def catalog() -> extract.Found:
    """All six checks inspect the same checkout. Parse it just once."""
    return extract.read()


def _sources(catalog: extract.Found, context: str | None = None) -> list[str]:
    return [
        m.source for m in catalog.messages if context is None or m.context == context
    ]


def test_no_string_names_a_retired_timing(catalog: extract.Found) -> None:
    """Quick preview went in decision 0246; the contrast slider and the
    Lab still compared captions with "Quick preview's line"."""
    assert [s for s in _sources(catalog) if "Quick preview" in s] == []


def test_a_windows_own_speech_has_one_name(catalog: extract.Found) -> None:
    """Give the same microphone setting one name across the menu and popover."""
    assert [s for s in _sources(catalog) if s.startswith("Caption what I say")] == []
    window = _sources(catalog, "CaptionWindow")
    assert "Show my speech here" in window
    assert "Show my speech here: on" in window
    assert "Show my speech here" in _sources(catalog, "SettingsPopover")


def test_the_retired_settings_lab_has_no_strings(catalog: extract.Found) -> None:
    assert _sources(catalog, "Lab") == []


def test_the_lab_names_the_default_not_as_now(catalog: extract.Found) -> None:
    """Name the saved default in the normal caption-language setup."""
    setup = _sources(catalog, "CaptionSetUp")
    window = _sources(catalog, "CaptionWindow")
    assert [s for s in setup + window if "as now" in s.lower()] == []
    assert "Use as my default" in setup
    assert any("Use as my default" in source for source in window)


def test_colours_are_not_a_preset(catalog: extract.Found) -> None:
    """Look's row of matched colours went with the Look editors (decision
    0306), and the presets - Everyday, Conversation... - in 0.2.0."""
    assert "Preset" not in _sources(catalog, "Panels")


RETIRED_NAMES = frozenset(
    {
        "Whole captions",
        "Steady",
        "Calm",
        "Subtitle blocks",
        "What you read first",
        "Words ahead",
        "Next preset",
        "Customise presets…",
        "Save as new preset…",
        "Presets",
    }
)
"""Preset and timing names that must no longer appear in the interface."""


def test_no_string_names_a_retired_preset_or_timing(catalog: extract.Found) -> None:
    assert sorted(set(_sources(catalog)) & RETIRED_NAMES) == []
