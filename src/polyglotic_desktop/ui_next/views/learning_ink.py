"""Resolve a visible line once, using each learned row's own vocabulary."""

from polyglotic_desktop.core.learning.saved_words import SavedSpan
from polyglotic_desktop.core.listening.display import LIVE_TRAIL, RowKind
from polyglotic_desktop.core.shared import EntryId, WordInLine
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.lookup import Learner
from polyglotic_desktop.ui_next.views.surface_display import (
    LineDisplay,
    RowEvidence,
    SurfaceDisplay,
)


def _said(line: Line, index: int) -> list[tuple[int, int, str]]:
    """What the line's translation says for each linked word of its row
    `index` (an original's): the word's span and the words of its link in
    the translation rows - a word written there by its sound is a name."""
    row = line.rows[index]
    if row.kind is not RowKind.ORIGINAL or not row.links:
        return []
    meant: dict[int, list[str]] = {}
    for other in line.rows:
        if other.kind is RowKind.TRANSLATION and other.clause == row.clause:
            for linked in other.links:
                meant.setdefault(linked.link, []).append(
                    other.text[linked.start : linked.end]
                )
    return [
        (linked.start, linked.end, " ".join(meant[linked.link]))
        for linked in row.links
        if linked.link in meant
    ]


def resolve_row(
    line: Line, index: int, ours: Learner, text: str, entries: set[EntryId]
) -> tuple[list[WordInLine], list[SavedSpan]]:
    """Share the context and the invalidation index with inherited saved marks."""
    words = ours.words_in(text, said=_said(line, index))
    saved = ours.vocabulary.saved_word_matcher.spans(text, words)
    entries.update(word.entry.entry_id for word in words)
    entries.update(span.entry_id for span in saved)
    return words, saved


def project_ink(
    line: Line, display: SurfaceDisplay, learner: Learner | None
) -> tuple[LineDisplay, frozenset[EntryId]]:
    """Project an explicit viewer choice, including rows without any pairs."""
    if learner is None or not learner.ready:
        return display.project(line.rows), frozenset()

    entries: set[EntryId] = set()
    evidence: list[RowEvidence | None] = []
    for index, row in enumerate(line.rows):
        ours = learner.of(row.language)
        text = row.text.removesuffix(LIVE_TRAIL)
        if not text or not ours.learns(row.language):
            evidence.append(None)
            continue
        words, saved = resolve_row(line, index, ours, text, entries)
        evidence.append(
            RowEvidence(
                model=ours.knowledge_of(row.language),
                words=tuple(words),
                saved=tuple(saved),
            )
        )
    return display.project(line.rows, evidence), frozenset(entries)
