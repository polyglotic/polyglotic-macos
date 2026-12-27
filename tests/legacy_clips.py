"""Seed session FLAC written by versions that stored History's clock in SQLite."""

import sqlite3
from collections.abc import Sequence
from contextlib import closing

from polyglotic_desktop.platform.clip_store import ClipStore
from polyglotic_desktop.ports.clips import Recording


def seed_legacy_session(
    store: ClipStore,
    recording: Recording,
    blocks: Sequence[tuple[int, bytes]],
    *,
    origin: int | None = 0,
) -> None:
    store.append(recording, blocks)
    if origin is not None:
        connection = (
            sqlite3.connect(store.path, uri=True)
            if store._uri
            else sqlite3.connect(store.path)
        )
        with closing(connection) as db, db:
            db.execute(
                "UPDATE recordings SET history_origin_frame=? WHERE id=?",
                (origin, recording.key),
            )
