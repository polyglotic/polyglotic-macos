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
    build_strip_lines_from_caption_lines,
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
    "build_strip_lines_from_caption_lines",
    "build_strip_lines_from_sentence",
    "build_strip_lines_from_session",
    "can_join_strip_lines",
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


def reindex_strip_lines(lines: Sequence[StripLine]) -> list[StripLine]:
    """Assign sequential `line_index` and global `word.index` across `lines`."""
    cursor = 0
    rebuilt: list[StripLine] = []
    for idx, line in enumerate(lines):
        new_words = tuple(
            replace(w, index=cursor + w_idx, line_index=idx, word_index=w_idx)
            for w_idx, w in enumerate(line.words)
        )
        cursor += len(new_words)
        rebuilt.append(replace(line, line_index=idx, words=new_words))
    return rebuilt


def sentence_bounds(
    lines: Sequence[StripLine],
    anchor_line_index: int,
) -> tuple[int, int]:
    """Grow from `anchor_line_index` to the whole sentence across captions.

    Uses sentence-ending punctuation where present, and `SENTENCE_PAUSE_GAP_MS`
    when captions have no end punctuation.
    """
    if not lines:
        raise ValueError("no strip lines")
    anchor_idx = max(0, min(anchor_line_index, len(lines) - 1))
    max_step = MAX_AUTO_SENTENCE_CAPTIONS.value

    start_word = lines[anchor_idx].words[0].index
    end_word = lines[anchor_idx].words[-1].index

    cur = anchor_idx
    steps = 0
    while cur > 0 and steps < max_step:
        prev_line = lines[cur - 1]
        cur_line = lines[cur]
        if _ends_sentence(prev_line.words[-1].text) or not can_join_strip_lines(
            prev_line, cur_line
        ):
            break
        found_internal = False
        for w in reversed(prev_line.words):
            if _ends_sentence(w.text):
                start_word = w.index + 1
                found_internal = True
                break
        if found_internal:
            break
        start_word = prev_line.words[0].index
        cur -= 1
        steps += 1

    cur = anchor_idx
    steps = 0
    while (
        not _ends_sentence(lines[cur].words[-1].text)
        and cur + 1 < len(lines)
        and steps < max_step
    ):
        cur_line = lines[cur]
        nxt_line = lines[cur + 1]
        if not can_join_strip_lines(cur_line, nxt_line):
            break
        found_end = False
        for w in nxt_line.words:
            end_word = w.index
            if _ends_sentence(w.text):
                found_end = True
                break
        if found_end:
            break
        cur += 1
        steps += 1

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
    ) -> SaveStripState:
        """Restore exact word bounds for Adjust, or whole line for older saves."""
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
            if start_line is not None and start_line.words:
                w_start = (
                    max(0, min(sentence.start_word_index, len(start_line.words) - 1))
                    if sentence.start_word_index is not None
                    else 0
                )
                start_idx = start_line.words[w_start].index
            if end_line is not None and end_line.words:
                w_end = (
                    max(0, min(sentence.end_word_index, len(end_line.words) - 1))
                    if sentence.end_word_index is not None
                    else len(end_line.words) - 1
                )
                end_idx = end_line.words[w_end].index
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
        line_cursor = len(self.lines)
        word_cursor = len(self.words)
        appended: list[StripLine] = []
        for line in more:
            new_words = tuple(
                replace(
                    w,
                    index=word_cursor + w_idx,
                    line_index=line_cursor,
                    word_index=w_idx,
                )
                for w_idx, w in enumerate(line.words)
            )
            word_cursor += len(new_words)
            appended.append(replace(line, line_index=line_cursor, words=new_words))
            self.words.extend(new_words)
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

    def set_start(self, index: int) -> bool:
        clamped = max(0, min(index, self.end))
        if clamped == self.start:
            return False
        self.start = clamped
        self._invalidate_exact_translation()
        return True

    def set_end(self, index: int) -> bool:
        clamped = max(self.start, min(index, len(self.words) - 1))
        if clamped == self.end:
            return False
        self.end = clamped
        self._invalidate_exact_translation()
        return True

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

    def add_prev_line(self) -> bool:
        self.ensure_context()
        if self.start_word.line_index == 0:
            return False
        prev_line = self.lines[self.start_word.line_index - 1]
        changed = self.set_start(prev_line.words[0].index)
        if changed:
            self.ensure_context()
        return changed

    def add_next_line(self) -> bool:
        self.ensure_context()
        if self.end_word.line_index >= len(self.lines) - 1:
            return False
        nxt_line = self.lines[self.end_word.line_index + 1]
        changed = self.set_end(nxt_line.words[-1].index)
        if changed:
            self.ensure_context()
        return changed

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
        pieces: list[str] = []
        for ln in self.touched_lines():
            if not ln.edited:
                pieces.append(self._line_slice_text(ln))
            else:
                pieces.append(ln.heard_original)
        return join_text(pieces)

    def clip_span(self) -> tuple[int, int] | None:
        """Exact recording span `[start_ms, end_ms]` of the selected words."""
        selected = self.selected_words()
        starts = [w.start_ms for w in selected if w.start_ms is not None]
        ends = [w.end_ms for w in selected if w.end_ms is not None]
        if not starts or not ends:
            return None
        s_ms = starts[0]
        e_ms = ends[-1]
        if e_ms <= s_ms:
            return None
        return s_ms, e_ms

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
        start_line_idx = self.start_word.line_index
        start_word_idx = self.start_word.word_index
        end_line_idx = self.end_word.line_index
        end_word_idx = self.end_word.word_index
        was_full_line_end = (
            end_line_idx == line_index and end_word_idx == len(old_line.words) - 1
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
        updated = replace(
            old_line,
            original=cleaned_orig,
            translation=cleaned_trans,
            heard_translation=heard_trans,
            edited=(
                cleaned_orig != old_line.heard_original or cleaned_trans != heard_trans
            ),
            words=new_words,
            heard_words=heard_words,
        )
        self.lines[line_index] = updated
        self._rebuild_indices()

        # Re-anchor handles onto the same logical line/word positions.
        s_line = self.lines[start_line_idx]
        e_line = self.lines[end_line_idx]
        self.start = s_line.words[min(start_word_idx, len(s_line.words) - 1)].index
        if was_full_line_end:
            self.end = e_line.words[-1].index
        else:
            self.end = e_line.words[min(end_word_idx, len(e_line.words) - 1)].index
        self.end = max(self.start, self.end)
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
        changed: list[StripLine] = []
        if len(touched) == 1:
            line = touched[0]
            chosen = [w for w in line.words if self.start <= w.index <= self.end]
            prefix = line.original[: chosen[0].char_start]
            suffix = line.original[chosen[-1].char_end :]
            combined = f"{prefix}{cleaned}{suffix}".strip()
            updated = self.apply_line_edit(
                line.line_index,
                combined,
                new_translation if new_translation is not None else line.translation,
            )
            # Re-select the edited range inside this line.
            prefix_tokens = _tokenize_with_spans(prefix.strip())
            edited_tokens = _tokenize_with_spans(cleaned)
            s_idx = min(len(prefix_tokens), len(updated.words) - 1)
            e_idx = min(
                max(s_idx, s_idx + max(1, len(edited_tokens)) - 1),
                len(updated.words) - 1,
            )
            self.start = updated.words[s_idx].index
            self.end = updated.words[e_idx].index
            changed.append(updated)
            return changed

        # Multi-line edit: split by explicit newlines if given, else distribute by words.
        raw_parts = [p.strip() for p in cleaned.splitlines() if p.strip()]
        if len(raw_parts) != len(touched):
            all_tokens = [tok for tok, _, _ in _tokenize_with_spans(cleaned)]
            orig_counts = [
                max(1, sum(1 for w in ln.words if self.start <= w.index <= self.end))
                for ln in touched
            ]
            total_orig = sum(orig_counts)
            raw_parts = []
            pos = 0
            for idx, count in enumerate(orig_counts):
                if idx == len(orig_counts) - 1:
                    chunk = all_tokens[pos:]
                else:
                    take = max(1, round(len(all_tokens) * count / total_orig))
                    chunk = all_tokens[pos : pos + take]
                    pos += take
                raw_parts.append(join_text(chunk) if chunk else touched[idx].original)

        current_joined_trans = join_text(
            ln.translation for ln in touched if ln.translation
        )
        if new_translation is None or new_translation.strip() == current_joined_trans:
            trans_parts = [ln.translation for ln in touched]
        else:
            split_trans = [p.strip() for p in new_translation.splitlines() if p.strip()]
            if len(split_trans) == len(touched):
                trans_parts = split_trans
            else:
                trans_parts = [new_translation.strip()] + [""] * (len(touched) - 1)

        first_chosen = [
            w for w in touched[0].words if self.start <= w.index <= self.end
        ]
        last_chosen = [
            w for w in touched[-1].words if self.start <= w.index <= self.end
        ]
        first_prefix = (
            touched[0].original[: first_chosen[0].char_start] if first_chosen else ""
        )
        last_suffix = (
            touched[-1].original[last_chosen[-1].char_end :] if last_chosen else ""
        )
        for idx, (line, piece, trans) in enumerate(
            zip(touched, raw_parts, trans_parts, strict=True)
        ):
            prefix = first_prefix if idx == 0 else ""
            suffix = last_suffix if idx == len(touched) - 1 else ""
            combined = f"{prefix}{piece}{suffix}".strip()
            updated = self.apply_line_edit(
                line.line_index,
                combined,
                trans,
            )
            changed.append(updated)
        return changed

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
        parts: list[SentencePart] = []
        for ln in touched:
            slice_orig = self._line_slice_text(ln)
            heard_slice = ln.heard_original if ln.edited else slice_orig
            heard_trans = (
                ln.heard_translation
                if ln.heard_translation or ln.edited
                else ln.translation
            )
            parts.append(
                SentencePart(
                    original=heard_slice,
                    translation=heard_trans,
                    links=ln.links if not self.is_trimmed_or_joined() else (),
                    speaker=ln.speaker,
                )
            )
        original = self.selected_original()
        translation, _ = self.translation_display()
        src = self._source_sentence
        if (
            self._fallback_only
            and src is not None
            and self.matches_initial_selection()
            and src.parts
        ):
            parts = list(src.parts)
        heard = join_text(p.original for p in parts)
        edited_text = original if original != heard else None
        first = touched[0]
        span = self.clip_span()
        start_line_id = self.start_word.line_id
        start_word_index = self.start_word.word_index
        end_line_id = self.end_word.line_id
        end_word_index = self.end_word.word_index
        clip_start_ms = span[0] if span is not None else None
        clip_end_ms = span[1] if span is not None else None
        if self._fallback_only and src is not None and self.matches_initial_selection():
            if src.start_line_id is not None:
                start_line_id = src.start_line_id
            if src.start_word_index is not None:
                start_word_index = src.start_word_index
            if src.end_line_id is not None:
                end_line_id = src.end_line_id
            if src.end_word_index is not None:
                end_word_index = src.end_word_index
            if clip_start_ms is None and clip_end_ms is None:
                clip_start_ms = src.clip_start_ms
                clip_end_ms = src.clip_end_ms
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
            edited_text=edited_text,
            captions=captions,
            editing_sentence_id=self.editing_sentence_id,
        )
