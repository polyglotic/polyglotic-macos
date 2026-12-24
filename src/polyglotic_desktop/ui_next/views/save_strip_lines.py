"""Plain-Python model for the Save Strip (no Qt).

Handles whole-sentence boundary growth across captions (end punctuation + tunable
pause gap), word-snapping start/end handle state,
1-caption context windows, difflib alignment of edited/added words onto
original word times, and exact save/adjust payload construction.

Holds caption text: never log it.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from polyglotic_desktop.core.learning.sentences import (
    SavedSentence,
    SentenceId,
    SentenceLink,
    SentencePart,
)
from polyglotic_desktop.core.listening.display import LIVE_TRAIL, RowKind
from polyglotic_desktop.core.listening.history import Caption, is_cjk, join_text
from polyglotic_desktop.core.shared.tunables import Applies, tunable
from polyglotic_desktop.ports.history import LineRef, SessionLine
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.sentences import line_sentence
from polyglotic_desktop.ui_next.views.transcript import TranscriptEdit

SENTENCE_PAUSE_GAP_MS = tunable(
    "save_strip.sentence_pause_gap",
    1200,
    "ms",
    (200, 5000),
    source="3055: pause gap separating sentences when captions have no end punctuation",
    applies=Applies.NEW_WINDOWS,
)
MAX_AUTO_SENTENCE_CAPTIONS = tunable(
    "save_strip.max_auto_captions",
    6,
    "captions",
    (1, 20),
    source="3055: bound auto-growth across unpunctuated captions with no pauses",
    applies=Applies.NEW_WINDOWS,
)

_SENTENCE_END = frozenset(".!?。！？…؟۔")
_CLOSING_WRAP = frozenset("\"')]}»”’）】」』›")
_WORD_RE = re.compile(r"\S+")
_CJK_TOKEN_RE = re.compile(
    r"[\u2e80-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]"
    r"|[\u3040-\u30ff]+|[^\s\u2e80-\u9fff\u3040-\u30ff]+"
)


@dataclass(frozen=True, slots=True)
class StripWord:
    """One word token inside the Save Strip's flattened timeline."""

    index: int
    line_index: int
    word_index: int
    line_id: str
    line_key: int
    text: str
    char_start: int
    char_end: int
    start_ms: int | None = None
    end_ms: int | None = None
    reading: str = ""
    color: str = ""


@dataclass(frozen=True, slots=True)
class StripLine:
    """One caption/transcript line represented inside the Save Strip."""

    line_index: int
    line_id: str
    line_key: int
    caption_id: str
    source_id: str
    speaker: str
    language: str
    translation: str
    translation_language: str
    heard_original: str
    original: str
    heard_translation: str = ""
    edited: bool = False
    start_ms: int | None = None
    end_ms: int | None = None
    started_at_ms: int | None = None
    words: tuple[StripWord, ...] = ()
    heard_words: tuple[tuple[str, int | None, int | None], ...] = ()
    links: tuple[SentenceLink, ...] = ()
    clause_spans: tuple[tuple[int, int], ...] = ()
    session_id: str | None = None
    line_number: int | None = None
    from_sentence_fallback: bool = False


@dataclass(frozen=True, slots=True)
class StripSavePayload:
    """Everything needed to persist a new or adjusted SavedSentence."""

    parts: tuple[SentencePart, ...]
    original: str
    translation: str
    language: str
    translation_language: str
    session_id: str | None
    line_number: int | None
    start_line_id: str
    start_word_index: int
    end_line_id: str
    end_word_index: int
    clip_start_ms: int | None
    clip_end_ms: int | None
    edited_text: str | None
    captions: tuple[tuple[str, str], ...]
    editing_sentence_id: SentenceId | None = None


def _ends_sentence(text: str) -> bool:
    stripped = text.rstrip()
    while stripped and stripped[-1] in _CLOSING_WRAP:
        stripped = stripped[:-1].rstrip()
    return bool(stripped) and stripped[-1] in _SENTENCE_END


def _norm_token(text: str) -> str:
    chars = [
        ch
        for ch in unicodedata.normalize("NFKC", text).casefold()
        if unicodedata.category(ch)[0] in "LMN"
    ]
    return "".join(chars) or text.strip().casefold()


