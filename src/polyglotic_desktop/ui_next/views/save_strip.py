"""Plain-Python state machine and sentence-boundary growth for the Save Strip."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from polyglotic_desktop.core.learning.sentences import (
    SavedSentence,
    SentenceId,
    SentencePart,
)
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.ui_next.views.save_strip_lines import (
    MAX_AUTO_SENTENCE_CAPTIONS,
    SENTENCE_PAUSE_GAP_MS,
    StripLine,
    StripSavePayload,
    StripWord,
    _build_line_words,
    _ends_sentence,
    _tokenize_with_spans,
    align_edited_words,
    build_strip_line_from_caption_line,
    build_strip_line_from_session,
    build_strip_lines_from_sentence,
    build_strip_lines_from_session,
)

__all__ = [
    "MAX_AUTO_SENTENCE_CAPTIONS",
    "SENTENCE_PAUSE_GAP_MS",
    "LineLoader",
    "SaveStripState",
    "StripLine",
    "StripSavePayload",
    "StripWord",
    "align_edited_words",
    "build_strip_line_from_caption_line",
    "build_strip_line_from_session",
    "build_strip_lines_from_sentence",
    "build_strip_lines_from_session",
    "can_join_strip_lines",
    "clause_spans_for_line",
    "clause_word_bounds",
    "reindex_strip_lines",
    "sentence_bounds",
]

LineLoader = Callable[[int], list[StripLine]]


def _gap_between(prev: StripLine, nxt: StripLine) -> int | None:
    if prev.end_ms is not None and nxt.start_ms is not None:
        return nxt.start_ms - prev.end_ms
    if prev.started_at_ms is not None and nxt.started_at_ms is not None:
        # Rough fallback when only caption start timestamps exist: estimate end
        # from character count (~65 ms/char) so fast consecutive captions join
        # while a real pause separates them.
        est_dur = min(4000, max(500, len(prev.original) * 65))
        return max(0, nxt.started_at_ms - (prev.started_at_ms + est_dur))
    return None


def can_join_strip_lines(prev_line: StripLine, cur_line: StripLine) -> bool:
    """Whether two adjacent captions can merge during automatic sentence growth."""
    if prev_line.speaker != cur_line.speaker:
        return False
    if (
        prev_line.language
        and cur_line.language
        and prev_line.language != cur_line.language
    ):
        return False
    gap = _gap_between(prev_line, cur_line)
    return gap is None or gap < SENTENCE_PAUSE_GAP_MS.value


def _reindex_line(line: StripLine, line_index: int, word_cursor: int) -> StripLine:
    new_words = tuple(
        replace(w, index=word_cursor + w_idx, line_index=line_index, word_index=w_idx)
        for w_idx, w in enumerate(line.words)
    )
    return replace(line, line_index=line_index, words=new_words)


def reindex_strip_lines(lines: Sequence[StripLine]) -> list[StripLine]:
    """Assign sequential `line_index` and global `word.index` across `lines`."""
    cursor = 0
    rebuilt: list[StripLine] = []
    for idx, line in enumerate(lines):
        item = _reindex_line(line, idx, cursor)
        cursor += len(item.words)
        rebuilt.append(item)
    return rebuilt


def clause_spans_for_line(line: StripLine) -> tuple[tuple[int, int], ...]:
    """Return char spans for 2+ clauses inside ``line.original`` (structural or punctuated)."""
    if len(line.clause_spans) >= 2 and not line.edited:
        return line.clause_spans
    if not line.words:
        return ()
    spans: list[tuple[int, int]] = []
    start: int | None = None
    for word in line.words:
        if start is None:
            start = word.char_start
        if _ends_sentence(word.text):
            spans.append((start, word.char_end))
            start = None
    if start is not None:
        spans.append((start, line.words[-1].char_end))
    return tuple(spans) if len(spans) >= 2 else ()


def clause_word_bounds(
    lines: Sequence[StripLine],
    anchor_line_index: int,
    *,
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> tuple[int, int] | None:
    """Return word index bounds for a targeted clause inside a multi-clause line."""
    if not lines or (clause_index is None and anchor_char is None):
        return None
    anchor_idx = max(0, min(anchor_line_index, len(lines) - 1))
    line = lines[anchor_idx]
    spans = clause_spans_for_line(line)
    if len(spans) < 2 or not line.words:
        return None
    if clause_index is not None and 0 <= clause_index < len(spans):
        c_start, c_end = spans[clause_index]
    elif anchor_char is not None:
        chosen = next(
            ((s, e) for s, e in spans if s <= anchor_char < e),
            min(
                spans,
                key=lambda pair: min(
                    abs(anchor_char - pair[0]), abs(anchor_char - pair[1])
                ),
            ),
        )
        c_start, c_end = chosen
    else:
        return None
    words = [w for w in line.words if w.char_end > c_start and w.char_start < c_end]
    if not words:
        return None
    return words[0].index, words[-1].index


def sentence_bounds(
    lines: Sequence[StripLine],
    anchor_line_index: int,
    *,
    clause_index: int | None = None,
    anchor_char: int | None = None,
) -> tuple[int, int]:
    """Grow from `anchor_line_index` to the whole sentence across captions.

    Uses sentence-ending punctuation where present, and `SENTENCE_PAUSE_GAP_MS`
    when captions have no end punctuation. When a clause hint is given for a
    multi-clause line, defaults to that clause's word span instead.
    """
    if not lines:
        raise ValueError("no strip lines")
    anchor_idx = max(0, min(anchor_line_index, len(lines) - 1))
    if clause_index is not None or anchor_char is not None:
        found = clause_word_bounds(
            lines,
            anchor_idx,
            clause_index=clause_index,
            anchor_char=anchor_char,
        )
        if found is not None:
            return found
    max_step = MAX_AUTO_SENTENCE_CAPTIONS.value

    start_word = lines[anchor_idx].words[0].index
    end_word = lines[anchor_idx].words[-1].index

    cur = anchor_idx
    for _ in range(max_step):
        if cur == 0:
            break
        prev_line = lines[cur - 1]
        if _ends_sentence(prev_line.words[-1].text) or not can_join_strip_lines(
            prev_line, lines[cur]
        ):
            break
        hit = next(
            (w.index + 1 for w in reversed(prev_line.words) if _ends_sentence(w.text)),
            None,
        )
        start_word = hit if hit is not None else prev_line.words[0].index
        if hit is not None:
            break
        cur -= 1

    cur = anchor_idx
    for _ in range(max_step):
        if _ends_sentence(lines[cur].words[-1].text) or cur + 1 >= len(lines):
            break
        nxt_line = lines[cur + 1]
        if not can_join_strip_lines(lines[cur], nxt_line):
            break
        hit = next((w.index for w in nxt_line.words if _ends_sentence(w.text)), None)
        end_word = hit if hit is not None else nxt_line.words[-1].index
        if hit is not None:
            break
        cur += 1

    return start_word, end_word


class SaveStripState:
    """Mutable selection, context, timing, and inline-edit state for one Save Strip."""

    def __init__(
        self,
        lines: Sequence[StripLine],
        start: int,
        end: int,
        *,
        note_kind: str = "whole_sentence",
        editing_sentence_id: SentenceId | None = None,
        load_before: LineLoader | None = None,
        load_after: LineLoader | None = None,
    ) -> None:
        if not lines:
            raise ValueError("SaveStripState requires at least one line")
        self.lines: list[StripLine] = list(lines)
        self.words: list[StripWord] = [w for line in self.lines for w in line.words]
        if not self.words:
            raise ValueError("SaveStripState requires at least one word")
        self.start = max(0, min(start, len(self.words) - 1))
        self.end = max(self.start, min(end, len(self.words) - 1))
        self.note_kind = note_kind
        self.editing_sentence_id = editing_sentence_id
        self.exact_translation: str | None = None
        self.exact_translation_for: str = ""
        self._edit_history: list[tuple[list[StripLine], int, int]] = []
        self._initial_bounds: tuple[int, int] = (self.start, self.end)
        self._source_sentence: SavedSentence | None = None
        self._fallback_only: bool = all(ln.from_sentence_fallback for ln in self.lines)
        self._load_before = load_before
        self._load_after = load_after
        self.version: int = 0
        self.ensure_context()

    def matches_initial_selection(self) -> bool:
        """Whether the current selection bounds match the initial Adjust bounds."""
        return (self.start, self.end) == self._initial_bounds

    @classmethod
    def from_saved_sentence(
        cls,
        lines: Sequence[StripLine],
        sentence: SavedSentence,
        *,
        load_before: LineLoader | None = None,
        load_after: LineLoader | None = None,
        clause_index: int | None = None,
        anchor_char: int | None = None,
    ) -> SaveStripState:
        """Restore exact word bounds for Adjust, or clause/whole line for older saves."""
        start_idx = 0
        end_idx = sum(len(ln.words) for ln in lines) - 1
        if not all(ln.from_sentence_fallback for ln in lines):
            by_id = {ln.line_id: ln for ln in lines}
            by_num = {ln.line_number: ln for ln in lines if ln.line_number is not None}
            start_line = (
                by_id.get(sentence.start_line_id)
                if sentence.start_line_id is not None
                else by_num.get(sentence.line_number)
                if sentence.line_number is not None
                else None
            )
            end_line = (
                by_id.get(sentence.end_line_id)
                if sentence.end_line_id is not None
                else start_line
            )
            has_words = (
                sentence.start_word_index is not None
                or sentence.end_word_index is not None
            )
            clause_bounds = (
                clause_word_bounds(
                    lines,
                    start_line.line_index,
                    clause_index=clause_index,
                    anchor_char=anchor_char,
                )
                if not has_words
                and start_line is not None
                and end_line is start_line
                and (clause_index is not None or anchor_char is not None)
                else None
            )
            if clause_bounds is not None:
                start_idx, end_idx = clause_bounds
            else:
                if start_line is not None and start_line.words:
                    ws = sentence.start_word_index
                    start_idx = start_line.words[
                        0 if ws is None else max(0, min(ws, len(start_line.words) - 1))
                    ].index
                if end_line is not None and end_line.words:
                    we = sentence.end_word_index
                    end_idx = end_line.words[
                        -1 if we is None else max(0, min(we, len(end_line.words) - 1))
                    ].index
        state = cls(
            lines,
            start_idx,
            max(start_idx, end_idx),
            note_kind="adjust",
            editing_sentence_id=sentence.id,
            load_before=load_before,
            load_after=load_after,
        )
        state._source_sentence = sentence
        return state

    @classmethod
    def from_char_selection(
        cls,
        lines: Sequence[StripLine],
        start_line_key: int,
        start_char: int,
        end_line_key: int,
        end_char: int,
        *,
        load_before: LineLoader | None = None,
        load_after: LineLoader | None = None,
    ) -> SaveStripState | None:
        """Map a character drag selection onto whole-word bounds in `lines`."""
        by_key = {ln.line_key: ln for ln in lines}
        first_line = by_key.get(start_line_key)
        last_line = by_key.get(end_line_key)
        if first_line is None or last_line is None:
            return None
        if first_line.line_index > last_line.line_index or (
            first_line.line_index == last_line.line_index and start_char > end_char
        ):
            first_line, last_line = last_line, first_line
            start_char, end_char = end_char, start_char

        if first_line is last_line and start_char == end_char:
            return None
        selected = [
            word
            for line in lines[first_line.line_index : last_line.line_index + 1]
            for word in line.words
            if (line is not first_line or word.char_end > start_char)
            and (line is not last_line or word.char_start < end_char)
        ]
        if not selected:
            return None
        return cls(
            lines,
            selected[0].index,
            selected[-1].index,
            note_kind="selection",
            load_before=load_before,
            load_after=load_after,
        )

    # -- navigation & handles -------------------------------------------------

    @property
    def start_word(self) -> StripWord:
        return self.words[self.start]

    @property
    def end_word(self) -> StripWord:
        return self.words[self.end]

    @property
    def caption_count(self) -> int:
        return self.end_word.line_index - self.start_word.line_index + 1

    @property
    def can_add_prev_line(self) -> bool:
        return self.start_word.line_index > 0 or self._load_before is not None

    @property
    def can_add_next_line(self) -> bool:
        return (
            self.end_word.line_index < len(self.lines) - 1
            or self._load_after is not None
        )

    def _prepend_lines(self, more: list[StripLine]) -> None:
        added_words = sum(len(ln.words) for ln in more)
        self.lines = [*more, *self.lines]
        self.start += added_words
        self.end += added_words
        self._initial_bounds = (
            self._initial_bounds[0] + added_words,
            self._initial_bounds[1] + added_words,
        )
        self._edit_history = [
            ([*more, *hist_lines], hs + added_words, he + added_words)
            for hist_lines, hs, he in self._edit_history
        ]
        self._rebuild_indices()

    def _append_lines(self, more: list[StripLine]) -> None:
        line_cursor, word_cursor = len(self.lines), len(self.words)
        appended: list[StripLine] = []
        for line in more:
            item = _reindex_line(line, line_cursor, word_cursor)
            word_cursor += len(item.words)
            appended.append(item)
            self.words.extend(item.words)
            line_cursor += 1
        self.lines.extend(appended)
        self._edit_history = [
            ([*hist_lines, *appended], hs, he)
            for hist_lines, hs, he in self._edit_history
        ]
        self.version += 1

    def ensure_context(self) -> bool:
        """Load 1 adjacent caption on each edge touched by the current selection."""
        loaded = False
        if self._load_before is not None and self.start_word.line_index == 0:
            more = self._load_before(1)
            if more:
                self._prepend_lines(more)
                loaded = True
            else:
                self._load_before = None
        if (
            self._load_after is not None
            and self.end_word.line_index == len(self.lines) - 1
        ):
            more = self._load_after(1)
            if more:
                self._append_lines(more)
                loaded = True
            else:
                self._load_after = None
        return loaded

    def context_range(self) -> tuple[int, int]:
        """Word index range showing selection + 1 greyed-out caption on each side."""
        ctx_first_line = max(0, self.start_word.line_index - 1)
        ctx_last_line = min(len(self.lines) - 1, self.end_word.line_index + 1)
        return (
            self.lines[ctx_first_line].words[0].index,
            self.lines[ctx_last_line].words[-1].index,
        )

    def _invalidate_exact_translation(self) -> None:
        if (
            self.exact_translation is not None
            and self.exact_translation_for != self.selected_original()
        ):
            self.exact_translation = None

    def _set_edge(self, attr: str, index: int, lo: int, hi: int) -> bool:
        clamped = max(lo, min(index, hi))
        if clamped == getattr(self, attr):
            return False
        setattr(self, attr, clamped)
        self._invalidate_exact_translation()
        return True

    def set_start(self, index: int) -> bool:
        return self._set_edge("start", index, 0, self.end)

    def set_end(self, index: int) -> bool:
        return self._set_edge("end", index, self.start, len(self.words) - 1)

    def move_start(self, delta: int) -> bool:
        if delta < 0 and self.start + delta < 0:
            self.ensure_context()
        changed = self.set_start(self.start + delta)
        if changed and delta < 0:
            self.ensure_context()
        return changed

    def move_end(self, delta: int) -> bool:
        if delta > 0 and self.end + delta >= len(self.words):
            self.ensure_context()
        changed = self.set_end(self.end + delta)
        if changed and delta > 0:
            self.ensure_context()
        return changed

    def _add_line(self, direction: int) -> bool:
        self.ensure_context()
        edge = self.start_word.line_index if direction < 0 else self.end_word.line_index
        target = edge + direction
        if not 0 <= target < len(self.lines):
            return False
        line = self.lines[target]
        changed = (
            self.set_start(line.words[0].index)
            if direction < 0
            else self.set_end(line.words[-1].index)
        )
        if changed:
            self.ensure_context()
        return changed

    def add_prev_line(self) -> bool:
        return self._add_line(-1)

    def add_next_line(self) -> bool:
        return self._add_line(1)

    # -- selection projection -------------------------------------------------

    def selected_words(self) -> tuple[StripWord, ...]:
        return tuple(self.words[self.start : self.end + 1])

    def touched_lines(self) -> tuple[StripLine, ...]:
        first_l = self.start_word.line_index
        last_l = self.end_word.line_index
        return tuple(self.lines[first_l : last_l + 1])

    def _line_slice_text(self, line: StripLine) -> str:
        chosen = [w for w in line.words if self.start <= w.index <= self.end]
        if not chosen:
            return ""
        first_c = chosen[0].char_start
        last_c = chosen[-1].char_end
        if 0 <= first_c < last_c <= len(line.original):
            return line.original[first_c:last_c].strip()
        return join_text(w.text for w in chosen)

    def selected_original(self) -> str:
        return join_text(self._line_slice_text(ln) for ln in self.touched_lines())

    def selected_heard_original(self) -> str:
        return join_text(
            ln.heard_original if ln.edited else self._line_slice_text(ln)
            for ln in self.touched_lines()
        )

    def clip_span(self) -> tuple[int, int] | None:
        """Exact recording span `[start_ms, end_ms]` of the selected words."""
        spans = []
        for word in self.selected_words():
            s, e = word.start_ms, word.end_ms
            if s is None or e is None or not 0 <= s < e:
                return None
            spans.append((s, e))
        return min(s for s, _ in spans), max(e for _, e in spans)

    def duration_ms(self) -> int | None:
        span = self.clip_span()
        return None if span is None else span[1] - span[0]

    def is_trimmed_or_joined(self) -> bool:
        if self.caption_count > 1:
            return True
        line = self.lines[self.start_word.line_index]
        if self.start > line.words[0].index or self.end < line.words[-1].index:
            return True
        return line.edited

    def set_exact_translation(self, for_original: str, translation: str) -> bool:
        if for_original != self.selected_original():
            return False
        self.exact_translation = translation
        self.exact_translation_for = for_original
        return True

    def translation_display(self) -> tuple[str, bool]:
        """Return `(translation_text, show_full_captions_note)`."""
        current = self.selected_original()
        if self.exact_translation is not None and self.exact_translation_for == current:
            return self.exact_translation, False
        full_trans = join_text(
            ln.translation for ln in self.touched_lines() if ln.translation
        )
        return full_trans, self.is_trimmed_or_joined() and bool(full_trans)

    # -- inline editing with word-time alignment & Undo -----------------------

    def _rebuild_indices(self) -> None:
        self.lines = reindex_strip_lines(self.lines)
        self.words = [w for line in self.lines for w in line.words]
        self.start = max(0, min(self.start, len(self.words) - 1))
        self.end = max(self.start, min(self.end, len(self.words) - 1))
        self.version += 1

    def apply_line_edit(
        self,
        line_index: int,
        new_original: str,
        new_translation: str | None = None,
    ) -> StripLine:
        """Update one line's text and re-align its words onto original times."""
        old_line = self.lines[line_index]
        cleaned_orig = new_original.strip() or old_line.heard_original
        cleaned_trans = (
            old_line.translation if new_translation is None else new_translation.strip()
        )
        # Remember relative selection positions before editing.
        sw, ew = self.start_word, self.end_word
        s_line_idx, s_word_idx = sw.line_index, sw.word_index
        e_line_idx, e_word_idx = ew.line_index, ew.word_index
        was_full_line_end = (
            e_line_idx == line_index and e_word_idx == len(old_line.words) - 1
        )

        new_words, heard_words = _build_line_words(
            line_index=line_index,
            line_id=old_line.line_id,
            line_key=old_line.line_key,
            original=cleaned_orig,
            heard_original=old_line.heard_original,
            words_json="",
            start_ms=old_line.start_ms,
            end_ms=old_line.end_ms,
            base_index=0,
            heard_words_override=old_line.heard_words,
        )
        heard_trans = (
            old_line.heard_translation
            if old_line.heard_translation or old_line.edited
            else old_line.translation
        )
        self.lines[line_index] = replace(
            old_line,
            original=cleaned_orig,
            translation=cleaned_trans,
            heard_translation=heard_trans,
            edited=cleaned_orig != old_line.heard_original
            or cleaned_trans != heard_trans,
            words=new_words,
            heard_words=heard_words,
        )
        self._rebuild_indices()
        # Re-anchor handles onto the same logical line/word positions.
        s_line, e_line = self.lines[s_line_idx], self.lines[e_line_idx]
        self.start = s_line.words[min(s_word_idx, len(s_line.words) - 1)].index
        end_at = -1 if was_full_line_end else min(e_word_idx, len(e_line.words) - 1)
        self.end = max(self.start, e_line.words[end_at].index)
        self._invalidate_exact_translation()
        return self.lines[line_index]

    def apply_selection_edit(
        self, new_original: str, new_translation: str | None = None
    ) -> list[StripLine]:
        """Apply an inline edit of the current selection to the underlying lines."""
        cleaned = new_original.strip()
        if not cleaned:
            return []
        self._edit_history.append((list(self.lines), self.start, self.end))
        touched = self.touched_lines()
        first, last = self.start_word, self.end_word
        raw_parts = (
            [cleaned]
            if len(touched) == 1
            else [p.strip() for p in cleaned.splitlines() if p.strip()]
        )
        if len(raw_parts) != len(touched):
            tokens = [tok for tok, _, _ in _tokenize_with_spans(cleaned)]
            counts = [
                max(1, sum(1 for w in ln.words if self.start <= w.index <= self.end))
                for ln in touched
            ]
            total, pos, raw_parts = sum(counts), 0, []
            for idx, count in enumerate(counts):
                if idx == len(counts) - 1:
                    chunk = tokens[pos:]
                else:
                    take = max(1, round(len(tokens) * count / total))
                    chunk, pos = tokens[pos : pos + take], pos + take
                raw_parts.append(
                    join_text(chunk) if chunk else self._line_slice_text(touched[idx])
                )

        joined_trans = join_text(ln.translation for ln in touched if ln.translation)
        if new_translation is None or new_translation.strip() == joined_trans:
            trans_parts = [ln.translation for ln in touched]
        else:
            split_t = [p.strip() for p in new_translation.splitlines() if p.strip()]
            trans_parts = (
                split_t
                if len(split_t) == len(touched)
                else [new_translation.strip(), *[""] * (len(touched) - 1)]
            )

        for line, piece, trans in zip(touched, raw_parts, trans_parts, strict=True):
            i = line.line_index
            prefix = (
                line.original[: first.char_start].lstrip()
                if i == first.line_index
                else ""
            )
            suffix = (
                line.original[last.char_end :].rstrip() if i == last.line_index else ""
            )
            updated = self.apply_line_edit(i, prefix + piece + suffix, trans)
            # Keep the selected speech when a correction adds or removes words.
            words = list(updated.words)
            if i == first.line_index:
                start = next(w for w in words if w.char_end > len(prefix))
                self.start = start.index
                words[start.word_index] = replace(start, start_ms=first.start_ms)
            if i == last.line_index:
                end = next(
                    w
                    for w in reversed(words)
                    if w.char_start < len(prefix) + len(piece)
                )
                self.end = end.index
                words[end.word_index] = replace(end, end_ms=last.end_ms)
            self.lines[i] = replace(updated, words=tuple(words))
        self._rebuild_indices()
        return list(self.touched_lines())

    @property
    def can_undo_edit(self) -> bool:
        return bool(self._edit_history)

    def undo_edit(self) -> list[StripLine]:
        """Revert the last inline edit in the strip and return every restored line."""
        if not self._edit_history:
            return []
        before_by_key = {ln.line_key: ln for ln in self.lines}
        self.lines, self.start, self.end = self._edit_history.pop()
        self._rebuild_indices()
        self._invalidate_exact_translation()
        return [
            ln
            for ln in self.lines
            if (prev := before_by_key.get(ln.line_key)) is None
            or (ln.original, ln.translation, ln.edited)
            != (prev.original, prev.translation, prev.edited)
        ]

    # -- save payload ---------------------------------------------------------

    def build_save_payload(self) -> StripSavePayload:
        touched = self.touched_lines()
        original = self.selected_original()
        translation, _ = self.translation_display()

        def heard_trans_of(ln: StripLine) -> str:
            return (
                ln.heard_translation
                if ln.heard_translation or ln.edited
                else ln.translation
            )

        trans_overridden = (
            self.exact_translation is not None
            and self.exact_translation_for == original
            and translation != join_text(heard_trans_of(ln) for ln in touched)
        )
        parts = [
            SentencePart(
                original=ln.heard_original
                if (ln.edited or keep_links)
                else self._line_slice_text(ln),
                translation=heard_trans_of(ln),
                links=ln.links if keep_links else (),
                speaker=ln.speaker,
            )
            for ln in touched
            for keep_links in (
                bool(ln.words)
                and self.start <= ln.words[0].index
                and self.end >= ln.words[-1].index
                and not ln.edited
                and not trans_overridden,
            )
        ]
        src = self._source_sentence
        use_fallback = (
            self._fallback_only and src is not None and self.matches_initial_selection()
        )
        if use_fallback and src is not None and src.parts:
            parts = list(src.parts)
        heard = join_text(p.original for p in parts)
        first = touched[0]
        span = self.clip_span()
        start_line_id, start_word_index = (
            self.start_word.line_id,
            self.start_word.word_index,
        )
        end_line_id, end_word_index = self.end_word.line_id, self.end_word.word_index
        clip_start_ms, clip_end_ms = span if span is not None else (None, None)
        if use_fallback and src is not None:
            start_line_id = (
                src.start_line_id if src.start_line_id is not None else start_line_id
            )
            start_word_index = (
                src.start_word_index
                if src.start_word_index is not None
                else start_word_index
            )
            end_line_id = (
                src.end_line_id if src.end_line_id is not None else end_line_id
            )
            end_word_index = (
                src.end_word_index if src.end_word_index is not None else end_word_index
            )
            if clip_start_ms is None and clip_end_ms is None:
                clip_start_ms, clip_end_ms = src.clip_start_ms, src.clip_end_ms
        captions = tuple(
            dict.fromkeys(
                (ln.source_id, ln.caption_id)
                for ln in touched
                if ln.source_id and ln.caption_id
            )
        )
        return StripSavePayload(
            parts=tuple(parts),
            original=original,
            translation=translation,
            language=first.language,
            translation_language=first.translation_language,
            session_id=first.session_id,
            line_number=first.line_number,
            start_line_id=start_line_id,
            start_word_index=start_word_index,
            end_line_id=end_line_id,
            end_word_index=end_word_index,
            clip_start_ms=clip_start_ms,
            clip_end_ms=clip_end_ms,
            edited_text=original if original != heard else None,
            captions=captions,
            editing_sentence_id=self.editing_sentence_id,
        )
