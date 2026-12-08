"""Values and read port for History; no storage details cross this boundary."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Protocol


class HistoryDeleteError(RuntimeError):
    """The archive could not commit a requested deletion."""


class HistoryRestoreError(RuntimeError):
    """An Undo transaction failed and may be retried."""


class HistoryWriteError(OSError):
    """An archive write could not be committed."""


@dataclass(frozen=True, slots=True)
class LineRef:
    """A finished live caption's durable place in History."""

    session_id: str
    line_number: int


@dataclass(frozen=True, slots=True)
class SessionHeader:
    id: str
    started_at: str
    ended_at: str | None
    app_category: str
    source_id: str
    languages: str
    title: str
    notes: str
    keep: bool
    key_words: str = ""
    saved_count: int = 0
    new_word_count: int = 0
    duration_minutes: int = 0
    clock_origin_at: str = ""


@dataclass(frozen=True, slots=True)
class SessionLine:
    """One finished caption as heard.

    Word timings describe ``original``. They remain attached after an edit,
    but consumers must treat them as stale whenever ``edited_original``
    differs from ``original``.
    """

    session_id: str
    number: int
    at: str
    original: str
    translation: str
    edited: str | None = None
    edited_original: str | None = None
    edited_translation: str | None = None
    edited_at: str | None = None
    matched: str | None = field(default=None, compare=False)
    spoken_language: str = ""
    by_you: bool = False
    source_id: str = ""
    start_ms: int | None = None
    end_ms: int | None = None
    words_json: str = "[]"
    links_json: str = "[]"

    @property
    def timings_stale(self) -> bool:
        """Whether edited source text no longer matches the timed text."""
        return (
            self.edited_original is not None and self.edited_original != self.original
        )


@dataclass(frozen=True, slots=True)
class SessionMark:
    session_id: str
    line: int
    kind: str
    saved_id: str
    span_start: int
    span_end: int


@dataclass(frozen=True, slots=True)
class HeardLine:
    """One archived occurrence of a word, newest first."""

    word_id: str
    line: SessionLine
    heard_at: str


@dataclass(frozen=True, slots=True)
class HeardLink:
    word_id: str
    session_id: str
    line: int
    heard_at: str


@dataclass(frozen=True, slots=True)
class DeletedSession:
    """Complete ephemeral payload offered by an explicit Delete action."""

    header: SessionHeader
    lines: tuple[SessionLine, ...]
    marks: tuple[SessionMark, ...]
    heard_links: tuple[HeardLink, ...]


class SessionIndex(Protocol):
    def space_used(self) -> int: ...
    def list_sessions(
        self, *, limit: int = 100, before: tuple[str, str] | None = None
    ) -> list[SessionHeader]: ...
    def search_sessions(
        self,
        query: str,
        *,
        limit: int = 100,
        before: tuple[str, str] | None = None,
    ) -> list[SessionHeader]: ...
    def search_match_kinds(self, query: str) -> tuple[bool, bool]: ...
    def get_session(self, session_id: str) -> SessionHeader | None: ...
    def open_at(
        self, session_id: str, line: int, *, limit: int = 100
    ) -> list[SessionLine]: ...
    def lines_after(
        self, session_id: str, line: int | None, *, limit: int
    ) -> list[SessionLine]: ...
    def lines_before(
        self, session_id: str, line: int, *, limit: int
    ) -> list[SessionLine]: ...
    def line_count(self, session_id: str) -> int: ...
    def timed_line_at(self, session_id: str, position_ms: int) -> int | None: ...
    def find_session_lines(
        self, session_id: str, query: str
    ) -> tuple[int, int | None]: ...
    def find_next_session_line(
        self, session_id: str, query: str, *, after: int
    ) -> int | None: ...
    def search_lines(self, query: str, *, limit: int = 50) -> list[SessionLine]: ...
    def edit_line(
        self,
        session_id: str,
        line: int,
        original: str,
        translation: str,
        edited_at: str,
    ) -> None: ...
    def restore_line(self, session_id: str, line: int) -> None: ...
    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        notes: str | None = None,
        key_words: str | None = None,
    ) -> None: ...
    def set_session_kept(self, session_id: str) -> None: ...
    def set_all_sessions_kept(self) -> bool: ...
    def delete_session(self, session_id: str) -> None: ...
    def delete_unkept_sessions(self) -> None: ...
    def delete_session_for_undo(self, session_id: str) -> DeletedSession | None: ...
    def restore_session(self, deleted: DeletedSession) -> None: ...
    def marks(self, session_id: str) -> list[SessionMark]: ...
    def heard_in(self, word_id: str, *, limit: int = 200) -> list[HeardLine]: ...


class SessionRecording(Protocol):
    """Whole-session recordings removed when History cannot keep their session."""

    def discard_session(self, session_id: str) -> None: ...


