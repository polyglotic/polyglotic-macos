"""An attached side panel's view of the current session."""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import accumulate
from math import ceil
from operator import itemgetter
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import LineRef, SessionIndex, SessionLine
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.contrast import (
    AA_TEXT,
    _mix,
    luminance,
    readable_on,
)
from polyglotic_desktop.ui_next.views.panel_placement import docked_panel_opacity
from polyglotic_desktop.ui_next.views.scroll import Scroll
from polyglotic_desktop.ui_next.views.sentences import SavedKey, saved_key
from polyglotic_desktop.ui_next.views.transcript import (
    Transcript,
    TranscriptEdit,
    match_edit,
)

if TYPE_CHECKING:
    from polyglotic_desktop.app.transcript_player import RecordedSession, TimedLine
    from polyglotic_desktop.ui_next.views.caption_window import CaptionLook


@dataclass(frozen=True, slots=True)
class DockedGlassPalette:
    """Option A 'one piece of glass' tokens derived from CaptionLook."""

    background: str
    opacity: float
    light: bool
    text: str
    translation: str
    dim: str
    faint: str
    accent: str
    accent_text: str
    focus: str
    track_color: str
    shade: str

    def tint(self, dark_alpha: float, light_alpha: float | None = None) -> str:
        alpha = light_alpha if (self.light and light_alpha is not None) else dark_alpha
        return f"rgba({self.shade},{alpha:.2f})"


def docked_glass_palette(look: CaptionLook) -> DockedGlassPalette:
    """Contrast-safe docked glass tokens matching `look` at or above the opacity floor."""
    opacity = docked_panel_opacity(look)
    bg = look.background
    light = luminance(bg) > 0.5
    worst_under = _mix("#000000" if light else "#ffffff", bg, opacity)
    return DockedGlassPalette(
        background=bg,
        opacity=opacity,
        light=light,
        text=readable_on(look.original, worst_under, AA_TEXT),
        translation=readable_on(look.translation, worst_under, AA_TEXT),
        dim=readable_on("#323845" if light else "#d2d8e4", worst_under, AA_TEXT),
        faint=readable_on("#404756" if light else "#bcc5d4", worst_under, AA_TEXT),
        accent="#1d2430" if light else "#e9ecf1",
        accent_text="#ffffff" if light else "#11151d",
        focus="#7b4fd6" if light else "#ff8fbe",
        track_color="#9da6b5" if light else "#4c566a",
        shade="20,24,32" if light else "255,255,255",
    )


type PanelSources = dict[SourceId, tuple[SourceLabel, Transcript]]
type Coverage = dict[SourceId, tuple[tuple[float, float], ...]]


def recording_snapshot(
    sources: tuple[tuple[SourceId, str], ...],
    read: Callable[[str, SourceId], RecordedSession | None],
) -> tuple[RecordedSession, Coverage] | None:
    """Mix on History's clock, preserving each input's coverage for captions."""
    from polyglotic_desktop.app.transcript_player import RecordedSession

    parts = {source: part for source, sid in sources if (part := read(sid, source))}
    if not parts:
        return None
    coverage = {source: tuple(part.recorded_ranges()) for source, part in parts.items()}
    audio = next(iter(parts.values()))
    if len(parts) > 1:
        audio = RecordedSession(
            tuple(stretch for part in parts.values() for stretch in part.stretches),
            audio.output_rate,
            has_history_timing=True,
        )
    return audio, coverage


