"""One optional tap on the caption capture. Only the serial worker touches samples or disk."""

import errno
import io
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass
from functools import partial
from logging import getLogger

import numpy as np
import soundfile as sf

from polyglotic_desktop.core.listening.clip_limits import (
    BACKLOG_BYTES,
    BLOCK_SECONDS,
    HISTORY_MIB,
    MARGIN,
    RECENT_SECONDS,
    SESSION_GAP_FILL_SECONDS,
)
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE as RATE
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio, SessionAudioWriter
from polyglotic_desktop.ports.clips import CaptionRefs, ClipMode, Recording

log = getLogger(__name__)
_STORAGE_ERRORS = (OSError, sqlite3.Error, sf.LibsndfileError, ValueError)


class _Ring:
    """Absolute capture sample indices; a missing packet reads back as silence."""

    def __init__(self, seconds: int) -> None:
        self.pcm = np.zeros(seconds * RATE, dtype=np.int16)
        self.first = self.end = 0

    def write(self, at: int, pcm: np.ndarray) -> None:
        size = len(self.pcm)
        end = at + len(pcm)
        if self.end and end <= self.end:
            return
        if not self.end:
            self.first = at
        elif at - self.end >= size:
            self.pcm.fill(0)
        elif at > self.end:
            self._put(self.end, np.zeros(at - self.end, dtype=np.int16))
        if self.end > at:
            pcm = pcm[self.end - at :]
            at = self.end
        self._put(max(at, end - size), pcm[-size:])
        self.end = end
        self.first = max(self.first, end - size)

    def _put(self, at: int, pcm: np.ndarray) -> None:
        start = at % len(self.pcm)
        n = min(len(pcm), len(self.pcm) - start)
        self.pcm[start : start + n] = pcm[:n]
        self.pcm[: len(pcm) - n] = pcm[n:]

    def read(self, start: int, end: int) -> np.ndarray:
        start, end = max(self.first, start), min(self.end, end)
        n = max(0, end - start)
        at = start % len(self.pcm)
        first = self.pcm[at : at + n]
        return np.concatenate((first, self.pcm[: n - len(first)]))


@dataclass
class _Caption:
    start: int
    end: int
    audio: bytes = b""


