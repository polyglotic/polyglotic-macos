"""Local FLAC for saved sentences and playback of old snapshots and sessions.

The file lives beside the learning files. The recorder serializes writes. A speaker
reads one block per short transaction, so deletion can interrupt long playback.
"""

import hashlib
import io
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import closing, suppress
from dataclasses import asdict
from functools import partial
from itertools import pairwise
from pathlib import Path
from threading import local
from urllib.parse import unquote

import numpy as np
import soundfile as sf

from polyglotic_desktop.app.transcript_player import RecordedSession, Stretch
from polyglotic_desktop.core.listening.clip_limits import RECENT_SECONDS, STORE_MIB
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.ports.clips import ClipMode, Recording

type _Blocks = Sequence[tuple[int, bytes]]
type _Index = list[tuple[str, int, int]]  # recording, position, frames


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


def _block(db: sqlite3.Connection, key: str, position: int) -> bytes:
    row = db.execute(
        "SELECT b.audio FROM recordings r JOIN blocks b ON b.recording=r.id"
        " WHERE r.id=? AND b.position=? AND r.removed_at IS NULL",
        (key, position),
    ).fetchone()
    if row is None:
        raise OSError("Session audio is no longer available")
    return row[0]


def _is_uri(target: Path | str) -> bool:
    return isinstance(target, str) and target.startswith("file:")


def _is_memory(target: Path | str) -> bool:
    if str(target) == ":memory:":
        return True
    if not _is_uri(target):
        return False
    assert isinstance(target, str)
    _, sep, tail = target.partition("?")
    if not sep:
        return False
    # SQLite applies duplicate URI query parameters last-value-wins and
    # percent-decodes keys/values without treating '+' as a space.
    params: dict[str, str] = {}
    for part in tail.split("#", 1)[0].split("&"):
        if "=" in part:
            key, value = part.split("=", 1)
            params[unquote(key)] = unquote(value)
    return params.get("vfs") == "memdb" or params.get("mode") == "memory"


