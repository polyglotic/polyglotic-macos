"""Read-only adapter feeding ExposurePage and HomeExposureCard from LearningTools."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.shared import EntryId, WordStatus
from polyglotic_desktop.ports.learning import StoredCoverage, StoredListening
from polyglotic_desktop.ui_next.views.exposure import (
    GRADUATE_THRESHOLD,
    ExposureHighlightItem,
    ExposureRange,
    ExposureView,
    ExposureWordInput,
    HomeExposurePulse,
    build_exposure_view,
    build_home_exposure_pulse,
    retarget_exposure_span,
)
from polyglotic_desktop.ui_next.views.exposure_aggregate import build_all_languages_view
from polyglotic_desktop.ui_next.views.words import WordsLearner

_DESCRIBE_LIMIT = 8


@dataclass(frozen=True)
class LearnerExposureSnapshot:
    """Cached per-learner exposure inputs and base view for fast range toggles."""

    today: date
    listening: tuple[StoredListening, ...]
    coverage: tuple[StoredCoverage, ...]
    base_view: ExposureView

    def for_span(self, span: ExposureRange) -> ExposureView:
        return retarget_exposure_span(
            self.base_view,
            span=span,
            listening=self.listening,
            coverage=self.coverage,
        )


def _daily_listening(learner: WordsLearner) -> list[StoredListening]:
    return [
        StoredListening(day, category, seconds)
        for (day, category), seconds in learner.vocabulary._listening.items()
    ]


def _daily_coverage(learner: WordsLearner) -> list[StoredCoverage]:
    return [
        StoredCoverage(day, cov.known, cov.deck, cov.new)
        for day, cov in learner.vocabulary._coverage.items()
    ]


def _today_counts(learner: WordsLearner, today: date) -> dict[str, int]:
    return dict(learner.vocabulary._store.daily_exposures(today))


def _exposure_words(
    learner: WordsLearner,
    today: date,
    *,
    with_today_counts: bool,
) -> list[ExposureWordInput]:
    vocab = learner.vocabulary
    today_map = _today_counts(learner, today) if with_today_counts else {}
    saved_ids = vocab._saved
    statuses = vocab._statuses
    facts_cache = vocab._looked_up
    scheme = vocab.scheme
    items: list[ExposureWordInput] = []
    for entry_id, count in vocab._exposures.items():
        if count.heard <= 0:
            continue
        record = statuses.get(entry_id)
        facts = facts_cache.get((entry_id, scheme))
        if record is not None:
            status = record.status
        elif facts is not None:
            status = vocab.knowledge.status(facts)
        else:
            status = WordStatus.NEW
        items.append(
            ExposureWordInput(
                entry_id=str(entry_id),
                headword=str(entry_id),
                meaning="",
                heard=count.heard,
                first_heard=count.first_heard,
                last_heard=count.last_heard,
                today_count=today_map.get(str(entry_id), 0),
                status=status,
                frequency_rank=facts.frequency_rank if facts is not None else None,
                saved=entry_id in saved_ids,
            )
        )
    return items


def _resolve_cold_known_ids(
    learner: WordsLearner,
    words: Sequence[ExposureWordInput],
    limit: int,
) -> set[str]:
    """Check uncached high-frequency graduate candidates against WordKnowledge.

    When ``_looked_up`` is cold (e.g. before read-ahead finishes), common words
    already estimated known by level would otherwise appear in 'Ready to
    graduate?' and ignore clicks on 'Mark known'.
    """
    vocab = learner.vocabulary
    statuses = vocab._statuses
    facts_cache = vocab._looked_up
    scheme = vocab.scheme
    candidates = [
        w
        for w in words
        if w.heard >= GRADUATE_THRESHOLD
        and w.status not in (WordStatus.KNOWN, WordStatus.IGNORED)
    ]
    candidates.sort(
        key=lambda w: (
            -w.heard,
            w.frequency_rank if w.frequency_rank is not None else 1_000_000_000,
            w.headword,
            w.entry_id,
        )
    )
    resolved_known: set[str] = set()
    kept = 0
    for word in candidates:
        if kept >= limit:
            break
        eid = EntryId(word.entry_id)
        if (
            eid not in statuses
            and (eid, scheme) not in facts_cache
            and vocab.status_of_entry(eid).status
            in (WordStatus.KNOWN, WordStatus.IGNORED)
        ):
            resolved_known.add(word.entry_id)
            continue
        kept += 1
    return resolved_known


def _describe_items(
    learner: WordsLearner,
    items: tuple[ExposureHighlightItem, ...],
    cache: dict[str, tuple[str, str]],
) -> tuple[ExposureHighlightItem, ...]:
    described_items: list[ExposureHighlightItem] = []
    for item in items:
        if item.entry_id not in cache:
            entry = learner.describe(EntryId(item.entry_id))
            cache[item.entry_id] = (
                (entry.headword, entry.meaning)
                if entry is not None
                else (item.headword, item.meaning)
            )
        headword, meaning = cache[item.entry_id]
        described_items.append(
            replace(item, headword=headword, meaning=meaning, language=learner.language)
        )
    return tuple(described_items)


def snapshot_for_view(
    learner: WordsLearner, view: ExposureView
) -> LearnerExposureSnapshot:
    """Wrap an already-built ExposureView with listening/coverage rows for range toggles."""
    return LearnerExposureSnapshot(
        today=view.today,
        listening=tuple(_daily_listening(learner)),
        coverage=tuple(_daily_coverage(learner)),
        base_view=view,
    )


def build_learner_exposure_snapshot(
    learner: WordsLearner,
    *,
    span: ExposureRange = ExposureRange.MONTH,
    recent_topics: Sequence[str] = (),
) -> LearnerExposureSnapshot:
    """Build a reusable snapshot so switching ranges never rescans all exposures."""
    today = learner.vocabulary._clock().date()
    listening = tuple(_daily_listening(learner))
    coverage = tuple(_daily_coverage(learner))
    words = _exposure_words(learner, today, with_today_counts=True)
    if cold_known := _resolve_cold_known_ids(learner, words, _DESCRIBE_LIMIT):
        words = [
            replace(w, status=WordStatus.KNOWN) if w.entry_id in cold_known else w
            for w in words
        ]
    view = build_exposure_view(
        learner.language,
        today,
        span=span,
        listening=listening,
        coverage=coverage,
        words=words,
        recent_topics=recent_topics,
        highlight_limit=_DESCRIBE_LIMIT,
    )
    cache: dict[str, tuple[str, str]] = {}
    highlights = view.highlights
    enriched = replace(
        highlights,
        first_time=_describe_items(learner, highlights.first_time, cache),
        rising=_describe_items(learner, highlights.rising, cache),
        ready_to_graduate=_describe_items(learner, highlights.ready_to_graduate, cache),
    )
    return LearnerExposureSnapshot(
        today=today,
        listening=listening,
        coverage=coverage,
        base_view=replace(view, highlights=enriched),
    )


def build_learner_exposure_view(
    learner: WordsLearner,
    *,
    span: ExposureRange = ExposureRange.MONTH,
    recent_topics: Sequence[str] = (),
) -> ExposureView:
    """Aggregate a learner's local ExposureView, describing only displayed rows."""
    return build_learner_exposure_snapshot(
        learner, span=span, recent_topics=recent_topics
    ).base_view


