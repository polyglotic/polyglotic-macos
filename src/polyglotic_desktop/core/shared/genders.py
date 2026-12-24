"""Language-aware grammatical gender formatting for dictionary UI and Anki.

Keeps display rules pure and deterministic: uses unambiguous articles
for languages where articles mark gender cleanly (definite articles for
``de``, ``es``, ``fr``, ``pt``, ``nl``; indefinite ``en``/``ett`` for ``sv``),
and short grammatical labels (``m.``, ``f.``, ``n.``, ``c.``, ``pl.``) where
articles vary by sound or are absent (``it``, Slavic, ``hi``, ``ar``, ``el``,
``ro``, ``mk``).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from polyglotic_desktop.ports.dictionary import Gender


@dataclass(frozen=True)
class GenderBadge:
    """One individual grammatical gender pill to display."""

    gender: Gender
    label: str
    plural: bool = False


_ORDER: tuple[Gender, ...] = (
    Gender.MASCULINE,
    Gender.FEMININE,
    Gender.NEUTER,
    Gender.COMMON,
    Gender.PLURAL_ONLY,
)

_ABBR: dict[Gender, str] = {
    Gender.MASCULINE: "m.",
    Gender.FEMININE: "f.",
    Gender.NEUTER: "n.",
    Gender.COMMON: "c.",
    Gender.PLURAL_ONLY: "pl.",
}

_SINGULAR_ARTICLES: dict[str, dict[Gender, str]] = {
    "de": {
        Gender.MASCULINE: "der",
        Gender.FEMININE: "die",
        Gender.NEUTER: "das",
    },
    "es": {Gender.MASCULINE: "el", Gender.FEMININE: "la"},
    "fr": {Gender.MASCULINE: "le", Gender.FEMININE: "la"},
    "pt": {Gender.MASCULINE: "o", Gender.FEMININE: "a"},
    "nl": {
        Gender.COMMON: "de",
        Gender.MASCULINE: "de",
        Gender.FEMININE: "de",
        Gender.NEUTER: "het",
    },
    "sv": {
        Gender.COMMON: "en",
        Gender.MASCULINE: "en",
        Gender.FEMININE: "en",
        Gender.NEUTER: "ett",
    },
}

_PLURAL_ARTICLES: dict[str, dict[Gender, str]] = {
    "es": {Gender.MASCULINE: "los", Gender.FEMININE: "las"},
    "pt": {Gender.MASCULINE: "os", Gender.FEMININE: "as"},
}

_LANGUAGE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("wiktde:", "de"),
    ("wiktes:", "es"),
    ("wiktfr:", "fr"),
    ("wiktpt:", "pt"),
    ("wiktit:", "it"),
    ("wiktnl:", "nl"),
    ("wiktsv:", "sv"),
    ("wiktpl:", "pl"),
    ("wikthi:", "hi"),
    ("wiktar:", "ar"),
    ("wiktru:", "ru"),
    ("wiktel:", "el"),
    ("wiktcs:", "cs"),
    ("wiktuk:", "uk"),
    ("wiktro:", "ro"),
    ("wiktmk:", "mk"),
)


def base_language(language: str | None) -> str:
    """Return the normalized base ISO language code, e.g. ``'de-DE' -> 'de'``."""
    return (language or "").replace("_", "-").split("-", 1)[0].strip().lower()


def language_from_entry_id(entry_id: str) -> str:
    """Infer a gendered pack's base language from its ``EntryId`` prefix."""
    for prefix, language in _LANGUAGE_PREFIXES:
        if entry_id.startswith(prefix):
            return language
    return ""


def normalize_genders(genders: Sequence[Gender]) -> tuple[Gender, ...]:
    """Deduplicate and sort ``genders`` into canonical display order."""
    if not genders:
        return ()
    present = set(genders)
    return tuple(gender for gender in _ORDER if gender in present)


