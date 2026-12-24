"""Pure-Python tests for HistoryIndex and HistoryUndoState (no Qt widgets)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from typing import cast

from PySide6.QtCore import QDate, QTimeZone

from polyglotic_desktop.ports.history import SessionHeader, SessionIndex
from polyglotic_desktop.ui_next.history.page_ops import (
    HistoryIndex,
    HistoryUndoState,
)


def _header(
    sid: str,
    start: str,
    end: str | None = None,
    *,
    keep: bool = False,
    title: str = "",
) -> SessionHeader:
    return SessionHeader(
        id=sid,
        started_at=start,
        ended_at=end,
        app_category="app",
        source_id="zoom",
        languages="zh",
        title=title or sid,
        notes="",
        keep=keep,
    )


class _FakeArchive:
    def __init__(self, headers: list[SessionHeader], used: int = 2048) -> None:
        self._headers = headers
        self._by_id = {h.id: h for h in headers}
        self._used = used

    def session_intervals(self) -> list[tuple[str, str, str | None]]:
        return [(h.id, h.started_at, h.ended_at) for h in self._headers]

    def space_used(self) -> int:
        return self._used

    def list_sessions(
        self, *, limit: int, before: tuple[str, str] | None = None
    ) -> list[SessionHeader]:
        ordered = sorted(
            self._headers, key=lambda h: (h.started_at, h.id), reverse=True
        )
        if before is not None:
            ordered = [h for h in ordered if (h.started_at, h.id) < before]
        return ordered[:limit]

    def search_sessions(self, query: str) -> list[SessionHeader]:
        needle = query.casefold()
        return [h for h in self._headers if needle in h.title.casefold()]

    def search_match_kinds(self, query: str) -> tuple[bool, bool]:
        return (bool(query), False)

    def get_session(self, session_id: str) -> SessionHeader | None:
        return self._by_id.get(session_id)


def _make_index(
    headers: list[SessionHeader],
    *,
    batch_size: int = 2,
    is_live: set[str] | None = None,
    now: datetime = datetime(2026, 12, 23, 12, 0, tzinfo=UTC),
) -> HistoryIndex:
    live = is_live or set()
    return HistoryIndex(
        cast("SessionIndex", _FakeArchive(headers)),
        batch_size=batch_size,
        source_name=lambda sid: sid,
        is_live=(lambda sid: sid in live) if is_live is not None else None,
        clock=lambda: now,
        zone=QTimeZone.utc(),
    )


def test_refresh_intervals_groups_overlaps_and_excludes_inactive_live() -> None:
    headers = [
        _header("a", "2026-12-23T10:00:00+00:00", "2026-12-23T10:30:00+00:00"),
        _header("b", "2026-12-23T10:15:00+00:00", "2026-12-23T10:45:00+00:00"),
        _header("live-on", "2026-12-23T11:00:00+00:00", None),
        _header("live-off", "2026-12-23T11:05:00+00:00", None),
    ]
    index = _make_index(headers, is_live={"live-on"})
    index.archive_dirty = True
    index.caption_counts["a"] = Counter({"zh": 3})

    used = index.refresh_intervals()

    assert used == 2048
    assert index.archive_dirty is False
    assert index.caption_counts == {}
    assert set(index.overlaps["a"]) == {"a", "b"}
    assert "live-on" not in index.overlaps
    assert "live-off" not in index.overlaps


def test_load_query_paginates_and_resolves_keep_state() -> None:
    headers = [
        _header("s1", "2026-12-23T08:00:00+00:00", "2026-12-23T08:10:00+00:00"),
        _header(
            "s2",
            "2026-12-23T09:00:00+00:00",
            "2026-12-23T09:10:00+00:00",
            keep=True,
        ),
        _header(
            "s3",
            "2026-12-23T10:00:00+00:00",
            "2026-12-23T10:10:00+00:00",
            keep=True,
        ),
    ]
    index = _make_index(headers, batch_size=2)
    index.refresh_intervals()

    assert index.load_query("") == (False, False)
    assert [h.id for h in index.loaded_headers] == ["s3", "s2"]
    assert index.has_more is True
    assert index.append_older("") is True
    assert [h.id for h in index.loaded_headers] == ["s3", "s2", "s1"]
    assert index.has_more is False

    index.members["s2"] = (headers[1], headers[2])
    index.members["s1"] = (headers[0],)
    assert index.is_kept("s2") is True
    assert index.can_keep("s2", pin_mode=True) is True
    assert index.can_keep("s2", pin_mode=False) is False
    assert index.is_kept("s1") is False

    assert [h.id for h in index.resolve_members("s2")] == ["s2", "s3"]
    assert [h.id for h in index.resolve_members("missing")] == []

    index.display_day = QDate(2026, 12, 22)
    assert index.day_changed() is True
    index.display_day = QDate(2026, 12, 23)
    assert index.day_changed() is False


def test_history_undo_state_lifecycle() -> None:
    undo = HistoryUndoState()
    assert undo.undo() is False

    called: list[str] = []

    def finish(_closing: bool) -> None:
        called.append("finish")

    def run() -> None:
        called.append("undo")

    def finalize() -> None:
        called.append("finalize")

    undo.session_ids = ("s1",)
    undo.set_handlers(finish, run, finalize)
    assert undo.undo() is True
    assert called == ["undo"]

    # Stale slot clear does not wipe newer handlers.
    undo.clear_slots(("other",), lambda _: None, lambda: None, lambda: None)
    assert undo.session_ids == ("s1",)
    assert undo.finish is finish

    ids, got_finish, got_finalize = undo.drain()
    assert ids == ("s1",)
    assert got_finish is finish
    assert got_finalize is finalize
    assert undo.session_ids == ()
    assert undo.run is None
    assert undo.undo() is False