def _tokenize_with_spans(text: str) -> list[tuple[str, int, int]]:
    """Split `text` into whole words (or CJK characters when unspaced)."""
    if not text or not text.strip():
        return []
    if " " not in text.strip() and any(is_cjk(c) for c in text):
        raw = [(m.group(0), m.start(), m.end()) for m in _CJK_TOKEN_RE.finditer(text)]
        merged: list[tuple[str, int, int]] = []
        for token, start, end in raw:
            if merged and all(unicodedata.category(c)[0] == "P" for c in token):
                prev_tok, prev_s, _ = merged[-1]
                merged[-1] = (prev_tok + token, prev_s, end)
            else:
                merged.append((token, start, end))
        return merged
    return [(m.group(0), m.start(), m.end()) for m in _WORD_RE.finditer(text)]


def _parse_words_json(
    raw: str, text: str, start_ms: int | None, end_ms: int | None
) -> list[tuple[str, int, int, int | None, int | None]]:
    """Parse ASR word timing spans and attach trailing punctuation cleanly."""
    if not raw or not text:
        return []
    # Save Strip models load at startup. Defer playback helpers until a timed line.
    from polyglotic_desktop.ui_next.views.karaoke import word_timings

    limit = len(text)
    parsed = sorted(word_timings(raw, limit), key=lambda item: (item[0], item[2]))
    out: list[tuple[str, int, int, int | None, int | None]] = []
    cursor = 0

    def fill_gap(stop: int, until: int | None) -> None:
        # Only punctuation belongs to the previous word. Missing words need
        # their own interval, or no timing if either boundary is unknown.
        pos = cursor
        while out and pos < stop and unicodedata.category(text[pos]).startswith("P"):
            pos += 1
        if pos > cursor:
            _, a, _, s, e = out[-1]
            out[-1] = (text[a:pos], a, pos, s, e)
        if pos < stop:
            tokens = [
                (t, pos + a, pos + b)
                for t, a, b in _tokenize_with_spans(text[pos:stop])
            ]
            out.extend(
                _distribute_times(tokens, out[-1][4] if out else start_ms, until)
            )

    for a, b, s_ms, e_ms in parsed:
        if a < cursor:
            continue
        fill_gap(a, s_ms)
        out.append((text[a:b], a, b, s_ms, e_ms))
        cursor = b
    if out:
        fill_gap(limit, end_ms)
    return out


def _allocate_spans(
    weights: Sequence[int], start_ms: int, end_ms: int
) -> list[tuple[int, int]]:
    """Split `[start_ms, end_ms]` proportionally by positive `weights`."""
    total = sum(max(1, w) for w in weights)
    duration = end_ms - start_ms
    cursor = float(start_ms)
    spans: list[tuple[int, int]] = []
    for idx, weight in enumerate(weights):
        share = duration * max(1, weight) / total
        s = round(cursor)
        e = end_ms if idx == len(weights) - 1 else round(cursor + share)
        e = min(end_ms, max(s + 1, e))
        if e <= s:
            s = max(start_ms, e - 1)
            e = max(s + 1, e)
        spans.append((s, e))
        cursor += share
    return spans


def _distribute_times(
    tokens: Sequence[tuple[str, int, int]],
    start_ms: int | None,
    end_ms: int | None,
) -> list[tuple[str, int, int, int | None, int | None]]:
    if not tokens:
        return []
    if start_ms is None or end_ms is None or end_ms <= start_ms:
        return [(tok, a, b, None, None) for tok, a, b in tokens]
    spans = _allocate_spans([len(tok) for tok, _, _ in tokens], start_ms, end_ms)
    return [
        (tok, a, b, s, e) for (tok, a, b), (s, e) in zip(tokens, spans, strict=True)
    ]


def _nearest_timed(
    heard_words: Sequence[tuple[str, int | None, int | None]],
    indices: Iterable[int],
) -> tuple[int, int] | None:
    for k in indices:
        _, s, e = heard_words[k]
        if s is not None and e is not None and e > s:
            return s, e
    return None


