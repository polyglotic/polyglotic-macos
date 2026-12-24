"""Pure-Python view models for Collections cards and detail header chips."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from polyglotic_desktop.core.collections.models import (
    Collection,
    CollectionItem,
    CollectionKind,
)

ALL_SAVED_ID = "smart:all-saved"
SummaryKind = Literal["all_saved", "language", "custom"]
_KIND_INDEX = {
    CollectionKind.WORD: 0,
    CollectionKind.SENTENCE: 1,
    CollectionKind.TRANSCRIPT: 2,
}


@dataclass(frozen=True, slots=True)
class LanguageCounts:
    """Per-language item breakdown used for Collection Detail header chips."""

    language: str
    words: int
    sentences: int
    transcripts: int

    @property
    def total(self) -> int:
        return self.words + self.sentences + self.transcripts


@dataclass(frozen=True, slots=True)
class CollectionSummary:
    """Immutable card/header summary for a smart or custom collection."""

    id: str
    name: str
    kind: SummaryKind
    words: int
    sentences: int
    transcripts: int
    languages: tuple[LanguageCounts, ...]
    language: str | None = None
    is_quick_save_default: bool = False

    @property
    def total(self) -> int:
        return self.words + self.sentences + self.transcripts


def collection_breakdown(
    items: Sequence[CollectionItem],
) -> tuple[int, int, int, tuple[LanguageCounts, ...]]:
    """Aggregate word, sentence, transcript, and per-language counts.

    Blank or whitespace-only language codes still count toward the collection
    totals, but are excluded from ``breakdown`` so no nameless language chip
    or smart language collection is ever created.
    """
    totals = [0, 0, 0]
    by_lang: dict[str, list[int]] = {}
    for item in items:
        idx = _KIND_INDEX.get(item.kind, 2)
        totals[idx] += 1
        if lang := item.language.strip():
            by_lang.setdefault(lang, [0, 0, 0])[idx] += 1
    breakdown = tuple(
        LanguageCounts(lang, *vals) for lang, vals in sorted(by_lang.items())
    )
    return totals[0], totals[1], totals[2], breakdown


def build_collection_summaries(
    collections: Sequence[Collection],
    items_by_collection: Mapping[str, Sequence[CollectionItem]],
    *,
    all_saved_items: Sequence[CollectionItem],
    all_saved_label: str = "All Saved",
    language_labels: Mapping[str, str] | None = None,
    quick_save_default: str | None = None,
) -> tuple[CollectionSummary, ...]:
    """Build ordered smart and custom collection summaries.

    Automatic per-language smart collections appear only when two or more
    distinct non-empty languages are present across ``all_saved_items`` so
    single-language learners do not see a duplicate of ``All Saved``.
    """
    words, sentences, transcripts, breakdown = collection_breakdown(all_saved_items)
    summaries: list[CollectionSummary] = [
        CollectionSummary(
            id=ALL_SAVED_ID,
            name=all_saved_label,
            kind="all_saved",
            words=words,
            sentences=sentences,
            transcripts=transcripts,
            languages=breakdown,
        )
    ]
    if len(breakdown) >= 2:
        labels = language_labels or {}
        for lang in breakdown:
            summaries.append(
                CollectionSummary(
                    id=f"smart:lang:{lang.language}",
                    name=labels.get(lang.language, lang.language),
                    kind="language",
                    words=lang.words,
                    sentences=lang.sentences,
                    transcripts=lang.transcripts,
                    languages=(lang,),
                    language=lang.language,
                )
            )
    for collection in collections:
        c_items = items_by_collection.get(collection.id, ())
        c_words, c_sentences, c_transcripts, c_langs = collection_breakdown(c_items)
        summaries.append(
            CollectionSummary(
                id=collection.id,
                name=collection.name,
                kind="custom",
                words=c_words,
                sentences=c_sentences,
                transcripts=c_transcripts,
                languages=c_langs,
                is_quick_save_default=collection.id == quick_save_default,
            )
        )
    return tuple(summaries)


def filter_collection_summaries(
    summaries: Sequence[CollectionSummary],
    query: str,
    *,
    language_labels: Mapping[str, str] | None = None,
) -> tuple[CollectionSummary, ...]:
    """Filter collection summaries case-insensitively by name or language."""
    needle = query.strip().casefold()
    if not needle:
        return tuple(summaries)
    labels = language_labels or {}
    matched: list[CollectionSummary] = []
    for summary in summaries:
        haystack = [summary.name.casefold()]
        if summary.kind != "all_saved":
            codes = [lang.language for lang in summary.languages]
            if summary.language:
                codes.append(summary.language)
            for code in codes:
                haystack.append(code.casefold())
                if (label := labels.get(code)) is not None:
                    haystack.append(label.casefold())
        if any(needle in part for part in haystack):
            matched.append(summary)
    return tuple(matched)


def index_collection_items(
    summaries: Sequence[CollectionSummary],
    items_by_collection: Mapping[str, Sequence[CollectionItem]],
    all_saved_items: Sequence[CollectionItem],
) -> dict[str, tuple[CollectionItem, ...]]:
    """Build the lookup table mapping each smart and custom summary ID to its items."""
    all_saved = tuple(all_saved_items)
    indexed: dict[str, tuple[CollectionItem, ...]] = {
        ALL_SAVED_ID: all_saved,
        **{cid: tuple(items) for cid, items in items_by_collection.items()},
    }
    for summary in summaries:
        if summary.kind == "language" and summary.language is not None:
            indexed[summary.id] = tuple(
                item for item in all_saved if item.language.strip() == summary.language
            )
    return indexed