class _Holding:
    def __init__(self, info: Recording, since: float) -> None:
        self.info = info
        self.since = round(since * RATE)
        self.history_bytes = 0
        self.ring = _Ring(RECENT_SECONDS)
        self.captions: dict[str, _Caption] = {}
        self.pending: set[str] = set()
        self.written: int | None = None
        self.history_origin_frame: int | None = None
        self.session_writer: SessionAudioWriter | None = None
        self.session_audio: SessionAudio | None = None
        self.failed = False
        # Capture time, in samples, of the open stretch's first sample.
        self.session_at = self.since

    def _write_session(self, at: int, samples: np.ndarray) -> None:
        """Keep the stretch on the capture clock: fill, split or trim at `at`."""
        writer = self.session_writer
        assert writer is not None and self.session_audio is not None
        gap = at - (self.session_at + writer.frames)
        if writer.file.closed or gap > round(SESSION_GAP_FILL_SECONDS.value * RATE):
            start = max(at, self.session_at + writer.frames)
            samples = samples[start - at :]
            if not len(samples):
                return
            writer.close()
            start_ms = writer.metadata["start_ms"] + round(
                (start - self.session_at) * 1000 / RATE
            )
            # The writer's folder follows History's id adoption on this worker.
            writer = self.session_audio.open(
                writer.path.parent.name,
                writer.metadata["source"],
                writer.metadata["label"],
                start_ms,
            )
            self.session_writer, self.session_at = writer, start
        elif gap > 0:
            if writer.frames == 0:
                writer.metadata["start_ms"] += round(gap * 1000 / RATE)
                SessionAudio._write_sidecar(writer.sidecar, writer.metadata)
                self.session_at = at
            else:
                writer.write(np.zeros(gap, dtype=np.float32))
        elif gap < 0:
            samples = samples[-gap:]
        if len(samples):
            writer.write(samples)

    def frame(
        self,
        at: int,
        samples: np.ndarray,
        store: ClipStore,
        protected: set[str],
    ) -> None:
        if at < self.since:
            samples = samples[self.since - at :]
            at = self.since
        if not len(samples):
            return
        if self.session_writer is not None:
            self._write_session(at, samples)
            return
        # FLAC PCM16 is the working format too. All conversion runs off capture.
        pcm = np.rint(np.clip(samples, -1, 32767 / 32768) * 32768).astype(np.int16)
        if self.info.mode == ClipMode.SESSION:
            if self.written is None:
                self.written = at
            block = BLOCK_SECONDS.value * RATE
            if self.ring.end and at - self.ring.end >= block:
                self.flush(store)
                self.written = at
            # Small gaps between packets stay in the current block.
            for offset in range(0, len(pcm), block):
                self.ring.write(at + offset, pcm[offset : offset + block])
                if self.ring.end - self.written >= block:
                    self.flush(store)
        else:
            self.ring.write(at, pcm)
            for key in tuple(self.pending):
                if self.captions[key].end <= self.ring.end:
                    self.freeze(key, protected)

    def mark(self, key: str, start: int, end: int) -> None:
        if end <= self.ring.first or end <= start or not self.ring.end:
            return
        margin = round(MARGIN.value * RATE)
        old = self.captions.get(key)
        if old is not None:
            self.history_bytes -= len(old.audio)
        self.captions[key] = _Caption(
            max(self.ring.first, start - margin), end + margin
        )
        self.pending.add(key)
        if end + margin <= self.ring.end:
            self.freeze(key)

    def freeze(self, key: str, protected: set[str] | None = None) -> None:
        caption = self.captions[key]
        caption.end = min(caption.end, self.ring.end)
        pcm = self.ring.read(caption.start, caption.end)
        if len(pcm):
            caption.audio = flac(pcm)
            self.history_bytes += len(caption.audio)
            self._evict(protected or set())
        self.pending.discard(key)

    def _evict(self, protected: set[str]) -> None:
        limit = HISTORY_MIB.value * 1024**2
        for key in tuple(self.captions):
            if self.history_bytes <= limit:
                break
            caption = self.captions[key]
            if key in protected or key in self.pending or not caption.audio:
                continue
            self.history_bytes -= len(caption.audio)
            del self.captions[key]

    def flush(self, store: ClipStore) -> None:
        if self.written is not None and self.written < self.ring.end:
            pcm = self.ring.read(self.written, self.ring.end)
            store.append(
                self.info,
                [(self.written, flac(pcm))],
                history_origin_frame=self.history_origin_frame,
            )
            self.written = self.ring.end


@dataclass(slots=True)
class _SessionHold:
    deferred: list[tuple[Callable[[], None], Callable[[], None], _Holding]]
    dropped_audio: bool = False


