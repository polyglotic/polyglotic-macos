"""Plain-Python state machine and sentence-boundary growth for 3055: The Save Strip."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from polyglotic_desktop.core.learning.sentences import (
    SavedSentence,
    SentenceId,
    SentencePart,
)
from polyglotic_desktop.core.listening.history import join_text
from polyglotic_desktop.ui_next.views.save_strip_lines import (
    EXACT_TRANSLATE_CAPABILITY,
    MAX_AUTO_SENTENCE_CAPTIONS,
    SENTENCE_PAUSE_GAP_MS,
    StripLine,
    StripSavePayload,
    StripWord,
    _build_line_words,
    _ends_sentence,
    _tokenize_with_spans,
    align_edited_words,
    build_strip_lines_from_caption_lines,
    build_strip_lines_from_sentence,
    build_strip_lines_from_session,
)

__all__ = [
    "EXACT_TRANSLATE_CAPABILITY",
    "MAX_AUTO_SENTENCE_CAPTIONS",
    "SENTENCE_PAUSE_GAP_MS",
    "SaveStripState",
    "StripLine",
    "StripSavePayload",
    "StripWord",
    "align_edited_words",
    "build_strip_lines_from_caption_lines",
    "build_strip_lines_from_sentence",
    "build_strip_lines_from_session",
    "sentence_bounds",
]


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


def sentence_bounds(
    lines: Sequence[StripLine],
    anchor_line_index: int,
    *,
    pause_gap_ms: int | None = None,
) -> tuple[int, int]:
    """Grow from `anchor_line_index` to the whole sentence across captions.

    Uses sentence-ending punctuation where present, and `SENTENCE_PAUSE_GAP_MS`
    (RULES #40) when captions have no end punctuation.
    """
    if not lines:
        raise ValueError("no strip lines")
    anchor_idx = max(0, min(anchor_line_index, len(lines) - 1))
    gap_limit = SENTENCE_PAUSE_GAP_MS.value if pause_gap_ms is None else pause_gap_ms
    max_step = MAX_AUTO_SENTENCE_CAPTIONS.value

    start_word = lines[anchor_idx].words[0].index
    end_word = lines[anchor_idx].words[-1].index

    # Grow backward while previous caption is same speaker, no end punctuation,
    # and pause gap is below threshold.
    cur = anchor_idx
    steps = 0
    while cur > 0 and steps < max_step:
        prev_line = lines[cur - 1]
        cur_line = lines[cur]
        if prev_line.speaker != cur_line.speaker:
            break
        if (
            prev_line.language
            and cur_line.language
            and prev_line.language != cur_line.language
        ):
            break
        if _ends_sentence(prev_line.words[-1].text):
            break
        gap = _gap_between(prev_line, cur_line)
        if gap is not None and gap >= gap_limit:
            break
        # Walk backward within prev_line until hitting an internal sentence end.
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

    # Grow forward while current caption does not end with sentence punctuation.
    cur = anchor_idx
    steps = 0
    while (
        not _ends_sentence(lines[cur].words[-1].text)
        and cur + 1 < len(lines)
        and steps < max_step
    ):
        cur_line = lines[cur]
        nxt_line = lines[cur + 1]
        if nxt_line.speaker != cur_line.speaker:
            break
        if (
            nxt_line.language
            and cur_line.language
            and nxt_line.language != cur_line.language
        ):
            break
        gap = _gap_between(cur_line, nxt_line)
        if gap is not None and gap >= gap_limit:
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
        exact_translation_supported: bool = False,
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
        self.exact_translation_supported = exact_translation_supported
        self.exact_translation: str | None = None
        self.exact_translation_for: str = ""
        self._edit_history: list[list[StripLine]] = []
        self._initial_bounds: tuple[int, int] = (self.start, self.end)
        self._source_sentence: SavedSentence | None = None
        self._fallback_only: bool = all(ln.from_sentence_fallback for ln in self.lines)

    def matches_initial_selection(self) -> bool:
        """Whether the current selection bounds match the initial Adjust bounds."""
        return (self.start, self.end) == self._initial_bounds

    @classmethod
    def from_bounds(
        cls,
        lines: Sequence[StripLine],
        start: int,
        end: int,
        *,
        note_kind: str = "whole_sentence",
        editing_sentence_id: SentenceId | None = None,
        exact_translation_supported: bool = False,
    ) -> SaveStripState:
        return cls(
            lines,
            start,
            end,
            note_kind=note_kind,
            editing_sentence_id=editing_sentence_id,
            exact_translation_supported=exact_translation_supported,
        )

    @classmethod
    def from_saved_sentence(
        cls,
        lines: Sequence[StripLine],
        sentence: SavedSentence,
        *,
        exact_translation_supported: bool = False,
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
            exact_translation_supported=exact_translation_supported,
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
        exact_translation_supported: bool = False,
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

        start_word = first_line.words[0]
        for w in first_line.words:
            if w.char_end > start_char:
                start_word = w
                break
        end_word = last_line.words[-1]
        for w in reversed(last_line.words):
            if w.char_start < max(end_char, w.char_start + 1) and w.char_start <= max(
                0, end_char - 1
            ):
                end_word = w
                break
        if end_word.index < start_word.index:
            end_word = start_word
        return cls(
            lines,
            start_word.index,
            end_word.index,
            note_kind="selection",
            exact_translation_supported=exact_translation_supported,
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
        return self.start_word.line_index > 0

    @property
    def can_add_next_line(self) -> bool:
        return self.end_word.line_index < len(self.lines) - 1

    def context_range(self) -> tuple[int, int]:
        """Word index range showing selection + 1 greyed-out caption on each side."""
        ctx_first_line = max(0, self.start_word.line_index - 1)
        ctx_last_line = min(len(self.lines) - 1, self.end_word.line_index + 1)
        return (
            self.lines[ctx_first_line].words[0].index,
            self.lines[ctx_last_line].words[-1].index,
        )

    def _invalidate_exact_translation(self) -> None:
        if self.exact_translation_for != self.selected_original():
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
        return self.set_start(self.start + delta)

    def move_end(self, delta: int) -> bool:
        return self.set_end(self.end + delta)

    def add_prev_line(self) -> bool:
        if not self.can_add_prev_line:
            return False
        prev_line = self.lines[self.start_word.line_index - 1]
        return self.set_start(prev_line.words[0].index)

    def add_next_line(self) -> bool:
        if not self.can_add_next_line:
            return False
        nxt_line = self.lines[self.end_word.line_index + 1]
        return self.set_end(nxt_line.words[-1].index)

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
        cursor = 0
        rebuilt_lines: list[StripLine] = []
        rebuilt_words: list[StripWord] = []
        for idx, line in enumerate(self.lines):
            new_words = tuple(
                replace(w, index=cursor + w_idx, line_index=idx, word_index=w_idx)
                for w_idx, w in enumerate(line.words)
            )
            cursor += len(new_words)
            rebuilt_lines.append(replace(line, line_index=idx, words=new_words))
            rebuilt_words.extend(new_words)
        self.lines = rebuilt_lines
        self.words = rebuilt_words
        self.start = max(0, min(self.start, len(self.words) - 1))
        self.end = max(self.start, min(self.end, len(self.words) - 1))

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
        self._edit_history.append(list(self.lines))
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

        for idx, (line, piece, trans) in enumerate(
            zip(touched, raw_parts, trans_parts, strict=True)
        ):
            chosen = [w for w in line.words if self.start <= w.index <= self.end]
            prefix = line.original[: chosen[0].char_start] if idx == 0 else ""
            suffix = (
                line.original[chosen[-1].char_end :] if idx == len(touched) - 1 else ""
            )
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
        previous = self._edit_history.pop()
        self.lines = previous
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