def build_all_learners_exposure_view(
    learners: Sequence[WordsLearner],
    *,
    span: ExposureRange = ExposureRange.MONTH,
    recent_topics: Sequence[str] = (),
) -> ExposureView:
    """Aggregate ExposureViews across all open learners for 'All languages' mode."""
    if not learners:
        return build_all_languages_view((), date.today(), span=span)
    today = max(learner.vocabulary._clock().date() for learner in learners)
    views = [
        build_exposure_view(
            learner.language,
            today,
            span=span,
            listening=_daily_listening(learner),
            coverage=_daily_coverage(learner),
            words=_exposure_words(learner, today, with_today_counts=False),
        )
        for learner in learners
    ]
    return build_all_languages_view(
        views, today, span=span, recent_topics=recent_topics
    )


def build_learner_home_pulse(learner: WordsLearner) -> HomeExposurePulse:
    """Aggregate a compact 7-day HomeExposurePulse with no dictionary lookups."""
    today = learner.vocabulary._clock().date()
    week_start = today - timedelta(days=6)
    words = [
        ExposureWordInput(
            entry_id=str(entry_id),
            headword="",
            heard=count.heard,
            first_heard=count.first_heard,
        )
        for entry_id, count in learner.vocabulary._exposures.items()
        if count.heard > 0
        and count.first_heard is not None
        and count.first_heard >= week_start
    ]
    return build_home_exposure_pulse(
        learner.language,
        today,
        listening=_daily_listening(learner),
        coverage=_daily_coverage(learner),
        words=words,
    )


def save_exposure_word(learner: WordsLearner, entry_id: str) -> bool:
    """Save a highlighted exposure word to the learner's vocabulary if unsaved."""
    eid = EntryId(entry_id)
    vocab = learner.vocabulary
    if vocab.saved_word(eid) is not None:
        return False
    described = learner.describe(eid)
    if described is None:
        return False
    vocab.save(
        eid,
        described.headword,
        described.traditional,
        described.reading,
        described.meaning,
        LookupContext(described.headword),
    )
    return True


def mark_exposure_word_known(learner: WordsLearner, entry_id: str) -> bool:
    """Mark a highlighted exposure word as known."""
    eid = EntryId(entry_id)
    vocab = learner.vocabulary
    explicit = vocab._statuses.get(eid)
    if explicit is not None and explicit.status is WordStatus.KNOWN:
        return False
    vocab.set_status(eid, WordStatus.KNOWN)
    return True
