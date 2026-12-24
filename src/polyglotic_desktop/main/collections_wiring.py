"""Wire profile-local SqliteCollections lazily across every desktop surface."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtGui import QCursor

from polyglotic_desktop.adapters.sqlite_collections import SqliteCollections
from polyglotic_desktop.core.collections import CollectionKind
from polyglotic_desktop.ui_next.collections.page import TranscriptEntry
from polyglotic_desktop.ui_next.collections.picker import build_collection_menu

if TYPE_CHECKING:
    from polyglotic_desktop.main.panels_and_offers import Interface
    from polyglotic_desktop.ui_next.history_page import HistoryPage

COLLECTIONS_FILE = "collections.sqlite"


class CollectionsRuntime:
    """Own the profile-local Collections store and its thread-safe pin snapshot."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.store = SqliteCollections(path)
        self._pinned: frozenset[str] = self.store.pinned_session_ids()
        self._closed = False
        self._syncing = False
        self._refreshers: list[Callable[[], None]] = []

    def pinned_session_ids(self) -> frozenset[str]:
        """Return the cached pinned session IDs (safe to read from worker threads)."""
        return self._pinned

    def sync(self) -> None:
        """Refresh the worker-safe pin snapshot and notify wired views."""
        if self._closed or self._syncing:
            return
        self._syncing = True
        try:
            self._pinned = self.store.pinned_session_ids()
            for refresh in list(self._refreshers):
                refresh()
        finally:
            self._syncing = False

    def session_collections(self) -> dict[str, tuple[str, ...]]:
        """Map session IDs to their custom collection names."""
        names = {c.id: c.name for c in self.store.list_collections()}
        found: dict[str, list[str]] = {}
        for cid, name in names.items():
            for item in self.store.items_in_collection(
                cid, kind=CollectionKind.TRANSCRIPT
            ):
                found.setdefault(item.item_id, []).append(name)
        return {sid: tuple(values) for sid, values in found.items()}

    def transcripts_provider(
        self, history_page: HistoryPage | None
    ) -> Callable[[], tuple[TranscriptEntry, ...]]:
        def read() -> tuple[TranscriptEntry, ...]:
            if history_page is None:
                return ()
            archive = history_page.archive
            pinned = self._pinned
            try:
                headers = list(archive.list_sessions(limit=500))
                seen = {h.id for h in headers}
                if missing := pinned - seen:
                    for sid in missing:
                        if (extra := archive.get_session(sid)) is not None:
                            headers.append(extra)
                    if len(headers) > len(seen):
                        headers.sort(key=lambda h: (h.started_at, h.id), reverse=True)
            except Exception:  # noqa: BLE001 - archive may be closed or unavailable
                return ()
            recorded: set[str] | frozenset[str] = (
                history_page._recorded_audio
                if hasattr(history_page, "_recorded_audio")
                else frozenset()
            )
            return tuple(
                TranscriptEntry(
                    session_id=h.id,
                    language=h.languages.split(",", 1)[0].strip()
                    if h.languages
                    else "",
                    title=h.title or h.source_id or h.id,
                    date_label=h.started_at[:10] if h.started_at else "",
                    line_count=0,
                    pinned=h.id in pinned,
                    header=h,
                    has_audio=h.id in recorded,
                    started_at=h.started_at,
                )
                for h in headers
            )

        return read

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.store.close()


def wire_collections(data: Path, interface: Interface) -> CollectionsRuntime:
    """Open `<data>/collections.sqlite` and wire every Collections surface live."""
    runtime = CollectionsRuntime(data / COLLECTIONS_FILE)
    store = runtime.store
    windows = interface.windows
    transcripts = interface.transcripts
    history_page = interface.history_page
    words_page = interface.hub.words

    # LookupCard + CaptionWindows Save Strip
    windows.set_collections(store)
    # TranscriptWindow Save Strip + SidePanel saved sentence rows
    transcripts.collections = store
    for window in transcripts.shown.values():
        window.collections = store  # type: ignore[attr-defined]
    for panel in transcripts.side_panels.shown.values():
        panel.collections = store

    # Library Collections Overview / Detail
    if words_page is not None:
        words_page.use_collection_store(
            store,
            transcripts_provider=runtime.transcripts_provider(history_page),
            on_changed=runtime.sync,
        )
        main_window = getattr(interface.hub, "window", None)
        if history_page is not None and main_window is not None:

            def open_collection_transcript(session_id: str) -> bool:
                if history_page.open_session(
                    session_id,
                    return_to=lambda: main_window.go_to("words"),
                ):
                    main_window.go_to("history")
                    return True
                return False

            words_page.use_session_opener(open_collection_transcript)
        runtime._refreshers.append(
            lambda: (
                words_page.collections.refresh()
                if words_page.collections is not None
                else None
            )
        )

    # History retention pinning (worker reads immutable frozenset snapshot)
    if interface.history is not None:
        interface.history.recorder.pinned_sessions = runtime.pinned_session_ids

    # History page tiles, Session header, and deletion cleanup
    if history_page is not None:
        history_page.collections = store
        history_page._on_collections_changed = runtime.sync

        def sync_history() -> None:
            history_page.set_session_collections(runtime.session_collections())

        runtime._refreshers.append(sync_history)
        sync_history()

        def open_session_menu(session_id: str) -> None:
            header = history_page.archive.get_session(session_id)
            lang = (
                header.languages.split(",", 1)[0].strip()
                if header is not None and header.languages
                else ""
            )
            menu = build_collection_menu(
                store,
                kind=CollectionKind.TRANSCRIPT,
                language=lang,
                item_id=session_id,
                parent=history_page,
                on_changed=runtime.sync,
            )
            menu.popup(QCursor.pos())

        history_page.set_collection_handler(open_session_menu)

    return runtime
