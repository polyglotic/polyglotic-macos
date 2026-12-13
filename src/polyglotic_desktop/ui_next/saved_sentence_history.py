"""Resolve saved sentence occurrences against the local session index."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence

from polyglotic_desktop.core.learning.sentences import SavedSentence, SentenceId
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.ports.history import SessionIndex, SessionLine

type ArchiveOccurrence = tuple[str | None, int | None]


def collect_sentences(
    vocabs: Sequence[tuple[str, Vocabulary]],
    query: str,
    word: EntryId | None,
    *,
    searching: bool,
    oldest_first: bool,
    opened_word: EntryId | None,
) -> tuple[list[SavedSentence], dict[SentenceId, tuple[str, Vocabulary]]]:
    """Gather matching saved sentences across open languages and track each owner."""
    owners: dict[SentenceId, tuple[str, Vocabulary]] = {}
    if searching:
        pairs = [
            (match.sentence, lang, v)
            for lang, v in vocabs
            for match in v.find_sentences(query, word)
        ]
    else:
        pairs = [(s, lang, v) for lang, v in vocabs for s in v.sentences]
        pairs.sort(key=lambda p: p[0].saved_at, reverse=True)
    for s, lang, v in pairs:
        owners[s.id] = (lang, v)
    found = [s for s, _, _ in pairs]
    if oldest_first:
        found.reverse()
    if opened_word is not None and word == opened_word:
        saved_word = next(
            (sw for _, v in vocabs if (sw := v.saved_word(opened_word)) is not None),
            None,
        )
        source = saved_word.source_sentence.strip() if saved_word else ""
        if source:
            first = [s for s in found if s.original.strip() == source]
            if first:
                found = [*first, *(s for s in found if s.original.strip() != source)]
    return found, owners


def kept_transcript_line(
    history: SessionIndex | None, sentence: SavedSentence
) -> SessionLine | None:
    """Return the sentence's whole transcript line if History still keeps it."""
    session, number = sentence.session_id, sentence.line_number
    if history is None or session is None or number is None:
        return None
    try:
        found = history.open_at(session, number, limit=1)
    except RuntimeError:
        return None
    if not found or found[0].number != number:
        return None
    line = found[0]
    return line if line.original.strip() == sentence.heard_original.strip() else None


def spoken_at_occurrences(
    history: SessionIndex | None,
    sentences: Iterable[SavedSentence],
    *,
    page_size: int,
) -> dict[ArchiveOccurrence, str]:
    """Read exact archived lines, including lines without spoken language."""
    if history is None:
        return {}
    wanted: dict[str, set[int]] = {}
    for sentence in sentences:
        if sentence.session_id is not None and sentence.line_number is not None:
            wanted.setdefault(sentence.session_id, set()).add(sentence.line_number)
    spoken: dict[ArchiveOccurrence, str] = {}
    for session, numbers in wanted.items():
        ordered = sorted(numbers)
        at = 0
        while at < len(ordered):
            lines = history.lines_after(session, ordered[at] - 1, limit=page_size)
            if not lines:
                break
            for line in lines:
                if line.number in numbers:
                    spoken[session, line.number] = line.spoken_language.strip()
            at = bisect_right(ordered, lines[-1].number, lo=at)
    return spoken


def resolved_spoken(
    sentence: SavedSentence, archive_spoken: Mapping[ArchiveOccurrence, str]
) -> str:
    """Stored spoken_language first, then SessionIndex; '' when both are empty."""
    return sentence.spoken_language.strip() or archive_spoken.get(
        (sentence.session_id, sentence.line_number), ""
    )


def backfill_spoken_languages(
    vocabulary: Vocabulary,
    history: SessionIndex,
    sentences: Iterable[SavedSentence],
    *,
    page_size: int,
) -> int:
    """Persist the codes the index knows for this batch (DECISIONS #348)."""
    batch = list(sentences)
    known = spoken_at_occurrences(history, batch, page_size=page_size)
    updates = {
        s.id: code for s in batch if (code := known.get((s.session_id, s.line_number)))
    }
    return vocabulary.set_sentence_spoken_languages(updates) if updates else 0