class ClipRecorder:
    def __init__(
        self,
        store: ClipStore,
        failed: Callable[[str], None] = lambda _source: None,
        *,
        clock: Callable[[], float] = time.perf_counter,
        session_audio: SessionAudio | None = None,
        session_origin: float = 0,
        space_failed: Callable[[str], None] | None = None,
        label_of: Callable[[str], str] = str,
    ) -> None:
        self.clock = clock
        # Clipping (#349, #350): every captioned source keeps a bounded,
        # in-memory window of its speech so a live Save can keep that
        # sentence's clip, whether or not Record runs.
        self.clipping = False
        self._clipping: dict[str, _Holding] = {}
        self._label_of = label_of
        self._waiting: dict[str, Sequence[tuple[_Holding, str]]] = {}
        self.store = store
        self._failed = failed
        self._space_failed = space_failed or failed
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="local-clips")
        self._lock = threading.RLock()
        self._active: dict[str, _Holding] = {}
        self._marked_removed: set[str] = set()
        self._session = uuid.uuid4().hex
        self._session_ids: dict[str, str] = {}
        self._session_holds: dict[str, _SessionHold] = {}
        self._queued = 0
        self.session_audio = session_audio
        self._session_origin = session_origin
        self._last_disk_check = float("-inf")

    def _submit(
        self,
        work: Callable[[], None],
        *,
        recording: tuple[str, _Holding] | None = None,
    ) -> None:
        def run() -> None:
            try:
                work()
            except _STORAGE_ERRORS as error:
                if recording is not None:
                    self._fail_recording(*recording, error=error)
                else:
                    self._waiting.clear()
                    with self._lock:
                        affected = tuple(self._active.items())
                    for source, held in affected:
                        self._fail_recording(source, held)

        self._worker.submit(run)

    def hold_session(self, session_id: str) -> Future[None]:
        """Defer future recording operations and wait for earlier ones to drain."""
        with self._lock:
            self._session_holds.setdefault(session_id, _SessionHold([]))
            return self._worker.submit(lambda: None)

    def release_session(self, session_id: str) -> None:
        """Continue recording when the pending discard could not be saved."""
        with self._lock:
            if (hold := self._session_holds.pop(session_id, None)) is not None:
                for resume, _, _ in hold.deferred:
                    resume()

    def resume_session(self, session_id: str) -> Future[bool]:
        """Replay held audio and seal its Opus pages before acknowledging Undo."""
        with self._lock:
            hold = self._session_holds.get(session_id)
            if hold is None:
                return self._worker.submit(lambda: True)
            deferred, hold.deferred = hold.deferred, []
            active = tuple(
                held
                for held in self._active.values()
                if held.info.mode == ClipMode.SESSION
                and held.info.session == session_id
            )
            for resume, _, _ in deferred:
                resume()

            def seal() -> bool:
                with self._lock:
                    if any(held.failed for held in active) or any(
                        held.failed for _, _, held in deferred
                    ):
                        hold.dropped_audio = True
                    if hold.dropped_audio:
                        return False
                try:
                    for held in active:
                        if held.session_writer is not None:
                            held.session_writer.seal()
                except _STORAGE_ERRORS:
                    # The next Undo can retry the seal without replaying these frames.
                    return False
                with self._lock:
                    if (
                        hold.dropped_audio
                        or self._session_holds.get(session_id) is not hold
                    ):
                        return False
                    del self._session_holds[session_id]
                    for resume, _, _ in hold.deferred:
                        resume()
                return True

            return self._worker.submit(seal)

    def _submit_recording(
        self,
        work: Callable[[], None],
        source: str,
        held: _Holding,
        *,
        discard: Callable[[], None] = lambda: None,
    ) -> None:
        submit = partial(self._submit, work, recording=(source, held))
        if (
            held.info.mode == ClipMode.SESSION
            and (hold := self._session_holds.get(held.info.session)) is not None
        ):
            hold.deferred.append((submit, discard, held))
        else:
            submit()

    def _fail_recording(
        self, source: str, held: _Holding, *, error: Exception | None = None
    ) -> None:
        if held.failed:
            return
        held.failed = True
        with self._lock:
            if self._clipping.get(source) is held:
                # Clipping's window is memory only: a failed save drops it
                # quietly and the next frame starts a fresh one.
                del self._clipping[source]
                log.warning("Clipping dropped its window after a storage error")
                return
            if self._active.get(source) is held:
                del self._active[source]
        if (writer := held.session_writer) is not None:
            with suppress(*_STORAGE_ERRORS):
                writer.close()
        if (
            held.info.mode == ClipMode.SESSION
            and isinstance(error, OSError)
            and error.errno == errno.ENOSPC
        ):
            self._space_failed(source)
        else:
            self._failed(source)

    def mode(self, source: str) -> str | None:
        held = self._active.get(source)
        return held.info.mode if held else None

    def history_audio(
        self, sessions: tuple[str, ...]
    ) -> Future[tuple[set[str], set[str]]]:
        """Read visible rows on the serial worker, after any pending recording seals."""

        def read() -> tuple[set[str], set[str]]:
            with self._lock:
                active = {
                    held.info.session
                    for held in self._active.values()
                    if held.info.mode == ClipMode.SESSION and not held.failed
                }
            recorded = set()
            for session in sessions:
                if session in active:
                    continue
                with suppress(*_STORAGE_ERRORS):
                    if (
                        self.session_audio is not None
                        and self.session_audio.recorded_session(session) is not None
                    ) or self.store.session_audio(session) is not None:
                        recorded.add(session)
            return active.intersection(sessions), recorded

        return self._worker.submit(read)

    def session_of(self, source: str) -> str | None:
        """The History session id of an active session recording for `source`."""
        with self._lock:
            held = self._active.get(source)
            if held is not None and held.info.mode == ClipMode.SESSION:
                return held.info.session
            return None

    def start(
        self,
        source: str,
        label: str,
        mode: ClipMode,
        *,
        session_id: str | None = None,
        session_origin: float | None = None,
    ) -> None:
        with self._lock:
            self.stop(source)
            if session_id is not None:
                session = session_id
            elif mode == ClipMode.SESSION:
                session = self._session_ids.setdefault(source, uuid.uuid4().hex)
            else:
                session = self._session
            info = Recording(uuid.uuid4().hex, session, time.time(), mode, label, 0)
            held = _Holding(info, self.clock())
            if (
                mode == ClipMode.SESSION
                and session_id is not None
                and session_origin is not None
            ):
                held.history_origin_frame = round(session_origin * RATE)
            if mode == ClipMode.SESSION and self.session_audio is not None:
                audio = self.session_audio
                # TODO(1319): make this origin part of History's session clock join.
                origin = (
                    self._session_origin if session_origin is None else session_origin
                )
                start_ms = max(0, round((self.clock() - origin) * 1000))
                held.session_audio = audio

                def open_recording() -> None:
                    held.session_writer = audio.open(session, source, label, start_ms)
                    self._last_disk_check = self.clock()

                self._submit_recording(open_recording, source, held)
            self._active[source] = held

    def stop(self, source: str) -> None:
        with self._lock:
            held = self._active.pop(source, None)
            if held is not None:

                def finish() -> None:
                    if held.failed:
                        return
                    if held.session_writer is not None:
                        held.session_writer.close()
                    else:
                        held.flush(self.store)
                    for caption in tuple(held.pending):
                        held.freeze(caption, self._protected(held))
                    self._finish_saves()

                self._submit_recording(
                    finish,
                    source,
                    held,
                    discard=partial(self._submit, finish, recording=(source, held)),
                )

    def set_clipping(self, on: bool) -> None:
        """Turn Clipping on or off; off drops every source's held window."""
        with self._lock:
            self.clipping = on
            if not on:
                self._close_windows(keep=False)

    def _close_windows(self, *, keep: bool) -> None:
        """Let go of every clipping window: `keep` finishes the clips of
        sentences already saved (a session's end); otherwise they're dropped
        (Clipping turned off)."""
        windows = set(map(id, self._clipping.values()))
        held = tuple(self._clipping.values())
        self._clipping.clear()

        def close() -> None:
            if keep:
                for each in held:
                    for caption in tuple(each.pending):
                        each.freeze(caption, self._protected(each))
                self._finish_saves()
                return
            for key, parts in tuple(self._waiting.items()):
                if any(id(part) in windows for part, _ in parts):
                    del self._waiting[key]

        if held:
            self._submit(close)

    def _clip_window(self, source: str) -> _Holding | None:
        if not self.clipping:
            return None
        held = self._clipping.get(source)
        if held is None:
            info = Recording(
                uuid.uuid4().hex,
                self._session,
                time.time(),
                ClipMode.SENTENCE,
                self._label_of(source),
                0,
            )
            held = self._clipping[source] = _Holding(info, 0)
        return held

    def _sentence_holding(self, source: str) -> _Holding | None:
        held = self._active.get(source)
        if held is not None and held.info.mode == ClipMode.SENTENCE:
            return held
        return self._clipping.get(source) if self.clipping else None

    def frame(self, source: str, start: float, samples: np.ndarray) -> None:
        if not len(samples) or not (self.clipping or source in self._active):
            return
        with self._lock:
            held = self._active.get(source)
            window = self._clip_window(source)
            if window is not None and (
                held is None or held.info.mode != ClipMode.SENTENCE
            ):
                self._feed(source, window, start, samples, clipping=True)
            if held is not None:
                self._feed(source, held, start, samples)

    def _feed(
        self,
        source: str,
        held: _Holding,
        start: float,
        samples: np.ndarray,
        *,
        clipping: bool = False,
    ) -> None:
        size = samples.nbytes
        with self._lock:
            if self._queued + size > BACKLOG_BYTES.value:
                if clipping:
                    return  # the window reads the skipped frame back as silence
                if (
                    held.info.mode == ClipMode.SESSION
                    and (hold := self._session_holds.get(held.info.session)) is not None
                ):
                    hold.dropped_audio = True
                self.stop(source)
                self._failed(source)
                return
            self._queued += size

            def release() -> None:
                with self._lock:
                    self._queued -= size

            def feed() -> None:
                try:
                    if held.failed:
                        return
                    if held.session_audio is not None:
                        now = self.clock()
                        if now - self._last_disk_check >= 60:
                            held.session_audio.check_free_space()
                            self._last_disk_check = now
                    held.frame(
                        round(start * RATE),
                        samples,
                        self.store,
                        self._protected(held),
                    )
                    if self._waiting:
                        self._finish_saves()
                finally:
                    release()

            self._submit_recording(feed, source, held, discard=release)

    def _protected(self, held: _Holding) -> set[str]:
        return {
            caption
            for parts in self._waiting.values()
            for part, caption in parts
            if part is held
        }

    def mark(self, source: str, key: str, start: float, end: float) -> None:
        with self._lock:
            held = self._sentence_holding(source)
            if held is not None:
                self._submit(
                    lambda: held.mark(key, round(start * RATE), round(end * RATE))
                )

    def clip_recent(self, source: str) -> None:
        with self._lock:
            held = self._active.get(source)
            if held and held.info.mode == ClipMode.RECENT:
                info = Recording(
                    uuid.uuid4().hex,
                    self._session,
                    time.time(),
                    ClipMode.RECENT,
                    held.info.source,
                    0,
                )

                requested = round(self.clock() * RATE)

                def save() -> None:
                    if not held.ring.end:
                        return
                    until = max(requested, held.ring.end)
                    start = max(held.ring.first, until - RECENT_SECONDS * RATE)
                    pcm = held.ring.read(start, until)
                    silence = until - start - len(pcm)
                    if silence:
                        pcm = np.pad(pcm, (0, silence))
                    self.store.append(info, [(0, flac(pcm))])

                self._submit(save)

    def save_sentence(self, key: str, captions: CaptionRefs) -> None:
        with self._lock:
            parts = [
                (held, caption)
                for source, caption in dict.fromkeys(captions)
                if (held := self._sentence_holding(source)) is not None
            ]
            if parts and len(parts) == len(dict.fromkeys(captions)):
                self._submit(lambda: self._save(key, parts))

    def _save(self, key: str, parts: Sequence[tuple[_Holding, str]]) -> None:
        if any(caption in held.pending for held, caption in parts):
            self._waiting[key] = parts
            return
        blocks = []
        at = 0
        previous: _Holding | None = None
        end = 0
        for held, caption_id in parts:
            caption = held.captions.get(caption_id)
            if caption is None:
                return
            if not caption.audio:
                return
            data = caption.audio
            overlap = max(0, end - caption.start) if previous is held else 0
            count = caption.end - caption.start - overlap
            if count <= 0:
                continue
            if overlap:
                pcm, _ = sf.read(io.BytesIO(data), dtype="int16")
                data = flac(pcm[overlap:])
            blocks.append((at, data))
            at += count
            previous, end = held, caption.end
        source = parts[0][0].info
        self.store.append(
            Recording(
                key, source.session, time.time(), ClipMode.SENTENCE, source.source, 0
            ),
            blocks,
        )
        with self._lock:
            marked = key in self._marked_removed
        if marked:
            self.store.mark_removed(key)

    def _finish_saves(self) -> None:
        waiting, self._waiting = self._waiting, {}
        for key, parts in waiting.items():
            self._save(key, parts)

    def has(self, key: str) -> bool:
        """Whether saved sentence `key` has its own clip, kept or still being
        saved: Listen plays it first (1128)."""
        with self._lock:
            if key in self._marked_removed:
                return False
            waiting = key in self._waiting
        return waiting or self.store.has(key)

    def playback(self, key: str) -> Iterator[tuple[bytes, int]]:
        self.drain()
        return self.store.playback(key)

    def mark_sentence_removed(self, key: str) -> None:
        def mark() -> None:
            self.store.mark_removed(key)

        with self._lock:
            self._marked_removed.add(key)
            self._submit(mark)

    def restore_sentence_clip(self, key: str) -> None:
        def unmark() -> None:
            self.store.unmark_removed(key)

        with self._lock:
            self._marked_removed.discard(key)
            self._submit(unmark)

    def delete_sentence(self, key: str) -> None:
        def remove() -> None:
            self._waiting.pop(key, None)
            self.store.delete(sentence=key)

        with self._lock:
            self._marked_removed.discard(key)
            self._submit(remove)

    def end_session(self) -> None:
        with self._lock:
            for source in tuple(self._active):
                self.stop(source)
            self._close_windows(keep=True)
            self._session = uuid.uuid4().hex
            self._session_ids.clear()

    def stop_history_session(self, session_id: str) -> tuple[str, ...]:
        """Stop active recording for the specified History session."""
        with self._lock:
            sources = tuple(
                source
                for source, held in self._active.items()
                if held.info.session == session_id
                and held.info.mode == ClipMode.SESSION
            )
            for source in sources:
                self.stop(source)
            if (hold := self._session_holds.pop(session_id, None)) is not None:
                for _, discard, _ in hold.deferred:
                    discard()
            return sources

    def discard_session(
        self, session_id: str, *, finished: Callable[[bool], None] | None = None
    ) -> None:
        """Finish and remove one session recording while retaining Saved clips."""
        with self._lock:
            self.stop_history_session(session_id)

            def discard() -> None:
                try:
                    self.store.discard_session(session_id)
                    if self.session_audio is not None:
                        self.session_audio.delete(session_id)
                except (OSError, sqlite3.Error):
                    if finished is None:
                        log.warning("Could not delete a session recording")
                    else:
                        finished(False)
                else:
                    if finished is not None:
                        finished(True)

            self._submit(discard)

    def discard_history_recordings(self, session_ids: tuple[str, ...]) -> Future[None]:
        """Queue cleanup after the matching active writers have been stopped."""

        def discard() -> None:
            self.store.discard_history_recordings(session_ids)
            if self.session_audio is not None:
                for session_id in session_ids:
                    self.session_audio.delete(session_id)

        return self._worker.submit(discard)

    def delete(
        self,
        session: str | None = None,
        finished: Callable[[], None] = lambda: None,
    ) -> None:
        with self._lock:
            if session is None or session == self._session:
                self.end_session()
            else:
                for source, held in tuple(self._active.items()):
                    if held.info.session == session:
                        self.stop(source)

            def remove() -> None:
                self.store.delete(session=session)
                if self.session_audio is not None:
                    if session is None:
                        self.session_audio.delete_all()
                    else:
                        self.session_audio.delete(session)
                finished()

            self._submit(remove)

    def drain(self) -> None:
        self._worker.submit(lambda: None).result()

    def close(self) -> None:
        self.end_session()
        with self._lock:
            for session_id in tuple(self._session_holds):
                self.stop_history_session(session_id)
        self._worker.shutdown()