def align_edited_words(
    heard_words: Sequence[tuple[str, int | None, int | None]],
    edited_tokens: Sequence[str],
    *,
    line_start_ms: int | None = None,
    line_end_ms: int | None = None,
) -> list[tuple[str, int | None, int | None]]:
    """Align edited words onto original heard word times.

    Unchanged words keep their exact heard times; replaced words share the
    replaced span; added words inherit a bounded non-empty neighbour span.
    """
    if not edited_tokens:
        return []
    if not any(s is not None and e is not None and e > s for _, s, e in heard_words):
        if (
            line_start_ms is not None
            and line_end_ms is not None
            and line_end_ms > line_start_ms
        ):
            spans = _allocate_spans(
                [len(t) for t in edited_tokens], line_start_ms, line_end_ms
            )
            return [
                (tok, s, e) for tok, (s, e) in zip(edited_tokens, spans, strict=True)
            ]
        return [(tok, None, None) for tok in edited_tokens]

    heard_norm = [_norm_token(w) for w, _, _ in heard_words]
    edited_norm = [_norm_token(w) for w in edited_tokens]
    matcher = difflib.SequenceMatcher(None, heard_norm, edited_norm, autojunk=False)
    aligned: list[tuple[str, int | None, int | None]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        segment = edited_tokens[j1:j2]
        if tag == "equal":
            aligned.extend(
                (tok, heard_words[i1 + offset][1], heard_words[i1 + offset][2])
                for offset, tok in enumerate(segment)
            )
        elif tag in ("replace", "insert"):
            timed = (
                [
                    (s, e)
                    for _, s, e in heard_words[i1:i2]
                    if s is not None and e is not None and e > s
                ]
                if tag == "replace"
                else []
            )
            if timed:
                span_s, span_e = timed[0][0], timed[-1][1]
            else:
                right_start = i2 if tag == "replace" else i1
                span_s, span_e = _neighbour_span(
                    _nearest_timed(
                        heard_words, range(min(i1, len(heard_words)) - 1, -1, -1)
                    ),
                    _nearest_timed(
                        heard_words, range(max(0, right_start), len(heard_words))
                    ),
                    line_start_ms,
                    line_end_ms,
                )
            if span_e <= span_s:
                span_e = span_s + max(1, len(segment))
            spans = _allocate_spans([len(t) for t in segment], span_s, span_e)
            aligned.extend(
                (tok, s, e) for tok, (s, e) in zip(segment, spans, strict=True)
            )
    return aligned


def _neighbour_span(
    prev_t: tuple[int, int] | None,
    next_t: tuple[int, int] | None,
    line_start_ms: int | None,
    line_end_ms: int | None,
) -> tuple[int, int]:
    """Compute a sensible non-empty time span for inserted word(s) from neighbours."""
    if prev_t is not None and next_t is not None:
        if prev_t[1] < next_t[0]:
            return prev_t[1], next_t[0]
        # Neighbours abut or overlap: take the midpoint bridge inside both.
        left = (prev_t[0] + prev_t[1]) // 2
        right = (next_t[0] + next_t[1]) // 2
        if right > left:
            return left, right
        return prev_t[0], max(prev_t[0] + 1, next_t[1])
    if next_t is not None:
        if line_start_ms is not None and line_start_ms < next_t[0]:
            return line_start_ms, next_t[0]
        return next_t
    if prev_t is not None:
        if line_end_ms is not None and prev_t[1] < line_end_ms:
            return prev_t[1], line_end_ms
        return prev_t
    if (
        line_start_ms is not None
        and line_end_ms is not None
        and line_end_ms > line_start_ms
    ):
        return line_start_ms, line_end_ms
    return 0, 1


def _build_line_words(
    line_index: int,
    line_id: str,
    line_key: int,
    original: str,
    heard_original: str,
    *,
    words_json: str,
    start_ms: int | None,
    end_ms: int | None,
    base_index: int,
    heard_words_override: Sequence[tuple[str, int | None, int | None]] | None = None,
) -> tuple[tuple[StripWord, ...], tuple[tuple[str, int | None, int | None], ...]]:
    """Build timed StripWords for one line, aligning edited text if needed."""
    unchanged = original == heard_original
    # An empty override preserves an empty heard-word list but still lets an
    # unchanged line display its archived word boundaries.
    timed = (
        _parse_words_json(words_json, heard_original, start_ms, end_ms)
        if heard_words_override is None or (unchanged and not heard_words_override)
        else []
    )
    if heard_words_override is None:
        if not timed:
            timed = _distribute_times(
                _tokenize_with_spans(heard_original), start_ms, end_ms
            )
        heard_words = tuple((tok, s, e) for tok, _, _, s, e in timed)
    else:
        heard_words = tuple(heard_words_override)

    if not unchanged or not timed:
        spans = _tokenize_with_spans(original)
        aligned: Sequence[tuple[str, int | None, int | None]]
        if unchanged and len(spans) == len(heard_words):
            aligned = heard_words
        else:
            aligned = align_edited_words(
                heard_words,
                [tok for tok, _, _ in spans],
                line_start_ms=start_ms,
                line_end_ms=end_ms,
            )
        timed = [
            (tok, a, b, s, e)
            for (tok, a, b), (_, s, e) in zip(spans, aligned, strict=True)
        ]

    words = tuple(
        StripWord(
            index=base_index + w_idx,
            line_index=line_index,
            word_index=w_idx,
            line_id=line_id,
            line_key=line_key,
            text=tok,
            char_start=a,
            char_end=b,
            start_ms=s,
            end_ms=e,
        )
        for w_idx, (tok, a, b, s, e) in enumerate(timed)
    )
    return words, heard_words


def _clause_spans_for_rows(
    orig_rows: Sequence[object], heard_orig: str
) -> tuple[tuple[int, int], ...]:
    """Return char spans for each clause inside ``heard_orig`` when 2+ exist."""
    grouped: dict[int, list[str]] = {}
    order: list[int] = []
    for row in orig_rows:
        text = getattr(row, "text", "").removesuffix(LIVE_TRAIL)
        if not text.strip():
            continue
        cid = int(getattr(row, "clause", 0))
        if cid not in grouped:
            grouped[cid] = []
            order.append(cid)
        grouped[cid].append(text)
    if len(order) < 2:
        return ()
    from polyglotic_desktop.ui_next.views.sentence_links import _part_offsets

    pieces = [join_text(grouped[cid]) for cid in order]
    if join_text(pieces) != heard_orig:
        return ()
    offsets = _part_offsets(pieces)
    return tuple(
        (base - lead, base - lead + len(piece))
        for piece, (base, lead) in zip(pieces, offsets, strict=True)
    )


def _session_links(row: SessionLine) -> tuple[SentenceLink, ...]:
    """Decode validated word links from a SessionLine's ``links_json``."""
    from polyglotic_desktop.ui_next.views.sentence_links import json_link_spans

    orig_links, trans_links = json_link_spans(
        row.original, row.translation, row.links_json
    )
    if not orig_links:
        return ()
    by_id = {link.link: link for link in trans_links}
    return tuple(
        SentenceLink((link.start, link.end), (other.start, other.end), link.key)
        for link in orig_links
        if (other := by_id.get(link.link)) is not None
    )


def _links_from_parts(
    parts: Sequence[SentencePart],
    original: str,
    translation: str,
) -> tuple[SentenceLink, ...]:
    """Project clause ``SentencePart.links`` onto ``(original, translation)``."""
    if not parts or not original or not translation:
        return ()
    if not any(part.links for part in parts):
        return ()
    from polyglotic_desktop.ui_next.views.sentence_links import _part_offsets

    orig_offsets = _part_offsets([part.original for part in parts])
    trans_offsets = _part_offsets([part.translation for part in parts])
    orig_len = len(original)
    trans_len = len(translation)
    found: list[SentenceLink] = []
    for part, (o_base, o_lead), (t_base, t_lead) in zip(
        parts, orig_offsets, trans_offsets, strict=True
    ):
        for link in part.links:
            oa = o_base + link.original[0] - o_lead
            ob = o_base + link.original[1] - o_lead
            ta = t_base + link.translation[0] - t_lead
            tb = t_base + link.translation[1] - t_lead
            if 0 <= oa < ob <= orig_len and 0 <= ta < tb <= trans_len:
                found.append(SentenceLink((oa, ob), (ta, tb), link.key))
    return tuple(found)


def _caption_line_links(
    raw: Line,
    speaker: Callable[[Line], str],
    caption_of: Callable[[int], Caption | None] | None,
    heard_orig: str,
    heard_trans: str,
    archived: SessionLine | None,
) -> tuple[SentenceLink, ...]:
    """Extract validated word links for one live caption/transcript line."""
    found = line_sentence(raw, speaker, caption_of or (lambda _k: None))
    if (
        found is not None
        and found.original == heard_orig
        and found.translation == heard_trans
    ):
        links = _links_from_parts(found.parts, heard_orig, heard_trans)
        if links:
            return links
    if (
        archived is not None
        and archived.links_json
        and archived.original == heard_orig
        and archived.translation == heard_trans
    ):
        return _session_links(archived)
    return ()


def build_strip_line_from_session(
    row: SessionLine,
    *,
    line_index: int = 0,
    base_index: int = 0,
    translation_language: str = "",
) -> StripLine | None:
    """Convert one archived `SessionLine` row into a `StripLine`, or None if blank."""
    original = row.edited_original or row.edited or row.original
    if not original.strip():
        return None
    line_id = str(row.number)
    words, heard_words = _build_line_words(
        line_index=line_index,
        line_id=line_id,
        line_key=row.number,
        original=original,
        heard_original=row.original,
        words_json=row.words_json,
        start_ms=row.start_ms,
        end_ms=row.end_ms,
        base_index=base_index,
    )
    if not words:
        return None
    return StripLine(
        line_index=line_index,
        line_id=line_id,
        line_key=row.number,
        caption_id=str(row.number),
        source_id=row.source_id,
        speaker="You" if row.by_you else row.source_id,
        language=row.spoken_language,
        translation=row.corrected_translation,
        translation_language=translation_language,
        heard_original=row.original,
        original=original,
        heard_translation=row.translation,
        edited=row.has_edit,
        start_ms=row.start_ms,
        end_ms=row.end_ms,
        words=words,
        heard_words=heard_words,
        links=_session_links(row),
        session_id=row.session_id,
        line_number=row.number,
    )


def build_strip_lines_from_session(
    rows: Sequence[SessionLine],
    *,
    translation_language: str = "",
) -> list[StripLine]:
    """Convert archived `SessionLine` rows into `StripLine`s with global word indices."""
    lines: list[StripLine] = []
    word_cursor = 0
    for row in rows:
        item = build_strip_line_from_session(
            row,
            line_index=len(lines),
            base_index=word_cursor,
            translation_language=translation_language,
        )
        if item is not None:
            word_cursor += len(item.words)
            lines.append(item)
    return lines


def original_bounds(
    spans: Iterable[tuple[Line, int, int, int]],
) -> tuple[int, int, int, int] | None:
    """Project highlighted row spans onto the strip's joined original text."""
    first = last = None
    for line, index, start, end in spans:
        row = line.rows[index]
        text = row.text.removesuffix(LIVE_TRAIL)
        if row.kind is not RowKind.ORIGINAL or not text[start:end].strip():
            continue
        prefix = join_text(
            r.text.removesuffix(LIVE_TRAIL)
            for r in line.rows[: index + 1]
            if r.kind is RowKind.ORIGINAL
        )
        base = len(prefix) - len(text.strip())
        lead = len(text) - len(text.lstrip())
        first = first or (line.key, min(len(prefix), base + max(0, start - lead)))
        last = line.key, min(len(prefix), base + max(0, end - lead))
    return (*first, *last) if first and last else None


def build_strip_line_from_caption_line(
    raw: Line,
    *,
    speaker: Callable[[Line], str],
    edit_for: Callable[[Line], TranscriptEdit | None] | None = None,
    line_for: Callable[[str], LineRef | None] | None = None,
    archive_row_for: Callable[[LineRef], SessionLine | None] | None = None,
    caption_of: Callable[[int], Caption | None] | None = None,
    line_index: int = 0,
    base_index: int = 0,
) -> StripLine | None:
    """Convert one live caption/transcript `Line` into a `StripLine`, or None if blank."""
    if raw.live:
        return None
    orig_rows = [r for r in raw.rows if r.kind is RowKind.ORIGINAL]
    trans_rows = [r for r in raw.rows if r.kind is RowKind.TRANSLATION]
    caption = caption_of(raw.key) if caption_of is not None else None
    heard_orig = join_text(
        r.text.removesuffix(LIVE_TRAIL) for r in orig_rows if r.text.strip()
    ) or (caption.original.strip() if caption is not None else "")
    caption_trans_lang = (
        next((lang for clause in caption.clauses for lang in clause.translations), None)
        if caption is not None
        else None
    )
    heard_trans = join_text(
        r.text.removesuffix(LIVE_TRAIL) for r in trans_rows if r.text.strip()
    ) or (
        caption.translation(caption_trans_lang).strip()
        if caption is not None and caption_trans_lang is not None
        else ""
    )
    edit = edit_for(raw) if edit_for is not None else None
    applied = edit is not None and edit.applied
    original = edit.original if applied and edit is not None else heard_orig
    translation = edit.translation if applied and edit is not None else heard_trans
    if not original.strip():
        return None
    ref = line_for(raw.caption_id) if line_for is not None and raw.caption_id else None
    archived = (
        archive_row_for(ref)
        if ref is not None and archive_row_for is not None
        else None
    )
    if archived is not None and edit is None and archived.has_edit:
        original = archived.edited_original or archived.edited or original
        translation = archived.corrected_translation
    line_id = (
        str(ref.line_number) if ref is not None else str(raw.caption_id or raw.key)
    )
    start_ms = archived.start_ms if archived is not None else None
    end_ms = archived.end_ms if archived is not None else None
    words_json = archived.words_json if archived is not None else ""
    words, heard_words = _build_line_words(
        line_index=line_index,
        line_id=line_id,
        line_key=raw.key,
        original=original,
        heard_original=heard_orig,
        words_json=words_json,
        start_ms=start_ms,
        end_ms=end_ms,
        base_index=base_index,
    )
    if not words:
        return None
    language = str(
        (orig_rows[0].language if orig_rows and orig_rows[0].language else None)
        or (caption.language if caption is not None and caption.language else None)
        or (raw.heard[0] if raw.heard else "")
    )
    trans_lang = str(
        (trans_rows[0].language if trans_rows and trans_rows[0].language else None)
        or caption_trans_lang
        or ""
    )
    unchanged = original == heard_orig and translation == heard_trans
    return StripLine(
        line_index=line_index,
        line_id=line_id,
        line_key=raw.key,
        caption_id=str(raw.caption_id),
        source_id=str(raw.source),
        speaker=speaker(raw),
        language=language,
        translation=translation,
        translation_language=trans_lang,
        heard_original=heard_orig,
        original=original,
        heard_translation=heard_trans,
        edited=not unchanged,
        start_ms=start_ms,
        end_ms=end_ms,
        started_at_ms=round(raw.started_at.timestamp() * 1000),
        words=words,
        heard_words=heard_words,
        links=_caption_line_links(
            raw, speaker, caption_of, heard_orig, heard_trans, archived
        ),
        clause_spans=_clause_spans_for_rows(orig_rows, heard_orig) if unchanged else (),
        session_id=ref.session_id if ref is not None else None,
        line_number=ref.line_number if ref is not None else None,
    )


def build_strip_lines_from_sentence(sentence: SavedSentence) -> list[StripLine]:
    """Fallback when a saved sentence's session archive is unavailable."""
    raw_parts = sentence.parts or (
        SentencePart(sentence.original, sentence.translation),
    )
    if len(raw_parts) > 1 and sentence.edited:
        raw_parts = (
            SentencePart(
                original=sentence.heard_original or sentence.original,
                translation=sentence.heard_translation,
                speaker=next((p.speaker for p in raw_parts if p.speaker), ""),
            ),
        )
    non_empty: list[tuple[int, SentencePart, str]] = []
    for idx, part in enumerate(raw_parts):
        text = sentence.original if len(raw_parts) == 1 else part.original
        if text.strip():
            non_empty.append((idx, part, text))
    if not non_empty:
        return []

    part_times: list[tuple[int | None, int | None]] = (
        [
            (s, e)
            for s, e in _allocate_spans(
                [len(text) for _, _, text in non_empty],
                sentence.clip_start_ms,
                sentence.clip_end_ms,
            )
        ]
        if sentence.clip_start_ms is not None
        and sentence.clip_end_ms is not None
        and sentence.clip_end_ms > sentence.clip_start_ms
        else [(None, None)] * len(non_empty)
    )

    lines: list[StripLine] = []
    word_cursor = 0
    for pos, (idx, part, text) in enumerate(non_empty):
        line_id = (
            sentence.start_line_id
            if idx == 0 and sentence.start_line_id is not None
            else str((sentence.line_number or 1) + idx)
        )
        start_ms, end_ms = part_times[pos]
        words, heard_words = _build_line_words(
            line_index=len(lines),
            line_id=line_id,
            line_key=idx,
            original=text,
            heard_original=part.original or text,
            words_json="",
            start_ms=start_ms,
            end_ms=end_ms,
            base_index=word_cursor,
        )
        if not words:
            continue
        word_cursor += len(words)
        trans = sentence.translation if len(raw_parts) == 1 else part.translation
        heard_trans = part.translation if part.translation or sentence.edited else trans
        lines.append(
            StripLine(
                line_index=len(lines),
                line_id=line_id,
                line_key=idx,
                caption_id=line_id,
                source_id="",
                speaker=part.speaker,
                language=sentence.spoken_language,
                translation=trans,
                translation_language=sentence.translation_language,
                heard_original=part.original or text,
                original=text,
                heard_translation=heard_trans,
                edited=sentence.edited,
                start_ms=start_ms,
                end_ms=end_ms,
                words=words,
                heard_words=heard_words,
                links=part.links,
                session_id=sentence.session_id,
                line_number=(
                    sentence.line_number + idx
                    if sentence.line_number is not None
                    else None
                ),
                from_sentence_fallback=True,
            )
        )
    return lines