class OpenSessionIndex:
    """In-memory adapter for today's session before its batch is on disk."""

    def __init__(self, header: SessionHeader) -> None:
        self.header = header
        self.lines: list[SessionLine] = []

    def append(self, line: SessionLine) -> None:
        self.lines.append(line)

    def list_sessions(
        self, *, limit: int = 100, before: tuple[str, str] | None = None
    ) -> list[SessionHeader]:
        if before is not None and (self.header.started_at, self.header.id) >= before:
            return []
        return [self.header] if limit else []

    def search_sessions(
        self,
        query: str,
        *,
        limit: int = 100,
        before: tuple[str, str] | None = None,
    ) -> list[SessionHeader]:
        headers = self.list_sessions(limit=1, before=before)
        needle = query.casefold()
        metadata_match = needle in (
            f"{self.header.title} {self.header.notes} {self.header.key_words}".casefold()
        )
        return (
            headers[:limit]
            if metadata_match or self.search_lines(query, limit=1)
            else []
        )

    def search_match_kinds(self, query: str) -> tuple[bool, bool]:
        matches = self.search_lines(query, limit=len(self.lines))
        heard = any(
            line.matched in {"original", "translation"}
            and bool(line.edited_original or line.edited_translation or line.edited)
            for line in matches
        )
        fixed = any(
            line.matched in {"edited", "edited_original", "edited_translation"}
            for line in matches
        )
        return heard, fixed

    def get_session(self, session_id: str) -> SessionHeader | None:
        return self.header if session_id == self.header.id else None

    def open_at(
        self, session_id: str, line: int, *, limit: int = 100
    ) -> list[SessionLine]:
        if session_id != self.header.id:
            return []
        return [item for item in self.lines if item.number >= line][:limit]

    def lines_after(
        self, session_id: str, line: int | None, *, limit: int
    ) -> list[SessionLine]:
        if session_id != self.header.id:
            return []
        return [item for item in self.lines if line is None or item.number > line][
            :limit
        ]

    def lines_before(
        self, session_id: str, line: int, *, limit: int
    ) -> list[SessionLine]:
        if session_id != self.header.id:
            return []
        return [item for item in self.lines if item.number < line][-limit:]

    def line_count(self, session_id: str) -> int:
        return len(self.lines) if session_id == self.header.id else 0

    def timed_line_at(self, session_id: str, position_ms: int) -> int | None:
        if session_id != self.header.id:
            return None
        match = max(
            (
                (line.start_ms, line.number)
                for line in self.lines
                if line.start_ms is not None
                and line.end_ms is not None
                and line.start_ms <= position_ms < line.end_ms
            ),
            default=None,
        )
        return match[1] if match is not None else None

    def _matching_session_numbers(self, session_id: str, query: str) -> Iterator[int]:
        if session_id != self.header.id:
            return
        needle = query.casefold()
        for row in self.lines:
            fixed = row.edited_original or row.edited or ""
            if needle in row.original.casefold() or needle in fixed.casefold():
                yield row.number

    def find_session_lines(self, session_id: str, query: str) -> tuple[int, int | None]:
        matches = self._matching_session_numbers(session_id, query)
        first = next(matches, None)
        return (0, None) if first is None else (1 + sum(1 for _ in matches), first)

    def find_next_session_line(
        self, session_id: str, query: str, *, after: int
    ) -> int | None:
        matches = self._matching_session_numbers(session_id, query)
        return next((number for number in matches if number > after), None)

    def search_lines(self, query: str, *, limit: int = 50) -> list[SessionLine]:
        needle = query.casefold()
        found: list[SessionLine] = []
        for item in self.lines:
            fields = (
                ("original", item.original),
                ("translation", item.translation),
                ("edited", item.edited or ""),
                ("edited_original", item.edited_original or ""),
                ("edited_translation", item.edited_translation or ""),
            )
            if matched := next(
                (name for name, text in fields if needle in text.casefold()), None
            ):
                found.append(replace(item, matched=matched))
        return found[:limit]

    def marks(self, session_id: str) -> list[SessionMark]:
        return []

    def heard_in(self, word_id: str, *, limit: int = 200) -> list[HeardLine]:
        return []

    def edit_line(
        self,
        session_id: str,
        line: int,
        original: str,
        translation: str,
        edited_at: str,
    ) -> None:
        for index, item in enumerate(self.lines):
            if (item.session_id, item.number) == (session_id, line):
                self.lines[index] = replace(
                    item,
                    edited_original=original,
                    edited_translation=translation,
                    edited_at=edited_at,
                )
                return

    def restore_line(self, session_id: str, line: int) -> None:
        for index, item in enumerate(self.lines):
            if (item.session_id, item.number) == (session_id, line):
                self.lines[index] = replace(
                    item,
                    edited_original=None,
                    edited_translation=None,
                    edited_at=None,
                )
                return
