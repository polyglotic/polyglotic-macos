"""Crash-tolerant whole-session audio in the learner's non-roaming data folder."""

from __future__ import annotations

import errno
import json
import shutil
import threading
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import pairwise
from pathlib import Path
from stat import S_ISREG
from typing import Any

import numpy as np
import soundfile as sf

from polyglotic_desktop.app.transcript_player import FloatPcm, RecordedSession, Stretch
from polyglotic_desktop.core.listening.clip_limits import (
    MIN_FREE_GIB,
    OPUS_BITRATE_KBPS,
    RECENT_SECONDS,
)
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.opus import opus_compression_level
from polyglotic_desktop.ports.clips import InterruptedRecording, RecoveryChoice


class SessionAudio:
    """Own session Opus files; callers serialize writes on the clip worker."""

    def __init__(
        self,
        root: Path,
        *,
        choose_recovery: Callable[[InterruptedRecording], RecoveryChoice] | None = None,
        pending_deletions: Iterable[str] = (),
        recover_on_open: bool = True,
    ) -> None:
        self.root = root
        self._condition = threading.Condition()
        self._readers: dict[str, int] = {}
        self._pending_deletions = set(pending_deletions)
        if recover_on_open:
            self.recover(choose_recovery)

    def prevent_playback(self, session: str) -> None:
        """Keep new readers out while a confirmed deletion can be retried."""
        with self._condition:
            self._pending_deletions.add(session)

    def recover(
        self,
        choose: Callable[[InterruptedRecording], RecoveryChoice] | None = None,
    ) -> None:
        """Recover verified interrupted audio according to the archive's choice."""
        try:
            sidecars = sorted(self.root.glob("*/*.json"))
        except OSError:
            return
        for sidecar in sidecars:
            if sidecar.parent.name in self._pending_deletions:
                continue
            metadata = _read_sidecar(sidecar)
            if metadata is None or metadata.get("end_ms") is not None:
                continue
            start_ms = metadata.get("start_ms")
            if not isinstance(start_ms, int) or start_ms < 0:
                continue
            audio = sidecar.with_suffix(".opus")
            if any(path.is_symlink() for path in (sidecar.parent, sidecar, audio)):
                continue
            try:
                info = sf.info(audio)
            except sf.LibsndfileError:  # missing, or not parsed
                if not _headers_only(audio):
                    continue  # may hold audio: kept as it is
                info = None
            except OSError:
                continue  # can't be opened now: kept, tried again next start
            if info is None or info.frames == 0:
                # Ended before its first packet: nothing to play, so nothing
                # is kept.
                with suppress(OSError):  # held open: left for the next start
                    self._remove_empty(audio, sidecar)
                continue
            if info.subtype != "OPUS":
                continue
            end_ms = start_ms + round(1000 * info.frames / info.samplerate)
            if choose is not None:
                source, label = metadata.get("source"), metadata.get("label")
                if not isinstance(source, str) or not isinstance(label, str):
                    continue
                try:
                    # User-created directory names and unreadable files remain untouched.
                    uuid.UUID(sidecar.parent.name)
                    ended_at = datetime.fromtimestamp(audio.stat().st_mtime, UTC)
                    origin = ended_at - timedelta(milliseconds=end_ms)
                except (OSError, OverflowError, ValueError):
                    continue
                choice = choose(
                    InterruptedRecording(
                        sidecar.parent.name, source, label, origin, ended_at
                    )
                )
                if choice is RecoveryChoice.RETRY:
                    continue
                if choice is RecoveryChoice.DISCARD:
                    with suppress(OSError):  # leave the marker for a later retry
                        self.delete(sidecar.parent.name)
                    continue
            metadata["end_ms"] = end_ms
            with suppress(OSError):  # an unwritable marker can be retried next launch
                self._write_sidecar(sidecar, metadata)

    def _folder(self, session: str) -> Path | None:
        if session in {"", ".", ".."} or Path(session).name != session:
            return None
        folder = self.root / session
        return None if folder.is_symlink() or folder.is_junction() else folder

    def recorded_session(
        self,
        session: str,
        *,
        live_source: str | None = None,
        include_open: bool = False,
    ) -> RecordedSession | None:
        """Read History offsets, allowing emitted Opus pages for live sources."""
        folder = self._folder(session)
        if folder is None or session in self._pending_deletions:
            return None
        stretches: list[Stretch] = []
        encoded_bytes: int | None = 0
        for sidecar in sorted(folder.glob("*.json")):
            metadata = _read_sidecar(sidecar)
            if metadata is None:
                continue
            start_ms, end_ms = metadata.get("start_ms"), metadata.get("end_ms")
            if not isinstance(start_ms, int) or start_ms < 0:
                continue
            if live_source is not None and metadata.get("source") != live_source:
                continue
            open_stretch = (live_source is not None or include_open) and end_ms is None
            if not open_stretch and (not isinstance(end_ms, int) or end_ms < start_ms):
                continue
            filename = sidecar.with_suffix(".opus").name
            try:
                with self.read(session, filename) as path:
                    info = sf.info(path)
                    if info.subtype != "OPUS" or info.frames <= 0:
                        continue
                    if encoded_bytes is not None:
                        try:
                            stat = path.stat(follow_symlinks=False)
                        except OSError:
                            encoded_bytes = None
                        else:
                            encoded_bytes = (
                                encoded_bytes + stat.st_size
                                if S_ISREG(stat.st_mode)
                                else None
                            )
            except (OSError, sf.LibsndfileError):
                continue
            stretches.append(
                Stretch(
                    filename,
                    start_ms,
                    info.samplerate,
                    info.frames,
                    partial(self._read_frames, session, filename),
                )
            )
        if not stretches:
            return None
        return RecordedSession(
            tuple(stretches),
            VAD_SAMPLE_RATE,
            has_history_timing=True,
            encoded_bytes=encoded_bytes,
        )

    def span_pcm(
        self,
        session: str,
        source_id: str,
        start_frame: int,
        end_frame: int,
        *,
        required_frames: tuple[int, ...] = (),
        allow_pending_deletion: bool = False,
    ) -> np.ndarray | None:
        """Extract one unambiguous, bounded int16 span for `source_id`.

        Each required History frame must come from a decoded stretch.
        """
        span = end_frame - start_frame
        folder = self._folder(session)
        if (
            folder is None
            or (not allow_pending_deletion and session in self._pending_deletions)
            or not source_id.strip()
            or start_frame < 0
            or not 0 < span <= RECENT_SECONDS * VAD_SAMPLE_RATE
        ):
            return None
        matched: list[tuple[int, int, str, int, int]] = []
        for sidecar in sorted(folder.glob("*.json")):
            meta = _read_sidecar(sidecar)
            if meta is None or meta.get("source") != source_id:
                continue
            s0, s1 = meta.get("start_ms"), meta.get("end_ms")
            if type(s0) is not int or type(s1) is not int or not 0 <= s0 <= s1:
                continue
            name = sidecar.with_suffix(".opus").name
            try:
                with self.read(
                    session, name, allow_pending_deletion=allow_pending_deletion
                ) as path:
                    info = sf.info(path)
                if info.subtype != "OPUS" or info.frames <= 0:
                    continue
            except (OSError, sf.LibsndfileError):
                continue
            st0 = round(s0 * VAD_SAMPLE_RATE / 1000)
            st1 = st0 + round(info.frames * VAD_SAMPLE_RATE / info.samplerate)
            if max(st0, start_frame) < min(st1, end_frame):
                matched.append((st0, st1, name, info.samplerate, info.frames))
        matched.sort()
        if not matched or any(a[1] > b[0] for a, b in pairwise(matched)):
            return None
        eff0 = max(start_frame, matched[0][0])
        eff1 = min(end_frame, matched[-1][1])
        out = np.zeros(eff1 - eff0, dtype=np.float32)
        missing = set(required_frames)
        for st0, st1, name, rate, raw_frames in matched:
            s0, s1 = max(eff0, st0), min(eff1, st1)
            want = s1 - s0
            off, cnt = s0 - st0, want
            if rate != VAD_SAMPLE_RATE:
                off = round(off * rate / VAD_SAMPLE_RATE)
                cnt = min(
                    raw_frames - off, max(1, round(want * rate / VAD_SAMPLE_RATE))
                )
                if off < 0 or off >= raw_frames or cnt <= 0:
                    continue
            try:
                chunk = self._read_frames(
                    session,
                    name,
                    off,
                    cnt,
                    allow_pending_deletion=allow_pending_deletion,
                )
            except (OSError, sf.LibsndfileError):
                return None
            if required_frames and len(chunk) != cnt:
                return None
            if rate != VAD_SAMPLE_RATE and len(chunk):
                chunk = np.interp(
                    np.linspace(0.0, 1.0, want, endpoint=False),
                    np.linspace(0.0, 1.0, len(chunk), endpoint=False),
                    chunk,
                ).astype(np.float32)
            take = min(want, len(chunk))
            out[s0 - eff0 : s0 - eff0 + take] = chunk[:take]
            missing = {f for f in missing if not s0 <= f < s0 + take}
        if missing:
            return None
        return np.rint(np.clip(out, -1, 32767 / 32768) * 32768).astype(np.int16)

    def _read_frames(
        self,
        session: str,
        name: str,
        offset: int,
        frames: int,
        *,
        allow_pending_deletion: bool = False,
    ) -> FloatPcm:
        # Read and close a bounded block like the FLAC player. A deleted
        # recording should interrupt playback instead of pinning the file.
        try:
            with self.read(
                session, name, allow_pending_deletion=allow_pending_deletion
            ) as path:
                samples, _ = sf.read(
                    path, start=offset, frames=frames, dtype="float32", always_2d=True
                )
        except sf.LibsndfileError as error:
            raise OSError("Session audio is no longer available") from error
        return samples.mean(axis=1, dtype=np.float32)

    def open(
        self, session: str, source: str, label: str, start_ms: int
    ) -> SessionAudioWriter:
        self.check_free_space()
        with self._condition:  # not while an empty stretch removes the folder
            folder = self.root / session
            folder.mkdir(parents=True, exist_ok=True)
            stem = folder / f"{start_ms:012d}-{uuid.uuid4().hex}"
            try:
                writer = SessionAudioWriter(stem, source, label, start_ms)
            except (OSError, sf.LibsndfileError, ValueError):
                with suppress(OSError):
                    stem.with_suffix(".json.tmp").unlink(missing_ok=True)
                    self._remove_empty(
                        stem.with_suffix(".opus"), stem.with_suffix(".json")
                    )
                raise
        writer.owner = self
        return writer

    def _remove_empty(self, audio: Path, sidecar: Path) -> None:
        """Remove a stretch with no audio, and its folder if that leaves the
        folder empty and nothing is reading its session."""
        with self._condition:
            audio.unlink(missing_ok=True)
            sidecar.unlink(missing_ok=True)
            folder = audio.parent
            if (
                not self._readers.get(folder.name, 0)
                and folder.is_dir()
                and not any(folder.iterdir())
            ):
                folder.rmdir()

    def check_free_space(self) -> None:
        if self.free_gib() >= MIN_FREE_GIB.value:
            return
        raise OSError(errno.ENOSPC, "Not enough free space for session audio")

    def free_gib(self) -> float:
        self.root.mkdir(parents=True, exist_ok=True)
        return shutil.disk_usage(self.root).free / 1024**3

    @contextmanager
    def read(
        self, session: str, name: str, *, allow_pending_deletion: bool = False
    ) -> Iterator[Path]:
        """Pin a recording until a player closes it (notably required on Windows)."""
        with self._condition:
            if not allow_pending_deletion and session in self._pending_deletions:
                raise FileNotFoundError("Session recording is being deleted")
            self._readers[session] = self._readers.get(session, 0) + 1
        try:
            yield self.root / session / name
        finally:
            with self._condition:
                self._readers[session] -= 1
                self._condition.notify_all()

    def delete(self, session: str) -> None:
        with self._condition:
            while self._readers.get(session, 0):
                self._condition.wait()
            folder = self._folder(session)
            if folder is not None and folder.is_dir():
                for item in folder.iterdir():
                    item.unlink()
                folder.rmdir()

    def delete_all(self) -> None:
        """Delete every session's recordings, each once its readers close."""
        if not self.root.exists():
            return
        first_error: OSError | None = None
        for folder in sorted(self.root.iterdir()):
            if folder.is_dir():
                try:
                    self.delete(folder.name)
                except OSError as error:
                    if first_error is None:
                        first_error = error
        if first_error is not None:
            raise first_error

    @staticmethod
    def _write_sidecar(path: Path, metadata: dict[str, Any]) -> None:
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(metadata, sort_keys=True), encoding="utf-8")
        temporary.replace(path)