class RecordingCaptions:
    """Index the visible transcript by History time, off the playhead's hot path."""

    def __init__(self) -> None:
        self._lines: tuple[Line, ...] = ()
        self._ranges: Coverage = {}
        self._latest_end: list[int] = []
        self._rows: dict[LineRef, SessionLine] = {}
        self._ordered: list[tuple[int, int, Line, SessionLine]] = []
        self._timing: tuple[int, TimedLine] | None = None

    def refresh(
        self,
        lines: tuple[Line, ...],
        line_for: Callable[[CaptionId], LineRef | None],
        archive: SessionIndex,
        sessions: dict[SourceId, str],
        ranges: Coverage,
    ) -> list[tuple[int, int]] | None:
        if lines is self._lines and ranges == self._ranges:
            return None
        refs = {
            ref: line
            for line in lines
            if not line.live
            and (ref := line_for(line.caption_id)) is not None
            and sessions.get(line.source) == ref.session_id
        }
        missing = [ref for ref in refs if ref not in self._rows]
        if missing:
            for found in archive.lines_for_refs(missing):
                self._rows[LineRef(found.session_id, found.number)] = found
        self._ordered.clear()
        jumps = []
        for ref, line in refs.items():
            row = self._rows.get(ref)
            if row is None or row.start_ms is None or row.end_ms is None:
                continue
            # Coverage is merged and sorted per input. Index only audible
            # portions, with one jump per caption even if it spans a pause.
            spans = ranges.get(line.source, ())
            i = bisect_right(spans, row.start_ms, key=itemgetter(1))
            first = True
            while i < len(spans) and spans[i][0] < row.end_ms:
                start = max(row.start_ms, ceil(spans[i][0]))
                end = min(row.end_ms, ceil(spans[i][1]))
                if start < end:
                    self._ordered.append((start, end, line, row))
                    if first:
                        jumps.append((start, row.end_ms))
                        first = False
                i += 1
        self._ordered.sort(key=itemgetter(0))
        self._latest_end = list(accumulate((item[1] for item in self._ordered), max))
        # A newly finished caption can precede its queued History write.
        if refs.keys() <= self._rows.keys():
            self._lines, self._ranges = lines, ranges
        self._timing = None
        return jumps

    def saved_positions(self, is_saved: Callable[[Line], bool]) -> tuple[int, ...]:
        """Return sorted start times (ms) for bookmarked lines present in audio."""
        return tuple(
            sorted(
                {start for start, _end, line, _row in self._ordered if is_saved(line)}
            )
        )

    def _index(self, position: int) -> int:
        latest = bisect_right(self._ordered, position, key=itemgetter(0)) - 1
        # When a short interruption ends, resume the still-speaking line.
        i = latest
        while i >= 0 and self._latest_end[i] > position:
            if self._ordered[i][1] > position:
                return i
            i -= 1
        return latest

    def nearest(self, position: int) -> Line | None:
        if not self._ordered:
            return None
        i = max(0, self._index(position))
        if (
            position >= self._ordered[i][1]
            and i + 1 < len(self._ordered)
            and (position - self._ordered[i][1] > self._ordered[i + 1][0] - position)
        ):
            i += 1
        return self._ordered[i][2]

    def at(self, position: int) -> tuple[Line, tuple[int, int] | None] | None:
        from polyglotic_desktop.app.transcript_player import current_word
        from polyglotic_desktop.ui_next.views.karaoke import saved_sentence_timings

        i = self._index(position)
        if i < 0:
            return None
        start, end, line, row = self._ordered[i]
        if position >= end or not line.rows:
            return None
        if self._timing is None or self._timing[0] != i:
            self._timing = (
                i,
                saved_sentence_timings(
                    line.rows[0].text,
                    heard_original=row.original,
                    words_json=row.words_json,
                    start_ms=row.start_ms,
                    end_ms=row.end_ms,
                    clip_duration_ms=end - start,
                    clip_start_ms=start,
                ),
            )
        word = current_word((self._timing[1],), position - start)
        return line, word.span if word else None


def _with_change_only_labels(
    lines: list[Line], names: dict[SourceId, str]
) -> tuple[Line, ...]:
    """Name a line's source only when the source changes."""
    previous: SourceId | None = None
    result: list[Line] = []
    for line in lines:
        label = names.get(line.source, "") if line.source != previous else ""
        previous = line.source
        result.append(replace(line, label=label) if line.label != label else line)
    return tuple(result)


_RANK_SHIFT = 128
_MICROS_SHIFT = 144


