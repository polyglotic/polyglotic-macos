"""Values and read port for History; no storage details cross this boundary."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Protocol


class HistoryDeleteError(RuntimeError):
    """The archive could not commit a requested deletion."""


class HistoryRestoreError(RuntimeError):
    """An Undo transaction failed and may be retried."""


class HistoryReadError(OSError):
    """An archive read failed."""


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
    def corrected_translation(self) -> str:
        """Use the stored correction, including an explicitly cleared translation."""
        return (
            self.translation
            if self.edited_translation is None
            else self.edited_translation
        )

    @property
    def has_edit(self) -> bool:
        return (
            bool(self.edited_original or self.edited)
            or self.edited_translation is not None
        )

    @property
    def timings_stale(self) -> bool:
        """Whether edited source text no longer matches the timed text."""
        return (
            self.edited_original is not None and self.edited_original != self.original
        )

    def with_number(self, number: int) -> SessionLine:
        """Return a copy with a projected row number without dataclass reflection."""
        return SessionLine(
            self.session_id, number, self.at, self.original, self.translation,
            self.edited, self.edited_original, self.edited_translation, self.edited_at,
            self.matched, self.spoken_language, self.by_you, self.source_id,
            self.start_ms, self.end_ms, self.words_json, self.links_json,
        )  # fmt: skip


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
    session_title: str = ""
    source_id: str = ""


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
    owns_audio_deletion: bool = False


class SessionLines(Protocol):
    def lines_after(
        self, session_id: str, line: int | None, *, limit: int
    ) -> list[SessionLine]: ...


class SessionIndex(SessionLines, Protocol):
    def group_line_refs(self, session_ids: tuple[str, ...]) -> list[LineRef]: ...
    def lines_for_refs(self, refs: list[LineRef]) -> list[SessionLine]: ...
    def matching_line_refs(
        self, session_ids: tuple[str, ...], query: str
    ) -> list[LineRef]: ...
    def space_used(self) -> int: ...
    def session_intervals(self) -> list[tuple[str, str, str | None]]: ...
    def caption_language_counts(
        self, session_ids: tuple[str, ...]
    ) -> list[tuple[str, str, int]]: ...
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
        *,
        spoken_language: str | None = None,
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
    def set_session_kept(self, session_id: str, kept: bool = True) -> bool: ...
    def set_all_sessions_kept(self) -> bool: ...
    def delete_session(self, session_id: str) -> None: ...
    def delete_unkept_sessions(
        self, *, discard_audio: bool = True, pinned: Collection[str] = ()
    ) -> tuple[str, ...]: ...
    def delete_session_for_undo(self, session_id: str) -> DeletedSession | None: ...
    def restore_session(self, deleted: DeletedSession) -> None: ...
    def marks(self, session_id: str) -> list[SessionMark]: ...
    def heard_in(self, word_id: str, *, limit: int = 200) -> list[HeardLine]: ...


class SessionRecording(Protocol):
    """Whole-session recordings removed when History cannot keep their session."""

    def discard_session(self, session_id: str) -> None: ...


class SessionMarks(Protocol):
    """Record and remove saved-item marks on History's worker thread."""

    def add_mark(self, mark: SessionMark) -> None: ...
    def remove_mark(self, kind: str, saved_id: str) -> None: ...
    def word_saved(
        self,
        saved_id: str,
        headword: str,
        source_sentence: str,
        *,
        session_id: str | None = None,
        line_number: int | None = None,
    ) -> None: ...