class ClipStore:
    def __init__(self, path: Path | str) -> None:
        self.path: Path | str = path
        self._uri = _is_uri(path)
        self._memory = _is_memory(path)
        # A locked startup defers migration to the first read. Marked clips
        # stay hidden until the next successful startup purge.
        self._ready = False
        if self._exists():
            with suppress(sqlite3.Error):
                self.purge_removed()

    def _exists(self) -> bool:
        if self._uri or self._memory:
            return True
        return self.path.exists() if not isinstance(self.path, str) else False

    def _connect(self) -> sqlite3.Connection:
        if self._uri:
            return sqlite3.connect(self.path, uri=True)
        return sqlite3.connect(self.path)

    def _open(self) -> sqlite3.Connection:
        db = self._connect()
        try:
            # Reapplying FULL (1) dirties the header even for a no-op delete.
            if db.execute("PRAGMA auto_vacuum").fetchone() != (1,):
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
        """Retry a failed schema step before opening a plain read connection."""
        if not self._ready:
            with closing(self._open()) as db, db:
                pass
        return self._connect()

    def append(self, recording: Recording, blocks: _Blocks) -> None:
        self._write(recording, blocks, replace=False)

    def replace_recording(self, recording: Recording, blocks: _Blocks) -> None:
        """Atomically replace an owned clip's blocks without dropping it on error."""
        self._write(recording, blocks, replace=True)

    def _write(self, recording: Recording, blocks: _Blocks, *, replace: bool) -> None:
        if not blocks:
            return
        with closing(self._open()) as db, db:
            if replace:
                db.execute("DELETE FROM blocks WHERE recording=?", (recording.key,))
            db.execute(
                "INSERT INTO recordings (id,session,created,mode,source) "
                "VALUES (:key,:session,:created,:mode,:source) ON CONFLICT(id) "
                + (
                    "DO UPDATE SET session=excluded.session, created=excluded.created, "
                    "mode=excluded.mode, source=excluded.source, "
                    "history_origin_frame=NULL, removed_at=NULL"
                    if replace
                    else "DO NOTHING"
                ),
                asdict(recording),
            )
            db.executemany(
                "INSERT INTO blocks VALUES (?,?,?)",
                ((recording.key, pos, audio) for pos, audio in blocks),
            )

    def recordings(self) -> list[Recording]:
        if not self._exists():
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
        if not self._exists():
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
        if not self._exists():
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

    def _session_index(
        self, session: str, source: str | None = None
    ) -> tuple[_Index, int | None, int]:
        """Index headers only. A cut needs one proven History epoch per source."""
        indexed: _Index = []
        size = 0
        origins = set()
        if self._exists():
            try:
                with closing(self._read()) as db:
                    rows = db.execute(
                        "SELECT b.recording,b.position,r.history_origin_frame,"
                        " substr(b.audio,1,26),length(b.audio)"
                        " FROM recordings r JOIN blocks b ON b.recording=r.id"
                        " WHERE r.session=? AND r.mode=? AND r.removed_at IS NULL"
                        " AND (? IS NULL OR r.source=?) ORDER BY b.position,b.recording",
                        (session, ClipMode.SESSION, source, source),
                    )
                    for key, pos, origin, header, length in rows:
                        if frames := _flac_frames(header):
                            indexed.append((key, pos, frames))
                            origins.add(origin)
                            size += length
            except sqlite3.Error:
                return [], None, 0
        epoch = origins.pop() if len(origins) == 1 else None
        if not isinstance(epoch, int) or epoch > indexed[0][1]:
            epoch = None
        return indexed, epoch, size

    def session_audio(self, session_id: str) -> RecordedSession | None:
        """Unaligned legacy recordings still play from their first block."""
        indexed, epoch, encoded_bytes = self._session_index(session_id)
        if not indexed:
            return None
        origin = indexed[0][1] if epoch is None else epoch
        cache = local()

        def read(key: str, position: int, offset: int, count: int) -> np.ndarray:
            if getattr(cache, "key", None) != (key, position):
                with closing(self._read()) as db:
                    data = _block(db, key, position)
                cache.pcm, _ = sf.read(io.BytesIO(data), dtype="float32")
                cache.key = (key, position)
            return cache.pcm[offset : offset + count]

        rate = VAD_SAMPLE_RATE
        stretches = tuple(
            Stretch(key, (pos - origin) * 1000 / rate, rate, n, partial(read, key, pos))
            for key, pos, n in indexed
        )
        return RecordedSession(
            stretches,
            rate,
            has_history_timing=epoch is not None,
            encoded_bytes=encoded_bytes,
        )

    def session_span_pcm(
        self,
        session_id: str,
        source: str,
        start_frame: int,
        end_frame: int,
        *,
        required_frames: tuple[int, ...] = (),
    ) -> np.ndarray | None:
        """Extract one unambiguous, aligned int16 span from legacy session FLAC.

        Each required History frame must come from a decoded block.
        Matches `recordings.source == source` strictly (fails closed if a legacy
        row stored only a display label rather than risking cross-attribution).
        """
        span = end_frame - start_frame
        if (
            not source.strip()
            or start_frame < 0
            or not 0 < span <= RECENT_SECONDS * VAD_SAMPLE_RATE
        ):
            return None
        indexed, origin, _ = self._session_index(session_id, source)
        if origin is None:
            return None
        matched = sorted(
            (p - origin, p - origin + f, k, p)
            for k, p, f in indexed
            if max(p - origin, start_frame) < min(p - origin + f, end_frame)
        )
        if not matched or any(a[1] > b[0] for a, b in pairwise(matched)):
            return None
        eff_start = max(start_frame, matched[0][0])
        eff_end = min(end_frame, matched[-1][1])
        out = np.zeros(eff_end - eff_start, dtype=np.int16)
        missing = set(required_frames)
        try:
            with closing(self._read()) as db:
                for b0, b1, key, pos in matched:
                    data = _block(db, key, pos)
                    s0, s1 = max(eff_start, b0), min(eff_end, b1)
                    chunk, rate = sf.read(
                        io.BytesIO(data), start=s0 - b0, frames=s1 - s0, dtype="int16"
                    )
                    if rate != VAD_SAMPLE_RATE or chunk.shape != (s1 - s0,):
                        return None
                    out[s0 - eff_start : s1 - eff_start] = chunk
                    missing = {f for f in missing if not s0 <= f < s1}
        except (sqlite3.Error, sf.LibsndfileError, OSError):
            return None
        return None if missing else out

    def _sentence_meta(
        self, key: str, *, max_seconds: float = RECENT_SECONDS
    ) -> tuple[list[int], int] | None:
        """Metadata-only pre-flight for owned sentence FLAC without loading BLOBs."""
        if not self._exists():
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
        """Hide a recording while Undo can still restore it."""
        if not self._exists():
            return
        stamp = time.time() if at is None else at
        with closing(self._open()) as db, db:
            db.execute("UPDATE recordings SET removed_at=? WHERE id=?", (stamp, key))

    def unmark_removed(self, key: str) -> None:
        """Clear a pending removal mark when Undo restores the sentence."""
        if not self._exists():
            return
        with closing(self._open()) as db, db:
            db.execute("UPDATE recordings SET removed_at=NULL WHERE id=?", (key,))

    def purge_removed(self) -> int:
        """Delete every recording still marked removed (e.g. from a prior crash)."""
        if not self._exists():
            return 0
        with closing(self._open()) as db, db:
            cursor = db.execute("DELETE FROM recordings WHERE removed_at IS NOT NULL")
            return cursor.rowcount

    def discard_session(self, session_id: str) -> None:
        self.discard_history_recordings((session_id,))

    def discard_history_recordings(self, session_ids: tuple[str, ...]) -> None:
        if session_ids and self._exists():
            with closing(self._open()) as db, db:
                db.executemany(
                    "DELETE FROM recordings WHERE session=? AND mode=?",
                    ((session_id, ClipMode.SESSION) for session_id in session_ids),
                )

    def delete(
        self, *, sentence: str | None = None, session: str | None = None
    ) -> None:
        if not self._exists():
            return
        with closing(self._open()) as db, db:
            if sentence is not None:
                db.execute("DELETE FROM recordings WHERE id=?", (sentence,))
            elif session is not None:
                db.execute("DELETE FROM recordings WHERE session=?", (session,))
            else:
                db.execute("DELETE FROM recordings")
