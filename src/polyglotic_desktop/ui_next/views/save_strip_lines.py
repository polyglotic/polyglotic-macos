"""Plain-Python model for 3055: The Save Strip (no Qt).

Handles whole-sentence boundary growth across captions (end punctuation +
tunable pause gap, RULES #40), word-snapping start/end handle state,
1-caption context windows, difflib alignment of edited/added words onto
original word times, and exact save/adjust payload construction.

Holds caption text: never log it.
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from collections.abc import Callable, Sequence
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

EXACT_TRANSLATE_CAPABILITY = "translate_text"
"""Optional server feature flag (welcome.features) enabling exact-selection translation."""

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
    raw: str, text: str
) -> list[tuple[str, int, int, int | None, int | None]]:
    """Parse ASR word timing spans and attach trailing punctuation cleanly."""
    if not raw or not text:
        return []
    try:
        entries = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return []
    if not isinstance(entries, list):
        return []
    limit = len(text)
    parsed: list[tuple[int, int, int, int]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        span = entry.get("original")
        start, end = entry.get("start_ms"), entry.get("end_ms")
        if (
            isinstance(span, list)
            and len(span) == 2
            and type(span[0]) is int
            and type(span[1]) is int
            and 0 <= span[0] < span[1] <= limit
            and type(start) is int
            and type(end) is int
            and start < end
        ):
            parsed.append((span[0], span[1], start, end))
    if not parsed:
        return []
    parsed.sort(key=lambda item: (item[0], item[2]))
    out: list[tuple[str, int, int, int | None, int | None]] = []
    cursor = 0
    for a, b, s_ms, e_ms in parsed:
        if a < cursor:
            continue
        # Absorb non-space trailing punctuation immediately after the previous word.
        if out and a > cursor:
            gap = text[cursor:a]
            stripped_lead = gap.lstrip()
            if gap and not gap[0].isspace():
                lead_len = len(gap) - len(gap.lstrip())
                punct_end = cursor + lead_len
                while punct_end < a and not text[punct_end].isspace():
                    punct_end += 1
                _prev_t, prev_a, _, prev_s, prev_e = out[-1]
                out[-1] = (
                    text[prev_a:punct_end],
                    prev_a,
                    punct_end,
                    prev_s,
                    prev_e,
                )
                cursor = punct_end
            elif stripped_lead:
                for tok, rel_s, rel_e in _tokenize_with_spans(gap):
                    out.append((tok, cursor + rel_s, cursor + rel_e, s_ms, e_ms))
        out.append((text[a:b], a, b, s_ms, e_ms))
        cursor = b
    # Attach trailing punctuation at end of line to the last timed word.
    if out and cursor < limit:
        tail = text[cursor:]
        if tail.strip() and not tail[0].isspace():
            _prev_t, prev_a, _, prev_s, prev_e = out[-1]
            out[-1] = (text[prev_a:limit].rstrip(), prev_a, limit, prev_s, prev_e)
        elif tail.strip():
            last_end = out[-1][4]
            for tok, rel_s, rel_e in _tokenize_with_spans(tail):
                out.append((tok, cursor + rel_s, cursor + rel_e, last_end, last_end))
    return out


def _distribute_times(
    tokens: Sequence[tuple[str, int, int]],
    start_ms: int | None,
    end_ms: int | None,
) -> list[tuple[str, int, int, int | None, int | None]]:
    if not tokens:
        return []
    if start_ms is None or end_ms is None or end_ms <= start_ms:
        return [(tok, a, b, None, None) for tok, a, b in tokens]
    total_chars = sum(max(1, len(tok)) for tok, _, _ in tokens)
    duration = end_ms - start_ms
    cursor = float(start_ms)
    result: list[tuple[str, int, int, int | None, int | None]] = []
    for idx, (tok, a, b) in enumerate(tokens):
        share = duration * max(1, len(tok)) / total_chars
        w_start = round(cursor)
        w_end = (
            end_ms
            if idx == len(tokens) - 1
            else max(w_start + 1, round(cursor + share))
        )
        w_end = min(end_ms, max(w_start + 1, w_end))
        result.append((tok, a, b, w_start, w_end))
        cursor += share
    return result


def align_edited_words(
    heard_words: Sequence[tuple[str, int | None, int | None]],
    edited_tokens: Sequence[str],
    *,
    line_start_ms: int | None = None,
    line_end_ms: int | None = None,
) -> list[tuple[str, int | None, int | None]]:
    """Align edited words onto original heard word times (3055).

    Unchanged words keep their exact heard times; replaced words share the
    replaced span; added words inherit a bounded non-empty neighbour span.
    """
    if not edited_tokens:
        return []
    has_timings = any(
        s is not None and e is not None and e > s for _, s, e in heard_words
    )
    if not has_timings:
        if (
            line_start_ms is not None
            and line_end_ms is not None
            and line_end_ms > line_start_ms
        ):
            spans = _distribute_times(
                [(tok, 0, len(tok)) for tok in edited_tokens],
                line_start_ms,
                line_end_ms,
            )
            return [(tok, s, e) for tok, _, _, s, e in spans]
        return [(tok, None, None) for tok in edited_tokens]

    heard_norm = [_norm_token(w) for w, _, _ in heard_words]
    edited_norm = [_norm_token(w) for w in edited_tokens]
    matcher = difflib.SequenceMatcher(None, heard_norm, edited_norm, autojunk=False)

    def _nearest_before(idx: int) -> tuple[int, int] | None:
        for k in range(min(idx, len(heard_words)) - 1, -1, -1):
            _, s, e = heard_words[k]
            if s is not None and e is not None and e > s:
                return s, e
        return None

    def _nearest_from(idx: int) -> tuple[int, int] | None:
        for k in range(max(0, idx), len(heard_words)):
            _, s, e = heard_words[k]
            if s is not None and e is not None and e > s:
                return s, e
        return None

    def _split_span(
        tokens: Sequence[str], span_start: int, span_end: int
    ) -> list[tuple[str, int | None, int | None]]:
        if span_end <= span_start:
            span_end = span_start + max(1, len(tokens))
        total = sum(max(1, len(t)) for t in tokens)
        dur = span_end - span_start
        cursor = float(span_start)
        pieces: list[tuple[str, int | None, int | None]] = []
        for idx, tok in enumerate(tokens):
            share = dur * max(1, len(tok)) / total
            s = round(cursor)
            e = span_end if idx == len(tokens) - 1 else round(cursor + share)
            if e <= s:
                e = min(span_end, s + 1)
            if e <= s:
                s = max(0, span_end - 1)
                e = max(s + 1, span_end)
            pieces.append((tok, s, e))
            cursor += share
        return pieces

    aligned: list[tuple[str, int | None, int | None]] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        segment = edited_tokens[j1:j2]
        if tag == "equal":
            for offset, tok in enumerate(segment):
                _, s, e = heard_words[i1 + offset]
                aligned.append((tok, s, e))
        elif tag == "replace":
            timed = [
                (s, e)
                for _, s, e in heard_words[i1:i2]
                if s is not None and e is not None and e > s
            ]
            if timed:
                span_s, span_e = timed[0][0], timed[-1][1]
            else:
                prev_t = _nearest_before(i1)
                next_t = _nearest_from(i2)
                span_s, span_e = _neighbour_span(
                    prev_t, next_t, line_start_ms, line_end_ms
                )
            aligned.extend(_split_span(segment, span_s, span_e))
        elif tag == "insert":
            prev_t = _nearest_before(i1)
            next_t = _nearest_from(i1)
            span_s, span_e = _neighbour_span(prev_t, next_t, line_start_ms, line_end_ms)
            aligned.extend(_split_span(segment, span_s, span_e))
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
    if heard_words_override is not None:
        heard_words = tuple(heard_words_override)
    else:
        parsed = _parse_words_json(words_json, heard_original)
        if parsed:
            heard_words = tuple((tok, s, e) for tok, _, _, s, e in parsed)
        else:
            raw_tokens = _tokenize_with_spans(heard_original)
            dist = _distribute_times(raw_tokens, start_ms, end_ms)
            heard_words = tuple((tok, s, e) for tok, _, _, s, e in dist)

    if original == heard_original:
        parsed_curr = (
            _parse_words_json(words_json, original) if not heard_words_override else []
        )
        if parsed_curr:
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
                for w_idx, (tok, a, b, s, e) in enumerate(parsed_curr)
            )
            return words, heard_words
        spans = _tokenize_with_spans(original)
        if len(spans) == len(heard_words):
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
                    start_ms=heard_words[w_idx][1],
                    end_ms=heard_words[w_idx][2],
                )
                for w_idx, (tok, a, b) in enumerate(spans)
            )
            return words, heard_words

    edited_spans = _tokenize_with_spans(original)
    aligned = align_edited_words(
        heard_words,
        [tok for tok, _, _ in edited_spans],
        line_start_ms=start_ms,
        line_end_ms=end_ms,
    )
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
        for w_idx, ((_, a, b), (tok, s, e)) in enumerate(
            zip(edited_spans, aligned, strict=True)
        )
    )
    return words, heard_words


def build_strip_lines_from_session(
    rows: Sequence[SessionLine],
    *,
    translation_language: str = "",
    speaker_for: Callable[[SessionLine], str] | None = None,
) -> list[StripLine]:
    """Convert archived `SessionLine` rows into `StripLine`s with global word indices."""
    lines: list[StripLine] = []
    word_cursor = 0
    for row in rows:
        original = row.edited_original or row.edited or row.original
        if not original.strip():
            continue
        line_id = str(row.number)
        words, heard_words = _build_line_words(
            line_index=len(lines),
            line_id=line_id,
            line_key=row.number,
            original=original,
            heard_original=row.original,
            words_json=row.words_json,
            start_ms=row.start_ms,
            end_ms=row.end_ms,
            base_index=word_cursor,
        )
        if not words:
            continue
        word_cursor += len(words)
        speaker = (
            speaker_for(row)
            if speaker_for is not None
            else ("You" if row.by_you else row.source_id)
        )
        lines.append(
            StripLine(
                line_index=len(lines),
                line_id=line_id,
                line_key=row.number,
                caption_id=str(row.number),
                source_id=row.source_id,
                speaker=speaker,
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
                session_id=row.session_id,
                line_number=row.number,
            )
        )
    return lines


def build_strip_lines_from_caption_lines(
    raw_lines: Sequence[Line],
    *,
    speaker: Callable[[Line], str],
    edit_for: Callable[[Line], TranscriptEdit | None] | None = None,
    line_for: Callable[[str], LineRef | None] | None = None,
    archive_row_for: Callable[[LineRef], SessionLine | None] | None = None,
    caption_of: Callable[[int], Caption | None] | None = None,
) -> list[StripLine]:
    """Convert live caption/transcript `Line`s into `StripLine`s."""
    lines: list[StripLine] = []
    word_cursor = 0
    for raw in raw_lines:
        if raw.live:
            continue
        orig_rows = [r for r in raw.rows if r.kind is RowKind.ORIGINAL]
        trans_rows = [r for r in raw.rows if r.kind is RowKind.TRANSLATION]
        caption = caption_of(raw.key) if caption_of is not None else None
        heard_orig = join_text(
            r.text.removesuffix(LIVE_TRAIL) for r in orig_rows if r.text.strip()
        )
        if not heard_orig.strip() and caption is not None:
            heard_orig = caption.original.strip()
        heard_trans = join_text(
            r.text.removesuffix(LIVE_TRAIL) for r in trans_rows if r.text.strip()
        )
        caption_trans_lang = (
            next(
                (lang for clause in caption.clauses for lang in clause.translations),
                None,
            )
            if caption is not None
            else None
        )
        if (
            not heard_trans.strip()
            and caption is not None
            and caption_trans_lang is not None
        ):
            heard_trans = caption.translation(caption_trans_lang).strip()
        edit = edit_for(raw) if edit_for is not None else None
        original = edit.original if edit is not None and edit.applied else heard_orig
        translation = (
            edit.translation if edit is not None and edit.applied else heard_trans
        )
        if not original.strip():
            continue
        ref = (
            line_for(raw.caption_id)
            if line_for is not None and raw.caption_id
            else None
        )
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
        started_at_ms = round(raw.started_at.timestamp() * 1000)
        words, heard_words = _build_line_words(
            line_index=len(lines),
            line_id=line_id,
            line_key=raw.key,
            original=original,
            heard_original=heard_orig,
            words_json=words_json,
            start_ms=start_ms,
            end_ms=end_ms,
            base_index=word_cursor,
        )
        if not words:
            continue
        word_cursor += len(words)
        language = (
            str(orig_rows[0].language)
            if orig_rows and orig_rows[0].language
            else (
                str(caption.language)
                if caption is not None and caption.language
                else (str(raw.heard[0]) if raw.heard else "")
            )
        )
        trans_lang = (
            str(trans_rows[0].language)
            if trans_rows and trans_rows[0].language
            else (str(caption_trans_lang) if caption_trans_lang is not None else "")
        )
        lines.append(
            StripLine(
                line_index=len(lines),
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
                edited=(original != heard_orig or translation != heard_trans),
                start_ms=start_ms,
                end_ms=end_ms,
                started_at_ms=started_at_ms,
                words=words,
                heard_words=heard_words,
                session_id=ref.session_id if ref is not None else None,
                line_number=ref.line_number if ref is not None else None,
            )
        )
    return lines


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

    part_times: list[tuple[int | None, int | None]] = [(None, None)] * len(non_empty)
    if (
        sentence.clip_start_ms is not None
        and sentence.clip_end_ms is not None
        and sentence.clip_end_ms > sentence.clip_start_ms
    ):
        total_chars = sum(max(1, len(text)) for _, _, text in non_empty)
        duration = sentence.clip_end_ms - sentence.clip_start_ms
        cursor = float(sentence.clip_start_ms)
        distributed: list[tuple[int | None, int | None]] = []
        for pos, (_, _, text) in enumerate(non_empty):
            share = duration * max(1, len(text)) / total_chars
            p_start = round(cursor)
            p_end = (
                sentence.clip_end_ms
                if pos == len(non_empty) - 1
                else min(sentence.clip_end_ms, max(p_start + 1, round(cursor + share)))
            )
            if p_end <= p_start:
                p_start = max(sentence.clip_start_ms, p_end - 1)
                p_end = max(p_start + 1, p_end)
            distributed.append((p_start, p_end))
            cursor += share
        part_times = distributed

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
