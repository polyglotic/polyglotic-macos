"""Local FLAC recordings. One SQLite transaction per sentence, snapshot or session block.

The file lives beside the learning files. The recorder serializes writes. A speaker
reads one block per short transaction, so deletion can interrupt long playback.
"""

import hashlib
import io
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import closing, suppress
from functools import partial
from itertools import pairwise
from pathlib import Path
from threading import local

import numpy as np
import soundfile as sf

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.listening.clip_limits import RECENT_SECONDS, STORE_MIB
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


def _flac_frames(header: bytes) -> int | None:
    """Frame count from a 26-byte mono VAD_SAMPLE_RATE FLAC STREAMINFO header."""
    if len(header) != 26 or header[:4] != b"fLaC" or header[4] & 127:
        return None
    streaminfo = int.from_bytes(header[18:26], "big")
    rate, frames = streaminfo >> 44, streaminfo & ((1 << 36) - 1)
    if rate != VAD_SAMPLE_RATE or (streaminfo >> 41) & 7 or not frames:
        return None
    return frames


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

    def replace_recording(
        self,
        recording: Recording,
        blocks: Sequence[tuple[int, bytes]],
        *,
        history_origin_frame: int | None = None,
    ) -> None:
        """Atomically replace an owned clip's blocks without dropping it on error."""
        if not blocks:
            return
        with closing(self._open()) as db, db:
            db.execute("DELETE FROM blocks WHERE recording=?", (recording.key,))
            db.execute(
                "INSERT INTO recordings "
                "(id, session, created, mode, source, history_origin_frame, removed_at) "
                "VALUES (?,?,?,?,?,?,NULL) "
                "ON CONFLICT(id) DO UPDATE SET session=excluded.session, "
                "created=excluded.created, mode=excluded.mode, source=excluded.source, "
                "history_origin_frame=excluded.history_origin_frame, removed_at=NULL",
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
            if (frames := _flac_frames(header)) is not None:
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

    def session_span_pcm(
        self, session_id: str, source: str, start_frame: int, end_frame: int
    ) -> np.ndarray | None:
        """Extract one unambiguous, aligned int16 span from legacy session FLAC.

        Matches `recordings.source == source` strictly (fails closed if a legacy
        row stored only a display label rather than risking cross-attribution).
        """
        span = end_frame - start_frame
        if (
            not self.path.exists()
            or not source.strip()
            or start_frame < 0
            or not 0 < span <= RECENT_SECONDS * VAD_SAMPLE_RATE
        ):
            return None
        try:
            with closing(self._read()) as db:
                rows = db.execute(
                    "SELECT b.recording, b.position, r.history_origin_frame, substr(b.audio,1,26)"
                    " FROM recordings r JOIN blocks b ON b.recording=r.id"
                    " WHERE r.session=? AND r.mode=? AND r.source=? AND r.removed_at IS NULL"
                    " ORDER BY b.position, b.recording",
                    (session_id, ClipMode.SESSION, source),
                ).fetchall()
        except sqlite3.Error:
            return None
        indexed = [(k, p, o, f) for k, p, o, h in rows if (f := _flac_frames(h))]
        if not indexed:
            return None
        origin = indexed[0][2]
        if not (
            isinstance(origin, int)
            and origin <= indexed[0][1]
            and all(o == origin for _, _, o, _ in indexed)
        ):
            return None
        matched = sorted(
            (p - origin, p - origin + f, k, p)
            for k, p, _, f in indexed
            if max(p - origin, start_frame) < min(p - origin + f, end_frame)
        )
        if not matched or any(
            min(a[1], end_frame) > max(b[0], start_frame) for a, b in pairwise(matched)
        ):
            return None
        eff_start = max(start_frame, matched[0][0])
        eff_end = min(end_frame, max(b for _, b, _, _ in matched))
        if eff_end <= eff_start:
            return None
        out = np.zeros(eff_end - eff_start, dtype=np.int16)
        try:
            with closing(self._read()) as db:
                for b0, b1, key, pos in matched:
                    row = db.execute(
                        "SELECT b.audio FROM recordings r JOIN blocks b ON b.recording=r.id"
                        " WHERE r.id=? AND b.position=? AND r.removed_at IS NULL",
                        (key, pos),
                    ).fetchone()
                    if row is None:
                        return None
                    pcm, rate = sf.read(io.BytesIO(row[0]), dtype="int16")
                    if rate != VAD_SAMPLE_RATE or pcm.ndim != 1:
                        return None
                    s0, s1 = max(eff_start, b0), min(eff_end, b1)
                    out[s0 - eff_start : s1 - eff_start] = pcm[s0 - b0 : s1 - b0]
        except (sqlite3.Error, sf.LibsndfileError, OSError):
            return None
        return out

    def _sentence_meta(
        self, key: str, *, max_seconds: float = RECENT_SECONDS
    ) -> tuple[list[int], int] | None:
        """Metadata-only pre-flight for owned sentence FLAC without loading BLOBs."""
        if not self.path.exists():
            return None
        try:
            with closing(self._read()) as db:
                rows = db.execute(
                    "SELECT b.position, substr(b.audio,1,26), length(b.audio)"
                    " FROM recordings r JOIN blocks b ON b.recording=r.id"
                    " WHERE r.id=? AND r.mode=? AND r.removed_at IS NULL"
                    " ORDER BY b.position",
                    (key, ClipMode.SENTENCE),
                ).fetchall()
        except sqlite3.Error:
            return None
        if not rows:
            return None
        first_pos = end_frame = int(rows[0][0])
        total_bytes = 0
        positions: list[int] = []
        for pos, header, size in rows:
            frames = _flac_frames(header)
            if frames is None or pos < first_pos or size <= 0:
                return None
            end_frame = max(end_frame, pos + frames)
            total_bytes += int(size)
            positions.append(int(pos))
        if not 0 < (end_frame - first_pos) <= round(max_seconds * VAD_SAMPLE_RATE):
            return None
        return positions, total_bytes

    def sentence_flac_size(
        self, key: str, *, max_seconds: float = RECENT_SECONDS
    ) -> int | None:
        """Encoded byte size of a valid bounded owned sentence clip, without reading BLOBs."""
        meta = self._sentence_meta(key, max_seconds=max_seconds)
        return None if meta is None else meta[1]

    def sentence_flac(
        self,
        key: str,
        *,
        max_bytes: int | None = None,
        max_seconds: float = RECENT_SECONDS,
    ) -> bytes | None:
        """Return one verified FLAC for owned sentence `key`, bounded before load."""
        meta = self._sentence_meta(key, max_seconds=max_seconds)
        if meta is None:
            return None
        positions, total_bytes = meta
        limit = STORE_MIB.value * 1024**2
        if max_bytes is not None:
            limit = min(limit, max_bytes)
        if total_bytes > limit:
            return None
        max_frames = round(max_seconds * VAD_SAMPLE_RATE)
        parts: list[np.ndarray] = []
        end: int | None = None
        total_frames = 0
        single: bytes | None = None
        try:
            with closing(self._read()) as db:
                for pos in positions:
                    row = db.execute(
                        "SELECT b.audio FROM recordings r JOIN blocks b ON b.recording=r.id"
                        " WHERE r.id=? AND r.mode=? AND r.removed_at IS NULL AND b.position=?",
                        (key, ClipMode.SENTENCE, pos),
                    ).fetchone()
                    if row is None or len(encoded := bytes(row[0])) > limit:
                        return None
                    pcm, rate = sf.read(io.BytesIO(encoded), dtype="int16")
                    if (
                        rate != VAD_SAMPLE_RATE
                        or pcm.ndim != 1
                        or not 0 < len(pcm) <= max_frames
                        or len(encoded) < 42
                        or len(encoded) > len(pcm) * 2 + 4096
                        or encoded[26:42]
                        != hashlib.md5(pcm.astype("<i2", copy=False).tobytes()).digest()
                    ):
                        return None
                    if len(positions) == 1:
                        single = encoded
                        break
                    if end is not None and pos > end:
                        gap = pos - end
                        total_frames += gap
                        if total_frames > max_frames:
                            return None
                        parts.append(np.zeros(gap, dtype=np.int16))
                    total_frames += len(pcm)
                    if total_frames > max_frames:
                        return None
                    parts.append(pcm)
                    end = pos + len(pcm)
        except (sqlite3.Error, sf.LibsndfileError, OSError):
            return None
        if single is not None:
            return single
        combined = flac(np.concatenate(parts)) if parts else b""
        return combined if combined and len(combined) <= limit else None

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
