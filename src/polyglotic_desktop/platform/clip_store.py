"""Local FLAC recordings. One SQLite transaction per sentence, snapshot or session block.

The file lives beside the learning files. The recorder serializes writes. A speaker
reads one block per short transaction, so deletion can interrupt long playback.
"""

import io
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import closing, suppress
from functools import partial
from pathlib import Path
from threading import local

import numpy as np
import soundfile as sf

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.listening.clip_limits import STORE_MIB
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.ports.clips import ClipMode, Recording


def flac(pcm: np.ndarray) -> bytes:
    out = io.BytesIO()
    sf.write(
        out,
        pcm,
        VAD_SAMPLE_RATE,
        format="FLAC",
        subtype="PCM_16",
        compression_level=0.0,
    )
    return out.getvalue()


class ClipStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        # If the start's schema step failed (a locked file), the first read
        # retries it. A marked recording stays hidden until the next start
        # purges it, even when migration from an earlier schema was delayed.
        self._ready = False
        if self.path.exists():
            with suppress(sqlite3.Error):
                self.purge_removed()

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path)
        try:
            db.execute("PRAGMA auto_vacuum=FULL")
            page = db.execute("PRAGMA page_size").fetchone()[0]
            db.execute(f"PRAGMA max_page_count={STORE_MIB.value * 1024**2 // page}")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            if not self._ready:
                with db:
                    # Serialize schema inspection and migration with other openers.
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""CREATE TABLE IF NOT EXISTS recordings (
                        id TEXT PRIMARY KEY, session TEXT NOT NULL, created REAL NOT NULL,
                        mode TEXT NOT NULL, source TEXT NOT NULL, removed_at REAL,
                        history_origin_frame INTEGER)""")
                    db.execute("""CREATE TABLE IF NOT EXISTS blocks (
                        recording TEXT REFERENCES recordings(id) ON DELETE CASCADE,
                        position INTEGER, audio BLOB NOT NULL, PRIMARY KEY(recording, position))""")
                    columns = {
                        row[1] for row in db.execute("PRAGMA table_info(recordings)")
                    }
                    if "removed_at" not in columns:
                        db.execute("ALTER TABLE recordings ADD COLUMN removed_at REAL")
                    if "history_origin_frame" not in columns:
                        db.execute(
                            "ALTER TABLE recordings ADD COLUMN history_origin_frame INTEGER"
                        )
        except BaseException:
            db.close()
            raise
        self._ready = True
        return db

    def _read(self) -> sqlite3.Connection:
        """A plain connection for a read, without `_open`'s writes once the
        schema step has run; until then the step is retried first."""
        if not self._ready:
            with closing(self._open()) as db, db:
                pass
        return sqlite3.connect(self.path)

    def append(
        self,
        recording: Recording,
        blocks: Sequence[tuple[int, bytes]],
        *,
        history_origin_frame: int | None = None,
    ) -> None:
        if not blocks:
            return
        with closing(self._open()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO recordings "
                "(id, session, created, mode, source, history_origin_frame) "
                "VALUES (?,?,?,?,?,?)",
                (
                    recording.key,
                    recording.session,
                    recording.created,
                    recording.mode,
                    recording.source,
                    history_origin_frame,
                ),
            )
            db.executemany(
                "INSERT INTO blocks VALUES (?,?,?)",
                ((recording.key, pos, audio) for pos, audio in blocks),
            )

    def recordings(self) -> list[Recording]:
        if not self.path.exists():
            return []
        with closing(self._open()) as db:
            return [
                Recording(*row)
                for row in db.execute("""
                SELECT id,session,created,mode,source,SUM(length(audio))
                FROM recordings JOIN blocks ON id=recording
                WHERE removed_at IS NULL
                GROUP BY id ORDER BY created DESC
            """)
            ]

    def has(self, key: str) -> bool:
        """Whether recording `key` (a saved sentence's id) has any audio: one
        indexed read, without `_open`'s writes once the schema step has run."""
        if not self.path.exists():
            return False
        try:
            with closing(self._read()) as db:
                found = db.execute(
                    "SELECT 1 FROM recordings r JOIN blocks b ON b.recording=r.id "
                    "WHERE r.id=? AND r.removed_at IS NULL LIMIT 1",
                    (key,),
                ).fetchone()
        except sqlite3.Error:
            return False
        return found is not None

    def playback(self, key: str) -> Iterator[tuple[bytes, int]]:
        if not self.path.exists():
            return
        last = -1
        end = None
        with closing(self._read()) as db:
            while True:
                row = db.execute(
                    "SELECT b.position, b.audio FROM blocks b "
                    "JOIN recordings r ON r.id=b.recording "
                    "WHERE b.recording=? AND r.removed_at IS NULL AND b.position>? "
                    "ORDER BY b.position LIMIT 1",
                    (key, last),
                ).fetchone()
                if row is None:
                    return
                last, encoded = row
                pcm, rate = sf.read(io.BytesIO(encoded), dtype="int16")
                # Capture can go quiet between packets. Keep the clock of the recording.
                while end is not None and end < last:
                    n = min(rate, last - end)
                    yield bytes(n * 2), rate
                    end += n
                yield pcm.tobytes(), rate
                end = last + len(pcm)

    def session_audio(self, session_id: str) -> RecordedSession | None:
        """Index only session FLAC headers and decode blocks on demand."""
        if not self.path.exists():
            return None
        try:
            with closing(self._read()) as db:
                rows = db.execute(
                    "SELECT b.recording, b.position, r.history_origin_frame,"
                    " substr(b.audio,1,26), length(b.audio)"
                    " FROM recordings r JOIN blocks b ON b.recording=r.id"
                    " WHERE r.session=? AND r.mode=? AND r.removed_at IS NULL"
                    " ORDER BY b.position, b.recording",
                    (session_id, ClipMode.SESSION),
                ).fetchall()
        except sqlite3.Error:
            return None
        cache = local()

        def read(key: str, position: int, offset: int, count: int) -> np.ndarray:
            if getattr(cache, "key", None) != (key, position):
                with closing(self._read()) as db:
                    row = db.execute(
                        "SELECT b.audio FROM recordings r JOIN blocks b ON b.recording=r.id"
                        " WHERE r.id=? AND b.position=? AND r.removed_at IS NULL",
                        (key, position),
                    ).fetchone()
                if row is None:
                    raise OSError("Session audio is no longer available")
                cache.pcm, _ = sf.read(io.BytesIO(row[0]), dtype="float32")
                cache.key = (key, position)
            return cache.pcm[offset : offset + count]

        indexed: list[tuple[str, int, int | None, int]] = []
        encoded_bytes = 0
        for key, position, origin, header, size in rows:
            # FLAC STREAMINFO packs sample rate, channels, sample size and
            # total frame count into the eight bytes starting at offset 18.
            if len(header) != 26 or header[:4] != b"fLaC" or header[4] & 127:
                continue
            streaminfo = int.from_bytes(header[18:26], "big")
            rate, frames = streaminfo >> 44, streaminfo & ((1 << 36) - 1)
            if rate != VAD_SAMPLE_RATE or (streaminfo >> 41) & 7 or not frames:
                continue
            indexed.append((key, position, origin, frames))
            encoded_bytes += size
        if not indexed:
            return None
        _, first_position, history_origin, _ = indexed[0]
        # Every block must have the same History epoch and begin at or after it.
        # A legacy recording still plays from its first block without claiming
        # to share the transcript's clock.
        aligned = (
            isinstance(history_origin, int)
            and history_origin <= first_position
            and all(origin == history_origin for _, _, origin, _ in indexed)
        )
        origin = history_origin if aligned else first_position
        assert origin is not None
        stretches = tuple(
            Stretch(
                key,
                (position - origin) * 1000 / VAD_SAMPLE_RATE,
                VAD_SAMPLE_RATE,
                frames,
                partial(read, key, position),
            )
            for key, position, _, frames in indexed
        )
        return RecordedSession(
            stretches,
            VAD_SAMPLE_RATE,
            has_history_timing=aligned,
            encoded_bytes=encoded_bytes,
        )

    def mark_removed(self, key: str, *, at: float | None = None) -> None:
        """Hide a recording while Undo can still restore it (polyglotic-hq 1424)."""
        if not self.path.exists():
            return
        stamp = time.time() if at is None else at
        with closing(self._open()) as db, db:
            db.execute("UPDATE recordings SET removed_at=? WHERE id=?", (stamp, key))

    def unmark_removed(self, key: str) -> None:
        """Clear a pending removal mark when Undo restores the sentence."""
        if not self.path.exists():
            return
        with closing(self._open()) as db, db:
            db.execute("UPDATE recordings SET removed_at=NULL WHERE id=?", (key,))

    def purge_removed(self) -> int:
        """Delete every recording still marked removed (e.g. from a prior crash)."""
        if not self.path.exists():
            return 0
        with closing(self._open()) as db, db:
            cursor = db.execute("DELETE FROM recordings WHERE removed_at IS NOT NULL")
            return cursor.rowcount

    def discard_session(self, session_id: str) -> None:
        self.discard_history_recordings((session_id,))

    def discard_history_recordings(self, session_ids: tuple[str, ...]) -> None:
        if session_ids and self.path.exists():
            with closing(self._open()) as db, db:
                db.executemany(
                    "DELETE FROM recordings WHERE session=? AND mode=?",
                    ((session_id, ClipMode.SESSION) for session_id in session_ids),
                )

    def delete(
        self, *, sentence: str | None = None, session: str | None = None
    ) -> None:
        if not self.path.exists():
            return
        with closing(self._open()) as db, db:
            if sentence is not None:
                db.execute("DELETE FROM recordings WHERE id=?", (sentence,))
            elif session is not None:
                db.execute("DELETE FROM recordings WHERE session=?", (session,))
            else:
                db.execute("DELETE FROM recordings")