class PanelTranscript:
    """A caption window's view of existing transcript lines and occurrences."""

    def __init__(self) -> None:
        self.scroll = Scroll()
        self.scroll.sticky = True
        self.revision = 0
        self.search_pattern: re.Pattern[str] | None = None
        self.captions = self
        self.sources: PanelSources = {}
        self.source: SourceId | None = None
        self._versions: tuple[tuple[SourceId, SourceLabel, Transcript, int], ...] = ()
        self._all: tuple[Line, ...] = ()
        self._by_source: dict[SourceId, tuple[Line, ...]] = {}
        self._projected: dict[tuple[Transcript, int], tuple[Line, Line]] = {}
        self._origins: dict[int, tuple[Transcript, int]] = {}
        self._by_caption: dict[CaptionId, Line] = {}
        self._matching: tuple[int, tuple[Line, ...], bool, bool] | None = None
        self._seen: set[int] = set()

    def reset(self) -> None:
        """Clear all merged lines, source filters, and caches for a new session."""
        self.sources = {}
        self.source = None
        self._versions = ()
        self._all = ()
        self._by_source.clear()
        self._projected.clear()
        self._origins.clear()
        self._by_caption.clear()
        self.search_pattern = None
        self._matching = None
        self._seen.clear()
        self.scroll.follow()
        self.revision += 1

    def refresh(self) -> bool:
        versions = tuple(
            (source, label, view, view.revision)
            for source, (label, view) in self.sources.items()
        )
        if versions == self._versions:
            return False
        self._versions = versions
        previous, self._projected = self._projected, {}
        merged: list[Line] = []
        names = {source: label.name for source, (label, _) in self.sources.items()}
        self._origins.clear()
        self._by_source.clear()
        for rank, (source, label, view, _) in enumerate(versions):
            block: list[Line] = []
            for original in view.all_lines:
                if original.source != source:
                    continue
                # A wall-clock step must not reorder one source. Keep adjusted
                # keys even after the preceding line leaves the transcript.
                origin = view, original.key
                cached = previous.get(origin)
                micros = (
                    cached[1].key >> _MICROS_SHIFT
                    if cached is not None
                    else round(original.started_at.timestamp() * 1_000_000)
                )
                if block:
                    micros = max(micros, block[-1].key >> _MICROS_SHIFT)
                key = (micros << _MICROS_SHIFT) + (rank << _RANK_SHIFT) + original.key
                if (
                    cached is not None
                    and cached[0] is original
                    and cached[1].key == key
                    and cached[1].label_color == label.color
                ):
                    raw = cached[1]
                else:
                    raw = replace(original, key=key, label="", label_color=label.color)
                self._projected[origin] = original, raw
                self._origins[key] = origin
                line = raw
                if view.edits and not raw.live:
                    skey = saved_key(raw)
                    edit = view.edits.get(skey)
                    if (
                        edit is not None
                        and edit.applied
                        and skey not in view.showing_heard
                    ):
                        line = edit.shown(raw, view.target)
                block.append(line)
            self._by_source[source] = _with_change_only_labels(block, names)
            merged.extend(block)
        merged.sort(key=lambda line: line.key)
        self._all = _with_change_only_labels(merged, names)
        self._by_caption = {ln.caption_id: ln for ln in self._all if ln.caption_id}
        self._matching = None
        self.revision += 1
        self.sync_seen()
        return True

    def raw_line(self, key: int) -> Line | None:
        origin = self._origins.get(key)
        return self._projected[origin][1] if origin is not None else None

    def origin_transcript(self, key: int) -> Transcript | None:
        origin = self._origins.get(key)
        return origin[0] if origin is not None else None

    def edit_for(self, line: Line) -> TranscriptEdit | None:
        origin = self.origin_transcript(line.key)
        return origin.edits.get(saved_key(line)) if origin is not None else None

    def is_showing_heard(self, line: Line) -> bool:
        origin = self.origin_transcript(line.key)
        return origin is not None and saved_key(line) in origin.showing_heard

    def _mutate_origin(
        self, line: Line, change: Callable[[Transcript, SavedKey], None]
    ) -> None:
        origin = self.origin_transcript(line.key)
        if origin is None:
            return
        change(origin, saved_key(line))
        origin.edits_changed()
        self.edits_changed()

    def toggle_showing_heard(self, line: Line) -> None:
        self._mutate_origin(
            line,
            lambda origin, key: origin.showing_heard.symmetric_difference_update(
                (key,)
            ),
        )

    def set_edit(self, line: Line, edit: TranscriptEdit | None) -> None:
        def apply(origin: Transcript, key: SavedKey) -> None:
            if edit is not None:
                origin.edits[key] = edit
            else:
                origin.edits.pop(key, None)
            origin.showing_heard.discard(key)

        self._mutate_origin(line, apply)

    def target_for(self, line: Line) -> Language | None:
        origin = self.origin_transcript(line.key)
        return origin.target if origin is not None else None

    def has_edits(self) -> bool:
        return any(view.edits for _, view in self.sources.values())

    def edits_changed(self) -> None:
        self._versions = ()
        self._matching = None
        self.refresh()

    def source_label(self, source: SourceId) -> SourceLabel | None:
        pair = self.sources.get(source)
        return pair[0] if pair is not None else None

    def sync_seen(self) -> None:
        """Remember finished lines, including when speakers finish out of order."""
        lines = self.lines
        if self.scroll.following or not lines:
            self._seen = {line.key for line in lines if not line.live}

    def new_count(self) -> int:
        """Lines arrived since the learner scrolled back (0 while following)."""
        lines = self.lines
        if self.scroll.following or not lines:
            self.sync_seen()
            return 0
        return sum(1 for line in lines if not line.live and line.key not in self._seen)

    @property
    def session_lines(self) -> tuple[Line, ...]:
        return self._all

    @property
    def all_lines(self) -> tuple[Line, ...]:
        if self.source is None:
            return self._all
        return self._by_source.get(self.source, ())

    def _filtered(self) -> tuple[tuple[Line, ...], bool, bool]:
        pattern = self.search_pattern
        if pattern is None:
            return self.all_lines, False, False
        if self._matching is not None and self._matching[0] == self.revision:
            return self._matching[1], self._matching[2], self._matching[3]
        found: list[Line] = []
        heard_match = edited_match = False
        for line in self.all_lines:
            raw = self.raw_line(line.key) or line
            edit = self.edit_for(line)
            matched, heard_only, edited_only = match_edit(raw, edit, pattern)
            if matched:
                found.append(line)
                heard_match |= heard_only
                edited_match |= edited_only
        result = tuple(found)
        self._matching = (self.revision, result, heard_match, edited_match)
        return result, heard_match, edited_match

    @property
    def lines(self) -> tuple[Line, ...]:
        return self._filtered()[0]

    @property
    def heard_match(self) -> bool:
        return self._filtered()[1]

    @property
    def edited_match(self) -> bool:
        return self._filtered()[2]

    @property
    def text_size(self) -> float:
        pair = self.sources.get(self.source) if self.source is not None else None
        pair = pair or next(iter(self.sources.values()), None)
        return pair[1].text_size if pair is not None else 1.0

    @property
    def fallbacks(self) -> tuple[str, ...]:
        return tuple(
            dict.fromkeys(
                language
                for _, view in self.sources.values()
                for language in view.captions.fallbacks
            )
        )

    def caption(self, key: int) -> Caption | None:
        origin = self._origins.get(key)
        return origin[0].captions.caption(origin[1]) if origin is not None else None

    def line_for(self, caption_id: CaptionId) -> Line | None:
        return self._by_caption.get(caption_id)

    def select(self, source: SourceId | None) -> None:
        self.source = source
        self._matching = None
        self.revision += 1
        self.go_live()

    def search(self, text: str) -> None:
        self.search_pattern = (
            re.compile(re.escape(text), re.IGNORECASE) if text else None
        )
        self._matching = None
        self.revision += 1
        self.go_live()

    def go_live(self) -> None:
        self.scroll.follow()
        self.sync_seen()
