"""Pure-Python tests for individual grammatical gender badges."""

from __future__ import annotations

from polyglotic_desktop.core.shared.genders import GenderBadge, gender_badges
from polyglotic_desktop.ports.dictionary import Gender


def test_gender_badges_splits_article_languages_in_canonical_order() -> None:
    assert gender_badges("de", (Gender.NEUTER, Gender.MASCULINE, Gender.FEMININE)) == (
        GenderBadge(Gender.MASCULINE, "der"),
        GenderBadge(Gender.FEMININE, "die"),
        GenderBadge(Gender.NEUTER, "das"),
    )
    assert gender_badges("es", (Gender.FEMININE, Gender.MASCULINE)) == (
        GenderBadge(Gender.MASCULINE, "el"),
        GenderBadge(Gender.FEMININE, "la"),
    )
    assert gender_badges("fr-FR", (Gender.MASCULINE, Gender.FEMININE)) == (
        GenderBadge(Gender.MASCULINE, "le"),
        GenderBadge(Gender.FEMININE, "la"),
    )
    assert gender_badges("pt", (Gender.MASCULINE, Gender.FEMININE)) == (
        GenderBadge(Gender.MASCULINE, "o"),
        GenderBadge(Gender.FEMININE, "a"),
    )


def test_gender_badges_splits_abbreviation_languages() -> None:
    assert gender_badges("it", (Gender.NEUTER, Gender.FEMININE, Gender.MASCULINE)) == (
        GenderBadge(Gender.MASCULINE, "m."),
        GenderBadge(Gender.FEMININE, "f."),
        GenderBadge(Gender.NEUTER, "n."),
    )
    assert gender_badges("ru", (Gender.FEMININE, Gender.MASCULINE)) == (
        GenderBadge(Gender.MASCULINE, "m."),
        GenderBadge(Gender.FEMININE, "f."),
    )
    assert gender_badges("it", (Gender.FEMININE, Gender.PLURAL_ONLY)) == (
        GenderBadge(Gender.FEMININE, "f. pl.", plural=True),
    )


def test_gender_badges_handles_plural_and_common_deduplication() -> None:
    assert gender_badges("de", (Gender.PLURAL_ONLY,)) == (
        GenderBadge(Gender.PLURAL_ONLY, "die (pl.)", plural=True),
    )
    assert gender_badges("de", (Gender.MASCULINE, Gender.PLURAL_ONLY)) == (
        GenderBadge(Gender.MASCULINE, "die (m. pl.)", plural=True),
    )
    assert gender_badges(
        "es", (Gender.FEMININE, Gender.MASCULINE, Gender.PLURAL_ONLY)
    ) == (
        GenderBadge(Gender.MASCULINE, "los", plural=True),
        GenderBadge(Gender.FEMININE, "las", plural=True),
    )
    assert gender_badges("nl", (Gender.MASCULINE, Gender.COMMON)) == (
        GenderBadge(Gender.COMMON, "de"),
    )
    assert gender_badges("sv", (Gender.FEMININE, Gender.COMMON, Gender.NEUTER)) == (
        GenderBadge(Gender.COMMON, "en"),
        GenderBadge(Gender.NEUTER, "ett"),
    )
    assert gender_badges("de", ()) == ()
    assert gender_badges(None, ()) == ()
