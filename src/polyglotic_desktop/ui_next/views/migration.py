"""Migrate shared overlay settings to per-source caption windows.

Without a `caption_windows` mapping, seed the selected sources from the
shared settings. `CaptionWindows` saves migrated windows immediately,
leaving unrelated keys intact. Once stored, each window inherits missing
choices from the last window, which falls back to the shared settings.
"""

from collections.abc import Mapping
from dataclasses import replace

from polyglotic_desktop.ui_next.views.caption_window import (
    SPOKEN_LANGUAGES,
    STORED_KEY,
    StoredWindows,
    WindowChoices,
    rect_from,
    text_size,
)
from polyglotic_desktop.ui_next.views.placement import Preset

SYSTEM = "system"
"""Window key for all system audio."""


def stored_windows(stored: Mapping[str, object]) -> StoredWindows:
    own = stored.get(STORED_KEY)
    if isinstance(own, Mapping):
        return StoredWindows.from_stored(own, todays_values(stored))
    return moved_over(stored)


def moved_over(stored: Mapping[str, object]) -> StoredWindows:
    """Only the first source inherits custom geometry to avoid overlap.
    Keep the shared choices for sources first opened during migration."""
    today = todays_values(stored)
    by_key = {}
    for index, key in enumerate(todays_sources(stored)):
        by_key[key] = today if index == 0 else at_default_slot(today)
    # A migrated source already has choices, so skip language setup.
    windows = StoredWindows(by_key, today, first_use=True, set_up=bool(by_key))
    if text_size(stored.get("text_scale")) is not None:
        windows.migrate_language_sizes()
    return windows


def todays_values(stored: Mapping[str, object]) -> WindowChoices:
    """Overlay geometry was keyed by language. Use the first target's
    rectangle for custom placement, falling back to bottom centre.
    The old width slider has no equivalent on resizable windows."""
    base = WindowChoices()
    targets = stored.get("targets")
    if isinstance(targets, list) and targets and isinstance(targets[0], str):
        base = replace(base, translate_into=targets[0])
    size = text_size(stored.get("text_scale"))
    if size is not None:
        base = replace(base, text_size=size, translation_size=size)
    opacity = stored.get("opacity")
    if (
        isinstance(opacity, int | float)
        and not isinstance(opacity, bool)
        and 0 <= opacity <= 1
    ):
        base = replace(base, opacity=round(float(opacity), 2))
    if isinstance(stored.get("caption_mic"), bool):
        base = replace(base, show_mic=bool(stored["caption_mic"]))
    if stored.get("spoken_language") in SPOKEN_LANGUAGES:  # None: Detect
        base = replace(base, spoken_language=str(stored["spoken_language"]))
    position = stored.get("overlay_position")
    if position in {p.value for p in Preset}:
        base = replace(base, preset=Preset(str(position)))
    if base.preset is Preset.CUSTOM:
        places = stored.get("overlay_geometry")
        place = None
        if isinstance(places, Mapping) and base.translate_into:
            place = rect_from(places.get(base.translate_into))
        base = (
            replace(base, geometry=place)
            if place
            else replace(base, preset=Preset.BOTTOM_CENTRE)
        )
    return base


def todays_sources(stored: Mapping[str, object]) -> list[str]:
    """Since 0.1.8, `changed` distinguishes an explicit whole-system choice
    from the default written before a new learner opens any window.
    Treating the default as a migrated source would skip language setup."""
    changed = stored.get("changed")
    chosen = not isinstance(changed, list) or "whole_system" in changed
    if stored.get("whole_system") is True and chosen:
        return [SYSTEM]
    apps = stored.get("apps")
    if not isinstance(apps, list):
        return []
    return list(dict.fromkeys(a for a in apps if isinstance(a, str) and a))


def at_default_slot(choices: WindowChoices) -> WindowChoices:
    preset = Preset.BOTTOM_CENTRE if choices.preset is Preset.CUSTOM else choices.preset
    return replace(choices, preset=preset, geometry=None)
