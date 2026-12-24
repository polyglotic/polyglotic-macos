"""Pure-Python tests for History collection membership helpers."""

from __future__ import annotations

from polyglotic_desktop.ui_next.views.history_tiles import collected_names_for


def test_collected_names_for_returns_empty_when_uncollected() -> None:
    assert collected_names_for(("s1", "s2"), {}) == ()
    assert collected_names_for(("s1",), {"other": ("Arcane",)}) == ()
    assert collected_names_for((), {"s1": ("Arcane",)}) == ()


def test_collected_names_for_deduplicates_and_preserves_order() -> None:
    mapping = {
        "s1": ("Business Mandarin", "Arcane S2", "  "),
        "s2": ("Arcane S2", "Podcast Ep 4", ""),
        "s3": ("Business Mandarin",),
    }
    assert collected_names_for(("s1", "s2", "s3"), mapping) == (
        "Business Mandarin",
        "Arcane S2",
        "Podcast Ep 4",
    )


def test_collected_names_for_strips_surrounding_whitespace() -> None:
    mapping = {
        "s1": ("  Travel  ", "Travel"),
    }
    assert collected_names_for(("s1",), mapping) == ("Travel",)
