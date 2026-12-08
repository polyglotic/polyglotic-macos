"""A source-indexed transcript presented on one session clock."""

from __future__ import annotations

from dataclasses import dataclass
from heapq import merge
from itertools import count


@dataclass(frozen=True, slots=True)
class TranscriptLine:
    """One immutable line whose identity is independent of its view position."""

    id: int
    source_id: str
    source_name: str
    speaker_name: str
    start_ms: int
    text: str
    _sequence: int


@dataclass(frozen=True, slots=True)
class SavedCard:
    text: str
    source_name: str


@dataclass(frozen=True, slots=True)
class _Source:
    name: str
    mine: bool


def merge_lines(
    per_source: dict[str, list[TranscriptLine]],
) -> tuple[TranscriptLine, ...]:
    """Merge already ordered source indexes, retaining ingestion order on ties."""

    return tuple(
        merge(
            *per_source.values(),
            key=lambda line: (line.start_ms, line._sequence),
        )
    )


class JoinedTranscript:
    """Own lines, source indexes, the active source chip, and selection."""

    def __init__(self) -> None:
        self._sources: dict[str, _Source] = {}
        self._per_source: dict[str, list[TranscriptLine]] = {}
        self._by_id: dict[int, TranscriptLine] = {}
        self._ids = count(1)
        self._sequence = count()
        self._all: tuple[TranscriptLine, ...] = ()
        self._source_filter: str | None = None
        self._selected_id: int | None = None

    def add_source(self, source_id: str, name: str, *, mine: bool = False) -> None:
        if source_id in self._sources:
            raise ValueError(f"source already exists: {source_id}")
        self._sources[source_id] = _Source(name, mine)
        self._per_source[source_id] = []

    def add_line(self, source_id: str, start_ms: int, text: str) -> TranscriptLine:
        source = self._sources[source_id]
        line = TranscriptLine(
            next(self._ids),
            source_id,
            source.name,
            "You" if source.mine else source.name,
            start_ms,
            text,
            next(self._sequence),
        )
        index = self._per_source[source_id]
        index.append(line)
        index.sort(key=lambda item: (item.start_ms, item._sequence))
        self._by_id[line.id] = line
        self._all = merge_lines(self._per_source)
        return line

    def select_source(self, source_id: str | None) -> None:
        if source_id is not None and source_id not in self._sources:
            raise KeyError(source_id)
        self._source_filter = source_id

    def lines(self) -> tuple[TranscriptLine, ...]:
        if self._source_filter is None:
            return self._all
        return tuple(self._per_source[self._source_filter])

    def select_line(self, line_id: int) -> None:
        if line_id not in self._by_id:
            raise KeyError(line_id)
        self._selected_id = line_id

    def selected_line(self) -> TranscriptLine | None:
        if self._selected_id is None:
            return None
        return self._by_id[self._selected_id]

    def saved_card(self, line_id: int) -> SavedCard:
        line = self._by_id[line_id]
        return SavedCard(line.text, line.source_name)


def target_window[WindowId](
    pointer_window: WindowId | None, last_used: WindowId | None
) -> WindowId | None:
    """Choose the window under the pointer, falling back to the last used."""

    return pointer_window if pointer_window is not None else last_used
