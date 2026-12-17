"""One optional tap on the caption capture. Only the serial worker touches samples or disk."""

import errno
import io
import sqlite3
import threading
import time
import uuid
import weakref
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
type _Span = tuple[str, str, int, int, str]
type _Parts = Sequence[tuple["_Window", str]]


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


@dataclass(eq=False, slots=True)
class _Session:
    source: str
    session: str
    audio: SessionAudio
    # Capture time, in samples, of the open stretch's first sample.
    session_at: int
    writer: SessionAudioWriter | None = None
    failed: bool = False

    def frame(self, at: int, samples: np.ndarray) -> None:
        """Keep the stretch on the capture clock: fill, split or trim at `at`."""
        writer = self.writer
        assert writer is not None
        # Before the first write the cursor is the Record click. The same
        # overlap trim excludes pre-click samples and repeated packets.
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
            writer = self.audio.open(
                writer.path.parent.name,
                writer.metadata["source"],
                writer.metadata["label"],
                start_ms,
            )
            self.writer, self.session_at = writer, start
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


class _Window:
    def __init__(
        self, source: str, label: str, session: str, lock: threading.RLock
    ) -> None:
        self.source = source
        self.label = label
        self.session = session
        self.failed = False
        # Only publish finished clips under the recorder lock. Encoding and
        # ring access stay on the serial worker, outside this critical section.
        self._lock = lock
        self.saved_as: dict[str, str | None] = {}
        self.history_bytes = 0
        self.ring = _Ring(RECENT_SECONDS)
        self.captions: dict[str, _Caption] = {}
        self.pending: set[str] = set()

    def frame(self, at: int, samples: np.ndarray, protected: set[str]) -> None:
        if at < 0:
            samples = samples[-at:]
            at = 0
        if not len(samples):
            return
        # FLAC PCM16 is the working format too. All conversion runs off capture.
        pcm = np.rint(np.clip(samples, -1, 32767 / 32768) * 32768).astype(np.int16)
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
        with self._lock:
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
            audio = flac(pcm)
            with self._lock:
                caption.audio = audio
                self.history_bytes += len(audio)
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
            self.saved_as.pop(key, None)


@dataclass(slots=True)
class _SessionHold:
    deferred: list[tuple[Callable[[], None], Callable[[], None], _Session]]
    dropped_audio: bool = False


