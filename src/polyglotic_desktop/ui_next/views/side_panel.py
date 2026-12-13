"""An attached side panel's view of the current session."""

import re
from dataclasses import replace

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.history import Caption
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.scroll import Scroll
from polyglotic_desktop.ui_next.views.sentences import saved_key
from polyglotic_desktop.ui_next.views.transcript import (
    Transcript,
    TranscriptEdit,
    match_edit,
)

type PanelSources = dict[SourceId, tuple[SourceLabel, Transcript]]


def _with_change_only_labels(
    lines: list[Line], names: dict[SourceId, str]
) -> tuple[Line, ...]:
    """Name a line's source only when the source changes (0.2.0 row 90)."""
    previous: SourceId | None = None
    result: list[Line] = []
    for line in lines:
        label = names.get(line.source, "") if line.source != previous else ""
        previous = line.source
        result.append(replace(line, label=label) if line.label != label else line)
    return tuple(result)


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
        self._raw_by_key: dict[int, Line] = {}
        self._origins: dict[int, tuple[Transcript, int]] = {}
        self._by_caption: dict[CaptionId, Line] = {}
        self._matching: tuple[int, tuple[Line, ...], bool, bool] | None = None
        self._seen = -1

    def refresh(self) -> bool:
        versions = tuple(
            (source, label, view, view.revision)
            for source, (label, view) in self.sources.items()
        )
        if versions == self._versions:
            return False
        self._versions = versions
        previous = {origin: key >> 64 for key, origin in self._origins.items()}
        merged: list[Line] = []
        names = {source: label.name for source, (label, _) in self.sources.items()}
        self._origins.clear()
        self._raw_by_key.clear()
        self._by_source.clear()
        for rank, (source, label, view, _) in enumerate(versions):
            block: list[Line] = []
            for original in view.all_lines:
                if original.source != source:
                    continue
                # A wall-clock step must not reorder one source. Keep adjusted
                # keys even after the preceding line leaves the transcript.
                origin = view, original.key
                micros = previous.get(origin)
                if micros is None:
                    micros = round(original.started_at.timestamp() * 1_000_000)
                if block:
                    micros = max(micros, block[-1].key >> 64)
                key = (micros << 64) + (rank << 48) + original.key
                raw = replace(original, key=key, label="", label_color=label.color)
                self._raw_by_key[key] = raw
                self._origins[key] = origin
                line = raw
                skey = saved_key(raw)
                edit = view.edits.get(skey)
                if edit is not None and edit.applied and skey not in view.showing_heard:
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
        return self._raw_by_key.get(key)

    def origin_transcript(self, key: int) -> Transcript | None:
        origin = self._origins.get(key)
        return origin[0] if origin is not None else None

    def edit_for(self, line: Line) -> TranscriptEdit | None:
        origin = self.origin_transcript(line.key)
        return origin.edits.get(saved_key(line)) if origin is not None else None

    def is_showing_heard(self, line: Line) -> bool:
        origin = self.origin_transcript(line.key)
        return origin is not None and saved_key(line) in origin.showing_heard

    def toggle_showing_heard(self, line: Line) -> None:
        origin = self.origin_transcript(line.key)
        if origin is None:
            return
        key = saved_key(line)
        if key in origin.showing_heard:
            origin.showing_heard.remove(key)
        else:
            origin.showing_heard.add(key)
        origin.edits_changed()
        self.edits_changed()

    def set_edit(self, line: Line, edit: TranscriptEdit | None) -> None:
        origin = self.origin_transcript(line.key)
        if origin is None:
            return
        key = saved_key(line)
        if edit is not None:
            origin.edits[key] = edit
        else:
            origin.edits.pop(key, None)
        origin.showing_heard.discard(key)
        origin.edits_changed()
        self.edits_changed()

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
        """Remember the newest visible line key while following live."""
        lines = self.lines
        if self.scroll.following or not lines:
            self._seen = lines[-1].key if lines else -1

    def new_count(self) -> int:
        """Lines arrived since the learner scrolled back (0 while following)."""
        lines = self.lines
        if self.scroll.following or not lines:
            self._seen = lines[-1].key if lines else -1
            return 0
        return sum(1 for line in lines if line.key > self._seen)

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
        heard_match = False
        edited_match = False
        for line in self.all_lines:
            raw = self._raw_by_key.get(line.key, line)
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