HEADERS_ONLY_BYTES = 1024
"""Bytes, at most, of a stretch that ended before its first packet: the Ogg
Opus headers alone, 869 bytes from today's libsndfile. A file libsndfile
can't parse is removed at start only if it is no bigger than this, leaving
room for a longer encoder tag; anything larger may hold audio and is kept."""


def _read_sidecar(sidecar: Path) -> dict[str, Any] | None:
    try:
        metadata = json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return metadata if isinstance(metadata, dict) else None


def _headers_only(audio: Path) -> bool:
    """Whether a stretch's file is missing or no bigger than its headers."""
    try:
        return audio.stat().st_size <= HEADERS_ONLY_BYTES
    except FileNotFoundError:
        return True
    except OSError:
        return False


FLUSH_EVERY_FRAMES = VAD_SAMPLE_RATE // 2
"""Batch Ogg/Opus flushes to ~0.5 s of audio instead of every tiny packet."""


class SessionAudioWriter:
    owner: SessionAudio | None = None
    """The `SessionAudio` that opened it, whose lock an empty close takes."""

    def __init__(self, stem: Path, source: str, label: str, start_ms: int) -> None:
        self.path = stem.with_suffix(".opus")
        self.sidecar = stem.with_suffix(".json")
        self.metadata: dict[str, Any] = {
            "source": source,
            "label": label,
            "start_ms": start_ms,
            "sample_rate": VAD_SAMPLE_RATE,
            "channels": 1,
            "end_ms": None,
            "bitrate_kbps": OPUS_BITRATE_KBPS.value,
        }
        SessionAudio._write_sidecar(self.sidecar, self.metadata)
        # Match libsndfile's documented Opus mapping (platform.opus).
        # Opus remains variable-rate, so the resulting file varies with speech.
        self.file = sf.SoundFile(
            self.path,
            "w",
            samplerate=VAD_SAMPLE_RATE,
            channels=1,
            format="OGG",
            subtype="OPUS",
            compression_level=opus_compression_level(OPUS_BITRATE_KBPS.value * 1000),
        )
        self.frames = 0
        self._unflushed_frames = 0

    def write(self, samples: np.ndarray) -> None:
        self.file.write(samples)
        count = len(samples)
        self.frames += count
        self._unflushed_frames += count
        if self._unflushed_frames >= FLUSH_EVERY_FRAMES:
            self.file.flush()
            self._unflushed_frames = 0

    def seal(self) -> None:
        """Finish the Opus stream and leave its sidecar open for crash recovery."""
        if not self.file.closed:
            self._unflushed_frames = 0
            self.file.close()

    def close(self) -> None:
        self.seal()
        if self.frames == 0 and self.owner is not None:
            self.owner._remove_empty(self.path, self.sidecar)
            return
        self.metadata["end_ms"] = self.metadata["start_ms"] + round(
            self.frames * 1000 / VAD_SAMPLE_RATE
        )
        SessionAudio._write_sidecar(self.sidecar, self.metadata)
