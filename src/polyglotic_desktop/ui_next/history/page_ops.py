"""History index query/grouping state and undo slot state owners."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

from polyglotic_desktop.ui_next.history.row_builder import (
    DisplayCacheEntry,
    DisplayCacheKey,
    build_history_rows,
    group_headers,
    on_clock,
    read_headers,
)
from polyglotic_desktop.ui_next.history_groups import overlapping_ids

if TYPE_CHECKING:
    from PySide6.QtCore import QDate, QTimeZone

    from polyglotic_desktop.core.learning.sentences import SavedSentence
    from polyglotic_desktop.core.learning.vocabulary import Vocabulary
    from polyglotic_desktop.ports.history import SessionHeader, SessionIndex
    from polyglotic_desktop.ui_next.history.delegate import DayHeading, SessionRow
    from polyglotic_desktop.ui_next.history_page import _HistoryLearner


def unique_vocabularies(learner: _HistoryLearner | None) -> tuple[Vocabulary, ...]:
    """Return deduplicated vocabularies across all learners in order."""
    if learner is None:
        return ()
    return tuple(dict.fromkeys(each.vocabulary for each in learner.every))


def saved_sentences_for(
    learner: _HistoryLearner | None, session_id: str
) -> tuple[SavedSentence, ...]:
    """Return saved sentences linked to `session_id` across all learners."""
    if learner is None:
        return ()
    return tuple(
        s
        for each in learner.every
        for s in each.vocabulary.sentences_saved_in(session_id)
    )


class HistoryIndex:
    """Owns loaded session headers, overlap grouping, display cache keys, and row map."""

    def __init__(
        self,
        archive: SessionIndex,
        *,
        batch_size: int,
        source_name: Callable[[str], str],
        is_live: Callable[[str], bool] | None,
        clock: Callable[[], datetime],
        zone: QTimeZone,
    ) -> None:
        self.archive = archive
        self.batch_size = batch_size
        self.source_name = source_name
        self.is_live = is_live
        self.clock = clock
        self.zone = zone
        self.overlaps: dict[str, tuple[str, ...]] = {}
        self.caption_counts: dict[str, Counter[str]] = {}
        self.recent_headers: list[SessionHeader] | None = None
        self.members: dict[str, tuple[SessionHeader, ...]] = {}
        self.loaded_headers: list[SessionHeader] = []
        self.has_more = True
        self.titles: dict[str, str] = {}
        self.rows_by_id: dict[str, int] = {}
        self.display_day: QDate | None = None
        self.archive_dirty = False

    def refresh_intervals(self) -> int:
        """Recompute overlap groups, clear query caches, and return bytes used."""
        self.archive_dirty = False
        intervals = self.archive.session_intervals()
        if self.is_live is not None:
            intervals = [i for i in intervals if i[2] is not None or self.is_live(i[0])]
        self.overlaps = overlapping_ids(intervals)
        self.caption_counts.clear()
        self.recent_headers = None
        return self.archive.space_used() if hasattr(self.archive, "space_used") else 0

    def read_headers(
        self, query: str, before: tuple[str, str] | None = None
    ) -> list[SessionHeader]:
        batch, self.recent_headers, self.has_more = read_headers(
            self.archive,
            query,
            batch_size=self.batch_size,
            before=before,
            cached_recent=self.recent_headers,
            source_name=self.source_name,
        )
        return batch

    def append_older(self, query: str) -> bool:
        if not self.has_more or not self.loaded_headers:
            return False
        oldest = self.loaded_headers[-1]
        batch = self.read_headers(query, (oldest.started_at, oldest.id))
        self.loaded_headers.extend(batch)
        return bool(batch)

    def load_query(
        self, query: str, *, depth: int = 0, selected_id: str | None = None
    ) -> tuple[bool, bool]:
        """Load matching headers to `depth` and return `(heard_match, fixed_match)`."""
        self.loaded_headers = self.read_headers(query)
        for _ in range(depth // self.batch_size):
            if len(self.loaded_headers) == depth and (
                not selected_id or any(h.id == selected_id for h in self.loaded_headers)
            ):
                break
            if not self.append_older(query):
                break
        return self.archive.search_match_kinds(query) if query else (False, False)

    def build_rows(
        self,
        session_collections: Mapping[str, tuple[str, ...]],
        shared_display_cache: dict[DisplayCacheKey, DisplayCacheEntry],
        *,
        only_saved: bool,
        show_pin: bool,
    ) -> list[tuple[str, str | None, DayHeading | SessionRow]]:
        """Group loaded headers and build display rows, refreshing titles and day."""
        self.rows_by_id.clear()
        grouped = group_headers(
            self.archive,
            self.loaded_headers,
            self.overlaps,
            self.members,
            self.caption_counts,
            self.source_name,
        )
        rows, self.titles, self.display_day = build_history_rows(
            grouped,
            self.members,
            session_collections,
            shared_display_cache,
            now=self.clock(),
            zone=self.zone,
            only_saved=only_saved,
            show_pin=show_pin,
            is_live=self.is_live,
        )
        return rows

    def register_row_members(self, session_id: str, index: int) -> None:
        for member in self.members[session_id]:
            self.rows_by_id[member.id] = index

    def resolve_members(
        self, session_id: str, header: SessionHeader | None = None
    ) -> tuple[SessionHeader, ...]:
        if members := self.members.get(session_id):
            return members
        header = header or self.archive.get_session(session_id)
        if header is None:
            return ()
        ids = self.overlaps.get(session_id, ())
        return tuple(
            m for key in ids if (m := self.archive.get_session(key)) is not None
        ) or (header,)

    def is_kept(self, session_id: str | None) -> bool:
        members = self.members.get(session_id or "", ())
        return bool(members) and all(m.keep for m in members)

    def can_keep(self, session_id: str | None, *, pin_mode: bool) -> bool:
        return bool(self.members.get(session_id or "", ())) and pin_mode

    def day_changed(self) -> bool:
        return on_clock(self.clock(), self.zone).date() != self.display_day


@dataclass
class HistoryUndoState:
    """Owns pending History session-delete Undo handlers and session IDs."""

    session_ids: tuple[str, ...] = ()
    finish: Callable[[bool], None] | None = None
    run: Callable[[], None] | None = None
    finalize_sentences: Callable[[], None] | None = None

    def set_handlers(
        self,
        finish: Callable[[bool], None],
        undo: Callable[[], None],
        finalize_sentences: Callable[[], None],
    ) -> None:
        self.finish = finish
        self.run = undo
        self.finalize_sentences = finalize_sentences

    def clear_slots(
        self,
        session_ids: tuple[str, ...],
        finish_fn: Callable[[bool], None],
        undo_fn: Callable[[], None],
        finalize_fn: Callable[[], None],
    ) -> None:
        if self.session_ids == session_ids:
            self.session_ids = ()
        if self.finish is finish_fn:
            self.finish = None
        if self.run is undo_fn:
            self.run = None
        if self.finalize_sentences is finalize_fn:
            self.finalize_sentences = None

    def drain(
        self,
    ) -> tuple[
        tuple[str, ...], Callable[[bool], None] | None, Callable[[], None] | None
    ]:
        session_ids, self.session_ids = self.session_ids, ()
        finish_undo, self.finish = self.finish, None
        self.run = None
        finalize, self.finalize_sentences = self.finalize_sentences, None
        return session_ids, finish_undo, finalize

    def undo(self) -> bool:
        if (action := self.run) is None:
            return False
        action()
        return True