def definite_article(language: str | None, genders: Sequence[Gender]) -> str:
    """Return the unambiguous definite article(s) for ``(language, genders)``."""
    ordered = normalize_genders(genders)
    if not ordered:
        return ""
    lang = base_language(language)
    if Gender.PLURAL_ONLY in ordered:
        if lang in {"de", "nl"}:
            return "die" if lang == "de" else "de"
        if lang == "fr":
            return "les"
        plural_map = _PLURAL_ARTICLES.get(lang)
        if not plural_map:
            return ""
        parts = dict.fromkeys(plural_map[g] for g in ordered if g in plural_map)
        return "/".join(parts)
    singular_map = _SINGULAR_ARTICLES.get(lang)
    if not singular_map:
        return ""
    parts = dict.fromkeys(singular_map[g] for g in ordered if g in singular_map)
    return "/".join(parts)


def gender_abbr(genders: Sequence[Gender]) -> str:
    """Compact grammatical abbreviation (``m.``, ``f.``, ``m./n.``, ``f. pl.``, ``pl.``)."""
    ordered = normalize_genders(genders)
    if not ordered:
        return ""
    base = "/".join(_ABBR[g] for g in ordered if g is not Gender.PLURAL_ONLY)
    if Gender.PLURAL_ONLY in ordered:
        return f"{base} pl." if base else "pl."
    return base


def gender_tag(language: str | None, genders: Sequence[Gender]) -> str:
    """Human-friendly compact badge/label for ``(language, genders)``."""
    ordered = normalize_genders(genders)
    if not ordered:
        return ""
    article = definite_article(language, ordered)
    if not article:
        return gender_abbr(ordered)
    if Gender.PLURAL_ONLY in ordered:
        has_base = any(g is not Gender.PLURAL_ONLY for g in ordered)
        suffix = gender_abbr(ordered) if has_base else "pl."
        return f"{article} ({suffix})"
    return article


def gender_badges(
    language: str | None, genders: Sequence[Gender]
) -> tuple[GenderBadge, ...]:
    """Return separate deduplicated gender badges in canonical display order."""
    ordered = normalize_genders(genders)
    if not ordered:
        return ()
    lang = base_language(language)
    is_plural = Gender.PLURAL_ONLY in ordered
    base_genders = tuple(g for g in ordered if g is not Gender.PLURAL_ONLY)
    if is_plural:
        if not base_genders:
            if lang == "de":
                return (GenderBadge(Gender.PLURAL_ONLY, "die (pl.)", plural=True),)
            if lang == "nl":
                return (GenderBadge(Gender.PLURAL_ONLY, "de (pl.)", plural=True),)
            if lang == "fr":
                return (GenderBadge(Gender.PLURAL_ONLY, "les (pl.)", plural=True),)
            return (GenderBadge(Gender.PLURAL_ONLY, "pl.", plural=True),)
        plural_map = _PLURAL_ARTICLES.get(lang)
        if plural_map:
            badges: list[GenderBadge] = []
            seen: set[str] = set()
            for gender in base_genders:
                label = plural_map.get(gender) or f"{_ABBR[gender]} pl."
                if label not in seen:
                    seen.add(label)
                    badges.append(GenderBadge(gender, label, plural=True))
            return tuple(badges)
        if lang in {"de", "nl", "fr"}:
            article = "die" if lang == "de" else "de" if lang == "nl" else "les"
            return tuple(
                GenderBadge(gender, f"{article} ({_ABBR[gender]} pl.)", plural=True)
                for gender in base_genders
            )
        return tuple(
            GenderBadge(gender, f"{_ABBR[gender]} pl.", plural=True)
            for gender in base_genders
        )
    singular_map = _SINGULAR_ARTICLES.get(lang)
    if not singular_map:
        return tuple(GenderBadge(gender, _ABBR[gender]) for gender in base_genders)
    chosen: dict[str, GenderBadge] = {}
    for gender in base_genders:
        label = singular_map.get(gender) or _ABBR[gender]
        existing = chosen.get(label)
        if existing is None or gender is Gender.COMMON:
            chosen[label] = GenderBadge(gender, label)
    return tuple(chosen.values())


def with_article(language: str | None, headword: str, genders: Sequence[Gender]) -> str:
    """Prefix ``headword`` with its definite article when available."""
    if not genders or not headword:
        return headword
    article = definite_article(language, genders)
    return f"{article} {headword}" if article else headword
