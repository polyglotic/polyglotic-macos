"""Small on-disk History profiles for deletion, restart and Undo tests."""

import io
import sqlite3
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from unittest.mock import patch

import numpy as np
import soundfile as sf
from tests.sqlite_files import MemoryDatabase

from polyglotic_desktop.adapters import sqlite_history
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.platform import clip_store
from polyglotic_desktop.platform.clip_store import flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine


def history_settings(settings: Mapping[str, object] | None) -> dict[str, object]:
    return {
        **(settings or {}),
        "history_enabled": True,
        "history_keep_for": KeepFor.FOREVER.value,
        "kept_session_notice_shown": True,
        "learning": "zh",
    }


@contextmanager
def compact_history_archive(
    *, rules: Retention | None = None
) -> Iterator[SqliteHistory]:
    """Build a tiny History seed at 512-byte pages in memory before saving once."""
    database = MemoryDatabase()
    path = Path(":memory:")
    with (
        closing(database.connect()) as keeper,
        patch.object(sqlite_history, "sqlite3", database.sqlite_for(path)),
    ):
        # Set page size before creating any table so SQLite keeps 512-byte pages.
        keeper.execute("PRAGMA page_size=512")
        keeper.execute("CREATE TABLE _page_size_init(x)")
        keeper.execute("DROP TABLE _page_size_init")
        with closing(
            sqlite_history.SqliteHistory(
                path, rules=rules or Retention(KeepFor.FOREVER)
            )
        ) as archive:
            yield archive


def seed_sessions(
    archive: SqliteHistory, at: str, text: str, *sessions: str, kept: str | None = None
) -> None:
    for session in sessions:
        header = SessionHeader(
            session, at, at, "video", "test", "en", "", "", session == kept
        )
        archive.add_lines(header, [SessionLine(session, 1, at, text, text)])


def seed_audio(
    path: Path,
    samples: np.ndarray,
    *,
    clips: tuple[tuple[str, str, ClipMode], ...],
    recordings: tuple[str, ...],
) -> None:
    # Build the tiny clip database in memory at 512-byte pages and write it once
    # to avoid per-insert rollback-journal syncs while seeding.
    database = MemoryDatabase()
    clips_path = path / "audio-clips.sqlite"
    with (
        closing(database.connect()) as keeper,
        patch.object(clip_store, "sqlite3", database.sqlite_for(clips_path)),
    ):
        keeper.execute("PRAGMA page_size=512")
        keeper.execute("PRAGMA auto_vacuum=FULL")
        keeper.execute("VACUUM")
        store = clip_store.ClipStore(clips_path)
        for identifier, session, mode in clips:
            store.append(
                Recording(identifier, session, 0, mode, "test", 0), [(0, flac(samples))]
            )
        with clips_path.open("xb") as file:
            file.write(keeper.serialize())
    audio = SessionAudio(path / "session-recordings")
    for session in recordings:
        recording = audio.open(session, "fixture", "Fixture", 0)
        recording.write(samples.astype(np.float32) / 32768)
        recording.close()


class ReadOnlyClips:
    """Inspect persisted audio-clips.sqlite state without triggering purge writes."""

    def __init__(self, path: Path) -> None:
        self._uri = path.absolute().as_uri() + "?mode=ro"

    def has(self, key: str) -> bool:
        with closing(sqlite3.connect(self._uri, uri=True)) as db:
            return (
                db.execute(
                    "SELECT 1 FROM recordings r JOIN blocks b ON b.recording=r.id "
                    "WHERE r.id=? AND r.removed_at IS NULL LIMIT 1",
                    (key,),
                ).fetchone()
                is not None
            )

    def playback(self, key: str) -> list[tuple[bytes, int]]:
        with closing(sqlite3.connect(self._uri, uri=True)) as db:
            rows = db.execute(
                "SELECT b.position, b.audio FROM blocks b "
                "JOIN recordings r ON r.id=b.recording "
                "WHERE b.recording=? AND r.removed_at IS NULL "
                "ORDER BY b.position",
                (key,),
            ).fetchall()
        out: list[tuple[bytes, int]] = []
        end: int | None = None
        for last, encoded in rows:
            pcm, rate = sf.read(io.BytesIO(encoded), dtype="int16")
            while end is not None and end < last:
                n = min(rate, last - end)
                out.append((bytes(n * 2), rate))
                end += n
            out.append((pcm.tobytes(), rate))
            end = last + len(pcm)
        return out
