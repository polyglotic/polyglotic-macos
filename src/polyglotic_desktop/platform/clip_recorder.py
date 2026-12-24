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

from polyglotic_desktop.core.listening.clause_id import parent_caption_id
from polyglotic_desktop.core.listening.clip_limits import (
    BACKLOG_BYTES,
    HISTORY_MIB,
    MARGIN,
    RECENT_SECONDS,
    SESSION_GAP_FILL_SECONDS,
)
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE as RATE
from polyglotic_desktop.platform.audio_buffer import (
    PAUSE_SAMPLES,
    PcmRing,
    blend_pause,
)
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio, SessionAudioWriter
from polyglotic_desktop.ports.clips import (
    CaptionRefs,
    ClipMode,
    ClipTiming,
    Recording,
    SentenceSpan,
)

log = getLogger(__name__)
_STORAGE_ERRORS = (OSError, sqlite3.Error, sf.LibsndfileError, ValueError)
type _Parts = Sequence[tuple["_Window", str]]
type _Spans = tuple[SentenceSpan, ...]
type _Cut = tuple[_Spans, int | None, bool]
_MS = RATE // 1000


@dataclass
class _Caption:
    start: int
    end: int
    at: int
    ring: PcmRing
    late_capture: bool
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
        self.source, self.label, self.session = source, label, session
        self.failed = False
        # Publish finished clips under the recorder lock; encoding stays on the worker.
        self._lock = lock
        self.saved_as: dict[str, str | None] = {}
        self.history_bytes = 0
        self.ring = PcmRing(RECENT_SECONDS)
        self.captions: dict[str, _Caption] = {}
        self.pending: set[str] = set()

    def frame(self, at: int, samples: np.ndarray, protected: set[str]) -> None:
        if at < 0:
            samples, at = samples[-at:], 0
        if not len(samples):
            return
        # FLAC PCM16 is the working format too. All conversion runs off capture.
        pcm = np.rint(np.clip(samples, -1, 32767 / 32768) * 32768).astype(np.int16)
        self.ring.write(at, pcm)
        for key in tuple(self.pending):
            if self.captions[key].end + round(MARGIN.value * RATE) <= self.ring.end:
                self.freeze(key, protected)

    def mark(self, key: str, start: int, end: int) -> None:
        if end <= self.ring.first or end <= start or not self.ring.end:
            return
        margin = round(MARGIN.value * RATE)
        late_capture = start < self.ring.origin
        # A lead-in may predate the first packet without any eviction.
        if self.ring.origin - margin <= start < self.ring.origin:
            start = self.ring.origin
        # A request longer than the whole ring keeps its most recent window.
        at = max(start - margin, end + margin - len(self.ring.pcm))
        old = self.captions.get(key)
        if old is not None:
            self.history_bytes -= len(old.audio)
        with self._lock:
            self.captions[key] = _Caption(
                max(start, at), end, at, self.ring, late_capture
            )
        self.pending.add(key)
        if end + margin <= self.ring.end:
            self.freeze(key)

    def freeze(self, key: str, protected: set[str] | None = None) -> None:
        caption = self.captions[key]
        # The ring can advance while we wait for trailing padding. Only
        # padding may be lost. A missing speech edge needs the session cut.
        if caption.start < self.ring.first or caption.end > self.ring.end:
            with self._lock:
                del self.captions[key]
            self.pending.discard(key)
            return
        caption.at = max(caption.at, self.ring.first)
        pcm = self.ring.read(caption.at, caption.end + round(MARGIN.value * RATE))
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
        on_timing: Callable[[str, tuple[ClipTiming, ...]], None] | None = None,
    ) -> None:
        self.clock = clock
        # Every captioned source keeps a bounded in-memory window so live Save works without Record.
        self.clipping = False
        self._clipping: dict[str, _Window] = {}
        self._label_of = label_of
        self._waiting: dict[str, tuple[_Parts, _Cut]] = {}
        self._pending_spans: dict[str, _Cut] = {}
        self._on_timing = on_timing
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
                    self._finish_pending_spans(held.session)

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
            for key, (parts, _) in tuple(self._waiting.items()):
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
            for parts, _ in self._waiting.values()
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
        resolved = parent_caption_id(key)

        def current() -> _Caption | None:
            held = self._clipping.get(source)
            if held is None:
                return None
            lookup = key if key in held.captions or key in held.saved_as else resolved
            saved = held.saved_as.get(lookup, "")
            if saved is None or saved in self._marked_removed:
                return None
            return held.captions.get(lookup)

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
        spans: _Spans = (),
        margin_ms: int | None = None,
        replace: bool = False,
    ) -> None:
        with self._lock:
            if not key or key in self._deleted_sentences:
                return
            unique = dict.fromkeys(captions)
            # Live marks share the app capture clock. Never attach unrelated
            # recordings to one History owner, even when their marks overlap.
            owners = {self._active[s].session for s, _ in unique if s in self._active}
            if len(owners) > 1 or any(not s.strip() or not c for s, c in unique):
                return
            parts = [
                (self._clipping[src], cap)
                for src, cap in unique
                if src in self._clipping
            ]
            if len(parts) != len(unique):
                parts.clear()
            if not parts and not spans:
                return
            for held, cap in parts:
                held.saved_as[cap] = key
            self._submit(lambda: self._save(key, parts, (spans, margin_ms, replace)))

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
        span = session_id, source_id, start_ms, end_ms, label
        self.save_sentence(key, (), spans=(span,), margin_ms=margin_ms, replace=replace)

    def _save(self, key: str, parts: _Parts, cut: _Cut, *, final: bool = False) -> None:
        spans, margin, replace = cut
        with self._lock:
            if key in self._deleted_sentences:
                return
            if previous := self._pending_spans.pop(key, None):
                replace |= previous[2]
            self._waiting.pop(key, None)
            if any(cap in held.pending for held, cap in parts):
                self._waiting[key] = parts, (spans, margin, replace)
                return
        if not replace and self.store.has(key):
            return
        buffered: list[tuple[str, int, int, _Caption | None]] = [
            (held.source, c.start, c.end, c)
            for held, cap in parts
            if (c := held.captions.get(cap)) and c.audio
        ]
        complete = bool(buffered) and len(buffered) == len(parts)
        late = complete and any(c.late_capture for *_, c in buffered if c is not None)
        result: tuple[bytes, tuple[ClipTiming, ...]] | None = None
        if (not complete or late) and spans:
            session, source, _, _, label = spans[0]
            label = label or source
            if all(
                sid and sid == session and src.strip() and 0 <= a < b
                for sid, src, a, b, _ in spans
            ):
                pieces: list[tuple[str, int, int, _Caption | None]] = [
                    (src, a * _MS, b * _MS, None) for _, src, a, b, _ in spans
                ]
                with self._lock:
                    deferred = any(
                        h.session == session and not h.failed and h.source == src
                        for h in self._open_sessions
                        for src, *_ in pieces
                    )
                    if deferred:
                        self._pending_spans[key] = spans, margin, replace or complete
                if not deferred:
                    result = self._render(session, pieces, margin, final)
        if result is None and complete:
            first = parts[0][0]
            session = self.session_of(first.source) or first.session
            label = first.label
            result = self._render(session, buffered, margin, final)
        if result is None:
            return
        data, timing = result
        with self._lock:
            if key in self._deleted_sentences:
                return
            marked = key in self._marked_removed
        recording = Recording(key, session, time.time(), ClipMode.SENTENCE, label, 0)
        write = self.store.replace_recording if replace else self.store.append
        write(recording, [(0, data)])
        if marked:
            self.store.mark_removed(key)
        if self._on_timing:
            self._on_timing(key, timing)

    def _render(
        self,
        session: str,
        pieces: list[tuple[str, int, int, _Caption | None]],
        margin_ms: int | None,
        final: bool,
    ) -> tuple[bytes, tuple[ClipTiming, ...]] | None:
        """Read either complete live captions or one aligned session, never a mix."""
        pieces.sort(key=lambda p: p[1])
        source, first, last, caption = pieces[0]
        if len(pieces) == 1 and caption:
            return caption.audio, (
                ClipTiming(source, first, last, first - caption.at, None),
            )
        margin = round(MARGIN.value * RATE)
        outer = margin if margin_ms is None else margin_ms * _MS
        stop = max(p[2] for p in pieces)
        if not caption:
            audio = self.session_audio
            if audio and (audio.root / session).is_dir():
                read = partial(audio.span_pcm, session, allow_pending_deletion=final)
            else:
                if len({p[0] for p in pieces}) > 1:
                    index = self.store.session_audio(session)
                    if not index or not index.has_history_timing:
                        return None
                read = partial(self.store.session_span_pcm, session)
        limit = min(RECENT_SECONDS * RATE, stop - first + 2 * max(margin, outer))
        out = np.zeros(limit, dtype=np.int32)
        timing: list[ClipTiming] = []
        covered: dict[str, int] = {}
        # Cursor is the output frame at the latest speech end (until) on
        # the input clock. Nested turns don't advance either boundary.
        cursor, until = 0, first
        tail = out[:0]
        for src, start, end, cap in pieces:
            size = end - start
            gap = start - until
            bridge = 0 < gap <= PAUSE_SAMPLES and covered.get(src) == until
            if cap:
                pcm, _ = sf.read(io.BytesIO(cap.audio), dtype="int16")
                lead = start - cap.at
                if bridge and cap.ring.first <= until:
                    tail = cap.ring.read(until, start)
            else:
                pad = outer if start == first else margin
                lo = until if bridge else max(0, start - pad)
                hi = end + (outer if end == stop else margin)
                # Require actual decoded edges for every row, including overlaps.
                pcm = read(src, lo, hi, required_frames=(start, end - 1))
                if pcm is None:
                    return None
                lead = start - lo
                if lead and len(pcm) < hi - lo:
                    # Either margin may have been trimmed. Locate the first speech frame.
                    prefix = read(src, lo, start + 1, required_frames=(start,))
                    if prefix is None:
                        return None
                    lead = len(prefix) - 1
            continuous = bridge and (cap is None or cap.ring.first <= until)
            pause = (
                blend_pause(tail, pcm[:lead], gap, continuous=continuous)
                if timing
                else pcm[:lead]
            )
            at = cursor + len(pause) + min(0, gap)
            if at + size > limit or lead + size > len(pcm):
                return None
            out[cursor : cursor + len(pause)] = pause
            # Session playback sums different sources. Count a source only once.
            skip = max(0, covered.get(src, 0) - start)
            if skip < size:
                out[at + skip : at + size] += pcm[lead + skip : lead + size]
                covered[src] = end
            timing.append(ClipTiming(src, start, end, at, None if cap else session))
            if end > until:
                until, cursor, tail = end, at + size, pcm[lead + size :]
        if cursor + len(tail) > limit:
            return None
        out[cursor : cursor + len(tail)] = tail
        pcm = out[: cursor + len(tail)].clip(-32768, 32767).astype(np.int16)
        return flac(pcm), tuple(timing)

    def _finish_saves(self) -> None:
        waiting, self._waiting = self._waiting, {}
        for key, (parts, cut) in waiting.items():
            self._save(key, parts, cut)

    def _take_pending(self, session_id: str) -> list[tuple[str, _Cut]]:
        with self._lock:
            return [
                (key, self._pending_spans.pop(key))
                for key, (spans, _, _) in tuple(self._pending_spans.items())
                if spans[0][0] == session_id
            ]

    def _finish_pending_spans(self, session_id: str) -> None:
        for key, cut in self._take_pending(session_id):
            self._save(key, (), cut, final=True)

    def cancel_pending_spans(self, session_id: str) -> None:
        """Drop queued live-span cuts for an excluded session before stopping it."""

        def clear() -> None:
            self._take_pending(session_id)

        with self._lock:
            clear()
            self._submit(clear)

    def has(self, key: str) -> bool:
        """Whether saved sentence `key` has its own clip, kept or still being
        saved: Listen plays it first."""
        with self._lock:
            if not self._visible(key):
                return False
            waiting = key in self._waiting
        return waiting or self.store.has(key)

    def _visible(self, key: str) -> bool:
        with self._lock:
            return (
                key not in self._marked_removed and key not in self._deleted_sentences
            )

    def _ready(self, key: str) -> bool:
        if not self._visible(key):
            return False
        self.drain()
        return self._visible(key)

    def sentence_flac_size(self, key: str) -> int | None:
        return self.store.sentence_flac_size(key) if self._visible(key) else None

    def sentence_flac(self, key: str, *, max_bytes: int | None = None) -> bytes | None:
        if not self._ready(key):
            return None
        return self.store.sentence_flac(key, max_bytes=max_bytes)

    def playback(self, key: str) -> Iterator[tuple[bytes, int]]:
        return self.store.playback(key) if self._ready(key) else iter(())

    def mark_sentence_removed(self, key: str) -> None:
        with self._lock:
            self._marked_removed.add(key)
            self._submit(partial(self.store.mark_removed, key))

    def restore_sentence_clip(self, key: str) -> None:
        with self._lock:
            self._marked_removed.discard(key)
            self._submit(partial(self.store.unmark_removed, key))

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

    def _stop_held_sessions(self) -> None:
        for session_id in tuple(self._session_holds):
            self.stop_history_session(session_id)

    def _delete_audio(self, session_ids: tuple[str, ...] | None) -> None:
        if self.session_audio is None:
            return
        if session_ids is None:
            self.session_audio.delete_all()
        else:
            for session_id in session_ids:
                self.session_audio.delete(session_id)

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
                    self._delete_audio((session_id,))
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
            self._delete_audio(session_ids)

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
                self._stop_held_sessions()
            elif session == self._session:
                self.end_session()
                self.stop_history_session(session)
            else:
                self.cancel_pending_spans(session)
                self.stop_history_session(session)

            def remove() -> None:
                if session is None:
                    self._waiting.clear()
                    self._pending_spans.clear()
                self.store.delete(session=session)
                self._delete_audio(None if session is None else (session,))
                finished()

            self._submit(remove)

    def drain(self) -> None:
        self._worker.submit(lambda: None).result()

    def close(self) -> None:
        self.end_session()
        with self._lock:
            self._stop_held_sessions()
        self._worker.shutdown()