class ClipRecorder:
    def __init__(
        self,
        store: ClipStore,
        failed: Callable[[str], None] = lambda _source: None,
        *,
        clock: Callable[[], float] = time.perf_counter,
        session_audio: SessionAudio | None = None,
        space_failed: Callable[[str], None] | None = None,
        label_of: Callable[[str], str] = str,
    ) -> None:
        self.clock = clock
        # Clipping (#349, #350): every captioned source keeps a bounded,
        # in-memory window of its speech so a live Save can keep that
        # sentence's clip, whether or not Record runs.
        self.clipping = False
        self._clipping: dict[str, _Window] = {}
        self._label_of = label_of
        self._waiting: dict[str, tuple[_Parts, _Span | None, bool]] = {}
        self._pending_spans: dict[str, tuple[_Span, bool]] = {}
        self._deleted_sentences: set[str] = set()
        self.store = store
        self._failed = failed
        self._space_failed = space_failed or failed
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="local-clips")
        self._lock = threading.RLock()
        self._active: dict[str, _Session] = {}
        # A source can restart before its previous writer has closed.
        self._open_sessions: set[_Session] = set()
        self._marked_removed: set[str] = set()
        self._session = uuid.uuid4().hex
        self._session_holds: dict[str, _SessionHold] = {}
        self._queued = 0
        self.session_audio = session_audio
        self._last_disk_check = float("-inf")

    def _submit(
        self,
        work: Callable[[], None],
        *,
        recording: _Session | _Window | None = None,
    ) -> None:
        def run() -> None:
            try:
                work()
            except _STORAGE_ERRORS as error:
                if recording is not None:
                    self._fail_recording(recording, error=error)
                else:
                    self._waiting.clear()
                    with self._lock:
                        affected = tuple(self._active.values())
                    for held in affected:
                        self._fail_recording(held)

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
                held for held in self._active.values() if held.session == session_id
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
                        if held.writer is not None:
                            held.writer.seal()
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
        held: _Session | _Window,
        *,
        discard: Callable[[], None] = lambda: None,
    ) -> None:
        submit = partial(self._submit, work, recording=held)
        if (
            isinstance(held, _Session)
            and (hold := self._session_holds.get(held.session)) is not None
        ):
            hold.deferred.append((submit, discard, held))
        else:
            submit()

    def _fail_recording(
        self, held: _Session | _Window, *, error: Exception | None = None
    ) -> None:
        if held.failed:
            return
        held.failed = True
        source = held.source
        if isinstance(held, _Window):
            with self._lock:
                if self._clipping.get(source) is held:
                    # A failed save drops the window quietly. The next frame starts a fresh one.
                    del self._clipping[source]
                    log.warning("Clipping dropped its window after a storage error")
                    return
        else:
            if held.writer is not None:
                with suppress(*_STORAGE_ERRORS):
                    held.writer.close()
            with self._lock:
                self._open_sessions.discard(held)
                if self._active.get(source) is held:
                    del self._active[source]
            if isinstance(error, OSError) and error.errno == errno.ENOSPC:
                self._space_failed(source)
                return
        self._failed(source)

    def mode(self, source: str) -> ClipMode | None:
        return ClipMode.SESSION if source in self._active else None

    def history_audio(
        self, sessions: tuple[str, ...]
    ) -> Future[tuple[set[str], set[str]]]:
        """Read visible rows on the serial worker, after any pending recording seals."""

        def read() -> tuple[set[str], set[str]]:
            with self._lock:
                active = {
                    held.session for held in self._active.values() if not held.failed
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
            return held.session if held else None

    def has_active_session(self, session_id: str) -> bool:
        """Whether any live session recording is currently active for `session_id`."""
        with self._lock:
            return any(
                held.session == session_id and not held.failed
                for held in self._active.values()
            )

    def wait_closed(self, session_id: str) -> None:
        """Wait for stopped stretches of `session_id` to finish closing on the worker."""
        with self._lock:
            closing = any(
                held.session == session_id and self._active.get(held.source) is not held
                for held in self._open_sessions
            )
        if closing:
            self.drain()

    def start(
        self,
        source: str,
        label: str,
        *,
        session_id: str,
        session_origin: float,
    ) -> None:
        with self._lock:
            assert self.session_audio is not None
            self.stop(source)
            now = self.clock()
            held = _Session(source, session_id, self.session_audio, round(now * RATE))
            self._open_sessions.add(held)
            start_ms = max(0, round((now - session_origin) * 1000))

            def open_recording() -> None:
                held.writer = held.audio.open(session_id, source, label, start_ms)
                self._last_disk_check = self.clock()

            self._submit_recording(open_recording, held)
            self._active[source] = held

    def stop(self, source: str) -> None:
        with self._lock:
            held = self._active.pop(source, None)
            if held is not None:

                def finish() -> None:
                    try:
                        if held.failed:
                            return
                        if held.writer is not None:
                            held.writer.close()
                        self._finish_saves()
                    finally:
                        with self._lock:
                            self._open_sessions.discard(held)
                    self._finish_pending_spans(held.session, source)

                self._submit_recording(
                    finish,
                    held,
                    discard=partial(self._submit, finish, recording=held),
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
        held = tuple(self._clipping.values())
        self._clipping.clear()

        def close() -> None:
            if keep:
                for each in held:
                    for caption in tuple(each.pending):
                        each.freeze(caption, self._protected(each))
                self._finish_saves()
                return
            for key, (parts, _fallback, _replace) in tuple(self._waiting.items()):
                if any(part in held for part, _ in parts):
                    del self._waiting[key]

        if held:
            self._submit(close)

    def frame(self, source: str, start: float, samples: np.ndarray) -> None:
        if not len(samples) or not (self.clipping or source in self._active):
            return
        with self._lock:
            active = self._active.get(source)
            if self.clipping:
                window = self._clipping.get(source)
                if window is None:
                    window = self._clipping[source] = _Window(
                        source, self._label_of(source), self._session, self._lock
                    )
                self._feed(window, start, samples)
            if active is not None:
                self._feed(active, start, samples)

    def _feed(
        self, held: _Session | _Window, start: float, samples: np.ndarray
    ) -> None:
        size = samples.nbytes
        with self._lock:
            if self._queued + size > BACKLOG_BYTES.value:
                if isinstance(held, _Window):
                    return  # the window reads the skipped frame back as silence
                if (hold := self._session_holds.get(held.session)) is not None:
                    hold.dropped_audio = True
                self.stop(held.source)
                self._failed(held.source)
                return
            self._queued += size

            def release() -> None:
                with self._lock:
                    self._queued -= size

            def feed() -> None:
                try:
                    if held.failed:
                        return
                    at = round(start * RATE)
                    if isinstance(held, _Session):
                        now = self.clock()
                        if now - self._last_disk_check >= 60:
                            held.audio.check_free_space()
                            self._last_disk_check = now
                        held.frame(at, samples)
                    else:
                        held.frame(at, samples, self._protected(held))
                    if self._waiting:
                        self._finish_saves()
                finally:
                    release()

            self._submit_recording(feed, held, discard=release)

    def _protected(self, held: _Window) -> set[str]:
        return {
            caption
            for parts, _fallback, _replace in self._waiting.values()
            for part, caption in parts
            if part is held
        }

    def mark(self, source: str, key: str, start: float, end: float) -> None:
        with self._lock:
            held = self._clipping.get(source)
            if held is not None:
                self._submit(
                    lambda: held.mark(key, round(start * RATE), round(end * RATE))
                )

    def held_clip(self, source: str, key: str) -> Callable[[], bytes] | None:
        """A revocable read of this exact completed caption, never its ring."""

        def current() -> _Caption | None:
            held = self._clipping.get(source)
            if held is None:
                return None
            saved = held.saved_as.get(key, "")
            if saved is None or saved in self._marked_removed:
                return None
            return held.captions.get(key)

        with self._lock:
            caption = current()
            if caption is None or not caption.audio:
                return None
            original = weakref.ref(caption)

        def read() -> bytes:
            with self._lock:
                found = current()
                return found.audio if found is not None and found is original() else b""

        return read

    def save_sentence(
        self,
        key: str,
        captions: CaptionRefs,
        *,
        fallback_span: _Span | None = None,
        replace: bool = False,
    ) -> None:
        with self._lock:
            if key in self._deleted_sentences:
                return
            unique = list(dict.fromkeys(captions))
            parts = [
                (held, cap)
                for src, cap in unique
                if (held := self._clipping.get(src)) is not None
            ]
            if parts and len(parts) == len(unique):
                for held, cap in parts:
                    held.saved_as[cap] = key
                self._submit(
                    lambda: self._save(key, parts, fallback_span, replace=replace)
                )
            elif fallback_span is not None:
                sid, src, s0, s1, lbl = fallback_span
                self.save_sentence_span(
                    key, sid, src, s0, s1, label=lbl, replace=replace
                )

    def save_sentence_span(
        self,
        key: str,
        session_id: str,
        source_id: str,
        start_ms: int,
        end_ms: int,
        *,
        margin_ms: int | None = None,
        label: str = "",
        replace: bool = False,
    ) -> None:
        """Cut one exact owned span from a session recording, at Save or finalisation."""
        if (
            not key
            or not session_id
            or not source_id.strip()
            or start_ms < 0
            or end_ms <= start_ms
        ):
            return
        margin = round(MARGIN.value * 1000) if margin_ms is None else margin_ms
        spec: _Span = (
            session_id,
            source_id,
            max(0, start_ms - margin),
            end_ms + margin,
            label or source_id,
        )
        with self._lock:
            if key not in self._deleted_sentences:
                self._submit(
                    lambda: self._queue_or_cut_span(key, spec, replace=replace)
                )

    def _queue_or_cut_span(
        self, key: str, spec: _Span, *, replace: bool = False
    ) -> None:
        session_id, source_id = spec[0], spec[1]
        with self._lock:
            if key in self._deleted_sentences:
                return
            if any(
                held.session == session_id
                and held.source == source_id
                and not held.failed
                for held in self._open_sessions
            ):
                prev = self._pending_spans.get(key)
                self._pending_spans[key] = (
                    spec,
                    replace or (prev[1] if prev is not None else False),
                )
                return
        self._cut_span(key, spec, replace=replace)

    def _cut_span(
        self,
        key: str,
        spec: _Span,
        *,
        allow_pending_deletion: bool = False,
        replace: bool = False,
    ) -> None:
        session_id, source_id, cut_start, cut_end, label = spec
        with self._lock:
            if key in self._deleted_sentences:
                return
        if not replace and self.store.has(key):
            return
        start_frame = round(cut_start * RATE / 1000)
        end_frame = round(cut_end * RATE / 1000)
        if end_frame <= start_frame:
            return
        if (
            self.session_audio is not None
            and (self.session_audio.root / session_id).is_dir()
        ):
            pcm = self.session_audio.span_pcm(
                session_id,
                source_id,
                start_frame,
                end_frame,
                allow_pending_deletion=allow_pending_deletion,
            )
        else:
            pcm = self.store.session_span_pcm(
                session_id, source_id, start_frame, end_frame
            )
        if pcm is None or not len(pcm):
            return
        encoded = flac(pcm)
        with self._lock:
            if key in self._deleted_sentences:
                return
            marked = key in self._marked_removed
        recording = Recording(key, session_id, time.time(), ClipMode.SENTENCE, label, 0)
        if replace:
            self.store.replace_recording(recording, [(0, encoded)])
        else:
            self.store.append(recording, [(0, encoded)])
        if marked:
            self.store.mark_removed(key)

    def _finish_pending_spans(
        self, session_id: str, source_id: str | None = None
    ) -> None:
        with self._lock:
            ready = [
                (k, *self._pending_spans.pop(k))
                for k, (s, _rep) in tuple(self._pending_spans.items())
                if s[0] == session_id and (source_id is None or s[1] == source_id)
            ]
        for key, spec, replace in ready:
            self._cut_span(key, spec, allow_pending_deletion=True, replace=replace)

    def cancel_pending_spans(self, session_id: str) -> None:
        """Drop queued live-span cuts for an excluded session before stopping it."""

        def clear() -> None:
            with self._lock:
                for key in [
                    k
                    for k, (s, _rep) in self._pending_spans.items()
                    if s[0] == session_id
                ]:
                    del self._pending_spans[key]

        clear()
        with self._lock:
            self._submit(clear)

    def _save(
        self,
        key: str,
        parts: _Parts,
        fallback_span: _Span | None = None,
        *,
        replace: bool = False,
    ) -> None:
        with self._lock:
            if key in self._deleted_sentences:
                return
        if any(caption in held.pending for held, caption in parts):
            self._waiting[key] = (parts, fallback_span, replace)
            return
        blocks = []
        at = end = 0
        previous: _Window | None = None
        for held, caption_id in parts:
            caption = held.captions.get(caption_id)
            if caption is None or not caption.audio:
                if fallback_span is not None:
                    sid, src, s0, s1, lbl = fallback_span
                    m = round(MARGIN.value * 1000)
                    self._queue_or_cut_span(
                        key, (sid, src, max(0, s0 - m), s1 + m, lbl), replace=replace
                    )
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
        if not blocks:
            return
        first_held, _ = parts[0]
        with self._lock:
            if key in self._deleted_sentences:
                return
            session_id = self.session_of(first_held.source) or first_held.session
            marked = key in self._marked_removed
        recording = Recording(
            key, session_id, time.time(), ClipMode.SENTENCE, first_held.label, 0
        )
        if replace:
            self.store.replace_recording(recording, blocks)
        else:
            self.store.append(recording, blocks)
        if marked:
            self.store.mark_removed(key)

    def _finish_saves(self) -> None:
        waiting, self._waiting = self._waiting, {}
        for key, (parts, fallback_span, replace) in waiting.items():
            self._save(key, parts, fallback_span, replace=replace)

    def has(self, key: str) -> bool:
        """Whether saved sentence `key` has its own clip, kept or still being
        saved: Listen plays it first."""
        with self._lock:
            if key in self._marked_removed or key in self._deleted_sentences:
                return False
            waiting = key in self._waiting
        return waiting or self.store.has(key)

    def sentence_flac_size(self, key: str) -> int | None:
        with self._lock:
            if key in self._marked_removed or key in self._deleted_sentences:
                return None
        return self.store.sentence_flac_size(key)

    def sentence_flac(self, key: str, *, max_bytes: int | None = None) -> bytes | None:
        with self._lock:
            if key in self._marked_removed or key in self._deleted_sentences:
                return None
        self.drain()
        with self._lock:
            if key in self._marked_removed or key in self._deleted_sentences:
                return None
        return self.store.sentence_flac(key, max_bytes=max_bytes)

    def playback(self, key: str) -> Iterator[tuple[bytes, int]]:
        with self._lock:
            if key in self._marked_removed or key in self._deleted_sentences:
                return iter(())
        self.drain()
        with self._lock:
            if key in self._marked_removed or key in self._deleted_sentences:
                return iter(())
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
            self._pending_spans.pop(key, None)
            self.store.delete(sentence=key)

        with self._lock:
            self._marked_removed.discard(key)
            self._deleted_sentences.add(key)
            self._pending_spans.pop(key, None)
            # Keep the existing Undo and storage lifecycle. Revoke only this
            # occurrence's playback in the bounded, in-memory clipping window.
            for held in self._clipping.values():
                for caption, saved in held.saved_as.items():
                    if saved == key:
                        held.saved_as[caption] = None
            self._submit(remove)

    def end_session(self, *, keep_windows: bool = True) -> None:
        with self._lock:
            for source in tuple(self._active):
                self.stop(source)
            self._close_windows(keep=keep_windows)
            self._session = uuid.uuid4().hex

    def stop_history_session(self, session_id: str) -> tuple[str, ...]:
        """Stop active recording for the specified History session."""
        with self._lock:
            sources = tuple(
                source
                for source, held in self._active.items()
                if held.session == session_id
            )
            for source in sources:
                self.stop(source)
            if (hold := self._session_holds.pop(session_id, None)) is not None:
                for _, discard, _ in hold.deferred:
                    discard()
            return sources

    def discard_session(
        self,
        session_id: str,
        *,
        finished: Callable[[bool], None] | None = None,
        keep_pending_spans: bool = True,
    ) -> None:
        """Finish and remove one session recording while retaining Saved clips."""
        with self._lock:
            if not keep_pending_spans:
                self.cancel_pending_spans(session_id)
            self.stop_history_session(session_id)

            def discard() -> None:
                try:
                    if keep_pending_spans:
                        self._finish_pending_spans(session_id)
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
            for session_id in session_ids:
                self._finish_pending_spans(session_id)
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
            if session is None:
                self._pending_spans.clear()
                self.end_session(keep_windows=False)
                for session_id in tuple(self._session_holds):
                    self.stop_history_session(session_id)
            elif session == self._session:
                self.end_session()
                self.stop_history_session(session)
            else:
                for key in [
                    k for k, (s, _rep) in self._pending_spans.items() if s[0] == session
                ]:
                    del self._pending_spans[key]
                self.stop_history_session(session)

            def remove() -> None:
                if session is None:
                    self._waiting.clear()
                    self._pending_spans.clear()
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
