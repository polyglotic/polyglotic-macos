"""Windowed lazy caption loading for the Save Strip (plain Python, no Qt)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.save_strip import (
    MAX_AUTO_SENTENCE_CAPTIONS,
    SaveStripState,
    StripLine,
    can_join_strip_lines,
    reindex_strip_lines,
    sentence_bounds,
)
from polyglotic_desktop.ui_next.views.save_strip_lines import _ends_sentence


class LazyStripWindow[RawT]:
    """Convert only the target caption slice initially, loading neighbours on demand."""

    def __init__(
        self,
        raw_items: Sequence[RawT],
        convert: Callable[[RawT], StripLine | None],
    ) -> None:
        self._raw = raw_items
        self._convert = convert
        self._left = self._right = 0

    def take_before(self, count: int = 1) -> list[StripLine]:
        found: list[StripLine] = []
        while self._left > 0 and len(found) < count:
            self._left -= 1
            if (item := self._convert(self._raw[self._left])) is not None:
                found.append(item)
        found.reverse()
        return found

    def take_after(self, count: int = 1) -> list[StripLine]:
        found: list[StripLine] = []
        total = len(self._raw)
        while self._right < total and len(found) < count:
            item = self._convert(self._raw[self._right])
            self._right += 1
            if item is not None:
                found.append(item)
        return found

    def build_for_anchor(self, anchor_idx: int) -> SaveStripState | None:
        if not self._raw:
            return None
        idx = max(0, min(anchor_idx, len(self._raw) - 1))
        center = self._convert(self._raw[idx])
        if center is None:
            for probe in range(len(self._raw) - 1, -1, -1):
                if (
                    probe != idx
                    and (center := self._convert(self._raw[probe])) is not None
                ):
                    idx = probe
                    break
        if center is None:
            return None
        self._left, self._right = idx, idx + 1
        loaded, anchor_pos = [center], 0
        max_step = MAX_AUTO_SENTENCE_CAPTIONS.value
        cur, steps = center, 0
        while steps < max_step and (batch := self.take_before(1)):
            prev_line = batch[0]
            loaded.insert(0, prev_line)
            anchor_pos += 1
            if (
                _ends_sentence(prev_line.words[-1].text)
                or not can_join_strip_lines(prev_line, cur)
                or any(_ends_sentence(w.text) for w in prev_line.words)
            ):
                break
            cur, steps = prev_line, steps + 1
        cur, steps = center, 0
        while (
            not _ends_sentence(cur.words[-1].text)
            and steps < max_step
            and (batch := self.take_after(1))
        ):
            nxt_line = batch[0]
            loaded.append(nxt_line)
            if not can_join_strip_lines(cur, nxt_line) or any(
                _ends_sentence(w.text) for w in nxt_line.words
            ):
                break
            cur, steps = nxt_line, steps + 1
        indexed = reindex_strip_lines(loaded)
        start, end = sentence_bounds(indexed, anchor_pos)
        return SaveStripState(
            indexed,
            start,
            end,
            load_before=self.take_before,
            load_after=self.take_after,
        )

    def build_range(self, lo_idx: int, hi_idx: int) -> list[StripLine]:
        if not self._raw:
            return []
        lo = max(0, min(lo_idx, len(self._raw) - 1))
        hi = max(lo, min(hi_idx, len(self._raw) - 1))
        self._left, self._right = lo, hi + 1
        return reindex_strip_lines(
            [
                item
                for raw in self._raw[lo : hi + 1]
                if (item := self._convert(raw)) is not None
            ]
        )


def lazy_selection(
    lazy: LazyStripWindow[Any],
    index_by_key: dict[int, int],
    total: int,
    line_key: int | None,
    char_selection: tuple[int, int, int, int] | None,
) -> SaveStripState | None:
    """Build a windowed `SaveStripState` for a clicked line or dragged character range."""
    if not total:
        return None
    if char_selection is not None:
        s_idx = index_by_key.get(char_selection[0])
        e_idx = index_by_key.get(char_selection[2])
        if s_idx is None or e_idx is None:
            return None
        lo, hi = (s_idx, e_idx) if s_idx <= e_idx else (e_idx, s_idx)
        strip_lines = lazy.build_range(lo, hi)
        if not strip_lines:
            return None
        return SaveStripState.from_char_selection(
            strip_lines,
            *char_selection,
            load_before=lazy.take_before,
            load_after=lazy.take_after,
        )
    anchor_idx = (
        index_by_key.get(line_key, total - 1) if line_key is not None else total - 1
    )
    return lazy.build_for_anchor(anchor_idx)


def sentence_raw_range(
    raw_lines: Sequence[Line],
    sentence: SavedSentence,
    adjust: Line,
    *,
    raw_for: Callable[[int], Line],
    line_for: Callable[[str], LineRef | None],
) -> tuple[int, int]:
    """Locate the raw-line index span covering a saved sentence without archive I/O."""
    start_idx = end_idx = adjust_idx = None
    for idx, ln in enumerate(raw_lines):
        if ln.key == adjust.key:
            adjust_idx = idx
        raw = raw_for(ln.key)
        ref = line_for(raw.caption_id) if raw.caption_id else None
        line_id = (
            str(ref.line_number) if ref is not None else str(raw.caption_id or raw.key)
        )
        if sentence.start_line_id is not None:
            if line_id == sentence.start_line_id:
                start_idx = idx
        elif (
            sentence.line_number is not None
            and ref is not None
            and ref.line_number == sentence.line_number
        ):
            start_idx = idx
        if sentence.end_line_id is not None and line_id == sentence.end_line_id:
            end_idx = idx
    if start_idx is not None:
        hi = end_idx if end_idx is not None else start_idx
        return (start_idx, hi) if start_idx <= hi else (hi, start_idx)
    if adjust_idx is not None:
        return adjust_idx, adjust_idx
    return 0, len(raw_lines) - 1
