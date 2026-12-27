"""Post-first-paint read-only SQLite page-cache warm-up."""

from __future__ import annotations

import contextlib
import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PySide6.QtCore import QObject, QTimer

WARM_AFTER_START_MS = 400
RECENT_HEADERS_WARM_LIMIT = 20


def _warm_readonly(path: Path | str, queries: tuple[str, ...]) -> bool:
    if not isinstance(path, Path):
        return False
    try:
        if not path.is_file():
            return False
        uri = f"{path.resolve().as_uri()}?mode=ro"
        with contextlib.closing(sqlite3.connect(uri, uri=True, timeout=0.25)) as db:
            for query in queries:
                db.execute(query).fetchall()
    except (OSError, sqlite3.Error):
        return False
    return True


def warm_paths(
    *,
    collections_path: Path | str | None = None,
    history_path: Path | str | None = None,
    cancelled: Callable[[], bool] = lambda: False,
) -> tuple[bool, bool]:
    """Warm OS page-cache pages for Library and History with read-only scans.

    Safe to call from a daemon thread: opens separate read-only connections
    and never creates files, mutates WAL state, or touches Qt widgets.
    Returns `(collections_warmed, history_warmed)`.
    """
    if cancelled():
        return (False, False)
    col_ok = (
        _warm_readonly(
            collections_path,
            (
                "SELECT count(*) FROM collections",
                "SELECT count(*) FROM collection_items",
            ),
        )
        if collections_path is not None
        else False
    )
    if cancelled():
        return (col_ok, False)
    hist_ok = (
        _warm_readonly(
            history_path,
            (
                (
                    "SELECT id, started_at, title, source_id FROM sessions "
                    f"ORDER BY started_at DESC LIMIT {RECENT_HEADERS_WARM_LIMIT}"
                ),
            ),
        )
        if history_path is not None
        else False
    )
    return (col_ok, hist_ok)


def schedule_idle_warm(
    parent: QObject,
    *,
    collections_path: Path | str | None,
    history_path: Path | str | None,
    delay_ms: int = WARM_AFTER_START_MS,
    cancelled: Callable[[], bool] = lambda: False,
) -> QTimer:
    """Schedule a one-shot daemon thread warm-up after first paint."""
    from PySide6.QtCore import QTimer

    timer = QTimer(parent)
    timer.setSingleShot(True)

    def start() -> None:
        if cancelled():
            return
        threading.Thread(
            target=warm_paths,
            kwargs={
                "collections_path": collections_path,
                "history_path": history_path,
                "cancelled": cancelled,
            },
            name="idle-warm",
            daemon=True,
        ).start()

    timer.timeout.connect(start)
    timer.start(delay_ms)
    return timer
