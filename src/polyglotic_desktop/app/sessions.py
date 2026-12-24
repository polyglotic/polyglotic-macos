"""History's live side: each source's finished captions become a session.

`SessionRecorder` owns the store on its worker thread and writes in batches;
the interface thread only enqueues. The microphone is an ordinary source.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import replace
from datetime import datetime
from functools import partial
from weakref import WeakValueDictionary

from polyglotic_desktop.app.session_messages import (
    FINISHED_BATCH_WAIT_SECONDS,
    HISTORY_ENABLED_DEFAULT,
    SEARCH_INDEX_IDLE_SECONDS,
    TICK_SECONDS,
    WRITE_BATCH_LINES,
    WRITE_BATCH_WAIT_SECONDS,
    FinishedHistorySession,
    HistoryStore,
    LiveDiscard,
    NewSession,
    RecoveryHistory,
    SessionClockOrigin,
    _HeardWords,
    history_enabled,
    recover_interrupted_recording,
    source_facts,
)
from polyglotic_desktop.app.session_recorder import SessionRecorder, sqlite_recorder
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.clause_id import parent_caption_id
from polyglotic_desktop.ports.history import (
    LineRef,
    SessionHeader,
    SessionRecording,
)

__all__ = [
    "FINISHED_BATCH_WAIT_SECONDS",
    "HISTORY_ENABLED_DEFAULT",
    "SEARCH_INDEX_IDLE_SECONDS",
    "TICK_SECONDS",
    "WRITE_BATCH_LINES",
    "WRITE_BATCH_WAIT_SECONDS",
    "CaptionArchiveSubscription",
    "FinishedHistorySession",
    "LiveDiscard",
    "NewSession",
    "RecoveryHistory",
    "SessionClockOrigin",
    "SessionRecorder",
    "begin_history_listening",
    "caption_archive",
    "history_enabled",
    "recover_interrupted_recording",
    "source_facts",
    "sqlite_recorder",
]


class CaptionArchiveSubscription:
    """Finished captions into ordinary per-source sessions."""

    def __init__(
        self,
        recorder: SessionRecorder,
        now: Callable[[], datetime],
        rules: Retention,
        perf_clock: Callable[[], float] = time.perf_counter,
        recording: SessionRecording | None = None,
    ) -> None:
        self.recorder = recorder
        self._now = now
        self._rules = rules
        self._perf_clock = perf_clock
        self.recording = recording
        self.discard_recording: Callable[[str, bool], None] | None = None
        self.discard_excluded_recording: Callable[[str], None] | None = None
        self.hold_recording: Callable[[str], Future[None]] | None = None
        self.resume_recording: Callable[[str], Future[bool]] | None = None
        self.release_recording: Callable[[str], None] | None = None
        self.clock_origin = self._new_clock_origin()
        self.describe: Callable[[str], SourceFacts] = lambda _source_id: SourceFacts(
            AppFacts(AppCategory.OTHER)
        )
        self.mic_target: Callable[[], str | None] = lambda: None
        self.title_source: Callable[[str, str], str] | None = None
        self._sessions: dict[str, SessionHeader] = {}
        self._written: dict[str, int] = {}
        self._started_at: datetime | None = None
        self._excluded_sources: set[str] = set()
        self._lines: dict[str, LineRef] = {}
        self._live_spans: dict[tuple[str, int], tuple[str, str, int, int, str]] = {}
        self._reserved_ids: dict[str, str] = {}
        self._discarded_sources: set[str] = set()
        self._live_discards: dict[str, LiveDiscard] = {}
        self._keep_results: dict[str, Future[bool]] = {}
        self._ending_choices: set[Future[bool]] = set()
        self._awaiting_quit: set[str] = set()
        self._end_card_sessions: WeakValueDictionary[str, set[str]] = (
            WeakValueDictionary()
        )
        self._discard_on_quit = False
        self.delete_generation = 0
        self.session_origin: float | None = None
        from polyglotic_desktop.app.session_marks import SessionMarkSubscription

        self.session_marks = SessionMarkSubscription(
            recorder.queue_mark,
            lambda: bool(self._sessions or self.session_origin is not None),
        )

    def begin_listening(self, origin: float) -> None:
        """Set the monotonic epoch shared by History and session audio.

        History's line and word times count from ``clock_origin``, so it moves
        to the same instant. A session already open or reserved keeps the epoch
        its lines were written against, and recording adopts that one instead.
        """
        if self._sessions or self._reserved_ids:
            if self.session_origin is None:
                self.session_origin = self.clock_origin.monotonic_s
            return
        self.clock_origin = SessionClockOrigin(origin, self._now().isoformat())
        self.session_origin = self.clock_origin.monotonic_s

    def has_active_sessions(self) -> bool:
        """Whether any History session or end-card state is currently live."""
        return bool(
            self._sessions
            or self._reserved_ids
            or self._live_discards
            or self._keep_results
            or self._excluded_sources
        )

    def active_session_ids(self) -> tuple[str, ...]:
        """IDs of History sessions currently open for live captions."""
        return tuple(header.id for header in self._sessions.values())

    def _session_owner(self, source_id: str, facts: SourceFacts | None = None) -> str:
        """Attach own-speech (MIC) lines to the active primary non-mic session (#380)."""
        source_facts = facts if facts is not None else self.describe(source_id)
        if source_facts.mine:
            target = self.mic_target()
            if (
                target
                and target != source_id
                and not self.describe(target).mine
                and self.can_record_live(target)
            ):
                return target
            existing = next(
                (
                    src
                    for src, hdr in self._sessions.items()
                    if hdr.app_category != AppCategory.MICROPHONE.value
                    and src not in self._discarded_sources
                    and src not in self._excluded_sources
                ),
                None,
            )
            if existing is not None:
                return existing
        return source_id

    def session_id_for(self, source_id: str, facts: SourceFacts | None = None) -> str:
        """History identity to use before this source's first finished caption."""
        owner = self._session_owner(source_id, facts)
        header = self._sessions.get(owner)
        if header is not None:
            return header.id
        if (
            not self._sessions
            and not self._reserved_ids
            and self.session_origin is None
        ):
            self.clock_origin = self._new_clock_origin()
        return self._reserved_ids.setdefault(owner, str(uuid.uuid4()))

    def _new_clock_origin(self) -> SessionClockOrigin:
        return SessionClockOrigin(self._perf_clock(), self._now().isoformat())

    def has_open_session(self, session_id: str) -> bool:
        return any(header.id == session_id for header in self._sessions.values())

    def line_for(self, caption_key: object) -> LineRef | None:
        """The archive identity assigned when this caption finished."""
        key = str(caption_key)
        found = self._lines.get(key)
        if found is not None:
            return found
        parent = parent_caption_id(key)
        return self._lines.get(parent) if parent != key else None

    def live_line_span(
        self, session_id: str, line_number: int
    ) -> tuple[str, str, int, int, str] | None:
        """Timing span for a live line before the async History worker flushes."""
        return self._live_spans.get((session_id, line_number))

    def _open_header(
        self, source: str, facts: SourceFacts, now: datetime, languages: str
    ) -> SessionHeader:
        category = AppCategory.MICROPHONE if facts.mine else facts.app.category
        source_id = facts.app.names[0] if facts.app.names else source
        first = next(
            (
                header
                for header in self._sessions.values()
                if header.app_category != AppCategory.MICROPHONE.value
            ),
            None,
        )
        header = NewSession(
            self.session_id_for(source, facts),
            now.isoformat(),
            None,
            category.value,
            source_id,
            languages,
            "",
            "",
            False,
            clock_origin_at=self.clock_origin.wall_at,
            title_source=self.title_source(source, source_id)
            if self.title_source
            else "",
            title_from=first.id if first else "",
        )
        self._reserved_ids.pop(source, None)
        self._sessions[source] = header
        self._written[source] = 0
        return header

    def __call__(
        self,
        update: CaptionUpdate,
        *,
        heard_words: _HeardWords | None = None,
    ) -> LineRef | None:
        if not self._rules.writes_new_sessions():
            return None
        source_id = str(update.source_id)
        facts = self.describe(source_id)
        owner = self._session_owner(source_id, facts)
        now = self._now()
        if self._started_at is None:
            self._started_at = now
        if self._rules.never_from(facts.app.names):
            self._excluded_sources.add(source_id)
            return None
        if source_id in self._discarded_sources or owner in self._discarded_sources:
            return None
        header = self._sessions.get(owner)
        if header is None:
            owner_facts = facts if owner == source_id else self.describe(owner)
            if owner != source_id and self._rules.never_from(owner_facts.app.names):
                self._excluded_sources.add(owner)
                return None
            header = self._open_header(
                owner,
                owner_facts,
                now,
                ",".join(str(language) for language in update.languages_heard),
            )
        elif not header.languages:
            header = replace(
                header, languages=",".join(map(str, update.languages_heard))
            )
            self._sessions[owner] = header
        self._written[owner] += 1
        number = self._written[owner]
        reference = LineRef(header.id, number)
        for caption_id in (
            update.caption_id,
            update.continues,
            update.display_member,
            *update.replaces,
        ):
            if caption_id is not None:
                self._lines[str(caption_id)] = reference
        if update.times is not None:
            start_ms = round(
                (update.times.speech_start - self.clock_origin.monotonic_s) * 1000
            )
            end_ms = round(
                (update.times.speech_end - self.clock_origin.monotonic_s) * 1000
            )
            if start_ms >= 0 and end_ms > start_ms and source_id.strip():
                self._live_spans[(header.id, number)] = (
                    header.id,
                    source_id,
                    start_ms,
                    end_ms,
                    header.title or source_id,
                )
        discard = self._live_discards.get(owner) or self._live_discards.get(source_id)
        held = None
        if discard is not None:
            undo = discard.undo
            if undo is None or (undo.done() and not undo.result()):
                held = discard.captions
        self.recorder.finished_caption(
            header,
            number,
            now,
            update,
            self.clock_origin.monotonic_s,
            facts.mine,
            heard_words=heard_words,
            held=held,
        )
        return reference

    def link_heard(self, update: CaptionUpdate, heard_words: _HeardWords) -> None:
        if not self._rules.writes_new_sessions():
            return
        ref = self.line_for(update.caption_id)
        if ref is not None:
            self.recorder.link_heard(ref.session_id, ref.line_number, heard_words)

    def forget_heard(self, word_id: str) -> None:
        self.recorder.forget_heard(word_id)

    def live_keep_choice(self, source_id: str) -> KeepFor:
        if (
            source_id in self._discarded_sources
            or source_id in self._live_discards
            or self.live_is_excluded(source_id)
            or not self._rules.writes_new_sessions()
        ):
            return KeepFor.NEVER
        if self._is_pinned(source_id):
            return KeepFor.FOREVER
        return self._rules.keep_for

    def _is_pinned(self, source_id: str) -> bool:
        result = self._keep_results.get(source_id)
        return result is not None and result.done() and result.result()

    def keep_live(self, source_id: str) -> Future[bool] | None:
        """Exempt one Ask session from the quit decision."""
        if self.live_keep_choice(source_id) is not KeepFor.ASK:
            return None
        if (
            result := self._keep_results.get(source_id)
        ) is not None and not result.done():
            return None
        if (header := self._sessions.get(source_id)) is None:
            header = self._open_header(
                source_id, self.describe(source_id), self._now(), ""
            )
        if not self._written[source_id]:
            self.recorder.header(header)
        result = self.recorder.pin(header.id)
        self._keep_results[source_id] = result
        return result

    def hold_live_discard(self, source_id: str) -> tuple[LiveDiscard, Future[bool]]:
        """Start holding captions and audio before acknowledging the discard."""
        request = LiveDiscard(self.session_id_for(source_id))
        self._live_discards[source_id] = request
        audio = self.hold_recording(request.session_id) if self.hold_recording else None
        marked = self.recorder.mark_live_discard(request.session_id, True)
        if audio is None:
            return request, marked
        ready: Future[bool] = Future()
        marked.add_done_callback(
            lambda result: audio.add_done_callback(
                lambda _: ready.set_result(result.result())
            )
        )
        return request, ready

    def holds_live_discard(self, source_id: str, request: LiveDiscard) -> bool:
        return self._live_discards.get(source_id) is request

    def undo_live_discard(self, request: LiveDiscard) -> Future[bool]:
        """Commit buffered content before clearing the crash-recovery decision."""
        audio = (
            self.resume_recording(request.session_id)
            if self.resume_recording is not None
            else None
        )
        undone: Future[bool] = Future()
        request.undo = undone

        def clear_mark(captions_saved: bool) -> None:
            if not captions_saved or (audio is not None and not audio.result()):
                undone.set_result(False)
                return
            self.recorder.mark_live_discard(
                request.session_id, False
            ).add_done_callback(lambda cleared: undone.set_result(cleared.result()))

        def captions_done(saved: Future[bool]) -> None:
            if audio is None:
                clear_mark(saved.result())
            else:
                audio.add_done_callback(lambda _: clear_mark(saved.result()))

        self.recorder.replay_live_captions(request.captions).add_done_callback(
            captions_done
        )
        return undone

    def wait_for_live_choices(self) -> Future[bool] | None:
        """Finish an in-flight Keep or Undo before ending the session."""
        if self._ending_choices:
            return next(iter(self._ending_choices))
        for source, request in tuple(self._live_discards.items()):
            if (undo := request.undo) is not None:
                if not undo.done():
                    return undo
                if undo.result():
                    self.resume_live(source, request)
        return next(
            (keep for keep in self._keep_results.values() if not keep.done()), None
        )

    def resume_live(self, source_id: str, request: LiveDiscard) -> None:
        """Remove the hold after the storage workers release it."""
        if not self.holds_live_discard(source_id, request):
            return
        del self._live_discards[source_id]
        if request.undo is None:
            self.recorder.resume_captions(request.captions)
            if self.release_recording is not None:
                self.release_recording(request.session_id)

    def discard_live(self, source_id: str, *, app_excluded: bool = False) -> None:
        """Discard this source's archive and leave its live captions running."""
        self._live_discards.pop(source_id, None)
        self._discarded_sources.add(source_id)
        self._keep_results.pop(source_id, None)
        header = self._sessions.pop(source_id, None)
        reserved = self._reserved_ids.pop(source_id, None)
        self._written.pop(source_id, None)
        if app_excluded and header is not None:
            self._excluded_sources.add(source_id)
        if (session_id := header.id if header is not None else reserved) is not None:
            if app_excluded:
                if self.discard_excluded_recording is not None:
                    self.discard_excluded_recording(session_id)
                elif self.recording is not None:
                    self.recording.discard_session(session_id)
            self._discard_live_id(session_id)

    def _discard_live_id(self, session_id: str) -> None:
        self._lines = {
            key: ref for key, ref in self._lines.items() if ref.session_id != session_id
        }
        self._live_spans = {
            key: span for key, span in self._live_spans.items() if key[0] != session_id
        }
        self._delete_session(session_id, only_unkept=False)

    def tick(self) -> None:
        self.recorder.retry_discards()

    def live_is_excluded(self, source_id: str) -> bool:
        return self._rules.never_from(self.describe(source_id).app.names)

    def can_record_live(self, source_id: str) -> bool:
        return source_id not in self._discarded_sources and not self.live_is_excluded(
            source_id
        )

    def _follow_retention(self, rules: Retention) -> None:
        self._rules = rules
        if rules.keep_for is not KeepFor.ASK:
            self._awaiting_quit.clear()

    def set_retention(self, rules: Retention) -> None:
        self._follow_retention(rules)
        self.recorder.set_retention(rules)

    def delete_for_never(
        self, discard_audio: Callable[[tuple[str, ...]], None] | None = None
    ) -> Future[bool]:
        """Apply Never on the worker before any later queued caption can write."""
        return self.recorder.delete_existing(
            discard_audio, next_rules=replace(self._rules, keep_for=KeepFor.NEVER)
        )

    def queue_retention(self, rules: Retention) -> None:
        added = rules.never_keep_from - self._rules.never_keep_from
        self._follow_retention(rules)
        self.recorder.queue_retention(rules)
        if added:
            active = self._sessions.keys() | self._reserved_ids.keys()
            active.update(self._live_discards, self._keep_results)
            for source in active:
                if not added.isdisjoint(self.describe(source).app.names):
                    self.discard_live(source, app_excluded=True)

    @property
    def asks_before_quit(self) -> bool:
        return self._rules.keep_for is KeepFor.ASK

    def has_sessions_to_ask_about(self) -> bool:
        return self.asks_before_quit and (
            bool(self._awaiting_quit)
            or any(
                source not in self._live_discards and not self._is_pinned(source)
                for source in self._sessions
            )
        )

    def discard_on_quit(self) -> None:
        """Apply the answer after late captions and audio have been sealed."""
        self._discard_on_quit = True

    def close(self) -> None:
        self.finish_session()
        if self._discard_on_quit:
            for session_id in sorted(self._awaiting_quit):
                self.delete_session(session_id)
        self._awaiting_quit.clear()
        self.recorder.close()

    def _finalize_detached(
        self,
        sessions: dict[str, tuple[str, int]],
        reserved: dict[str, str],
        discards: dict[str, LiveDiscard],
        keeps: dict[str, Future[bool]],
        excluded: frozenset[str],
        started_at: datetime | None,
        dispatch: Callable[[Callable[[], None]], None] | None,
    ) -> FinishedHistorySession:
        ended_at_dt = self._now()
        ended_at = ended_at_dt.isoformat()
        asks = self.asks_before_quit
        complete: Future[dict[str, tuple[str, int]]] = Future()
        finished = FinishedHistorySession(
            excluded,
            complete,
            tuple(session_id for session_id, _ in sessions.values()),
            {source: session_id for source, (session_id, _) in sessions.items()},
            started_at,
            ended_at_dt,
        )
        choices = (*keeps.values(), *(r.undo for r in discards.values() if r.undo))
        settled: Future[bool] = Future()

        def finalize() -> None:
            for choice in choices:
                if not choice.done() and dispatch is not None:
                    self._ending_choices.add(settled)
                    choice.add_done_callback(lambda _: dispatch(finalize))
                    return
                choice.result()
            for source, request in discards.items():
                if request.undo is None or not request.undo.result():
                    self._discard_live_id(request.session_id)
                    sessions.pop(source, None)
                    reserved.pop(source, None)
            if self.recording is not None:
                for session_id in reserved.values():
                    self.recording.discard_session(session_id)
            if asks:
                self._awaiting_quit.update(
                    session_id
                    for source, (session_id, _) in sessions.items()
                    if source not in keeps or not keeps[source].result()
                )
            for session_id, _ in sessions.values():
                self.recorder.end(session_id, ended_at)
            if sessions:
                self.recorder.confirm_ended(sessions, complete)
            else:
                complete.set_result({})
            self._ending_choices.discard(settled)
            settled.set_result(True)

        finalize()
        return finished

    def finish_session(
        self, dispatch: Callable[[Callable[[], None]], None] | None = None
    ) -> FinishedHistorySession:
        """Detach the ending sessions before waiting for their storage choices."""
        sessions = {
            source: (header.id, self._written[source])
            for source, header in self._sessions.items()
        }
        reserved, self._reserved_ids = self._reserved_ids, {}
        discards, self._live_discards = self._live_discards, {}
        keeps, self._keep_results = self._keep_results, {}
        excluded = frozenset(self._excluded_sources)
        started_at = self._started_at
        self._sessions.clear()
        self._written.clear()
        self._started_at = None
        self._discarded_sources.clear()
        self._excluded_sources.clear()
        self.clock_origin = self._new_clock_origin()
        self.session_origin = None
        return self._finalize_detached(
            sessions, reserved, discards, keeps, excluded, started_at, dispatch
        )

    def detach_recordings_for_delete_all(self) -> tuple[str, ...]:
        """Move incoming captions to a new session while the archive is cleared."""
        ids = {
            *(header.id for header in self._sessions.values()),
            *self._reserved_ids.values(),
            *self._awaiting_quit,
        }
        self._sessions.clear()
        self._reserved_ids.clear()
        self._written.clear()
        self._live_discards.clear()
        self._keep_results.clear()
        self._lines.clear()
        self._live_spans.clear()
        self._awaiting_quit.clear()
        self._started_at = None
        self._excluded_sources.clear()
        self.delete_generation += 1
        self.clock_origin = self._new_clock_origin()
        if self.session_origin is not None:
            self.session_origin = self.clock_origin.monotonic_s
        return tuple(sorted(ids))

    def finish_source(
        self,
        source_id: str,
        dispatch: Callable[[Callable[[], None]], None] | None = None,
    ) -> FinishedHistorySession | None:
        """Finalize and detach one closed source's History session."""
        header = self._sessions.pop(source_id, None)
        written = self._written.pop(source_id, 0)
        reserved = self._reserved_ids.pop(source_id, None)
        discard = self._live_discards.pop(source_id, None)
        keep = self._keep_results.pop(source_id, None)
        was_discarded = source_id in self._discarded_sources
        self._discarded_sources.discard(source_id)
        was_excluded = source_id in self._excluded_sources
        self._excluded_sources.discard(source_id)
        if header is not None:
            self._live_spans = {
                key: span
                for key, span in self._live_spans.items()
                if key[0] != header.id
            }
        started_at = self._started_at
        if not self._sessions and not self._reserved_ids:
            self._started_at = None
            self.clock_origin = self._new_clock_origin()
            self.session_origin = None
        if not (header or reserved or discard or keep or was_discarded or was_excluded):
            return None
        return self._finalize_detached(
            {source_id: (header.id, written)} if header is not None else {},
            {source_id: reserved} if reserved is not None else {},
            {source_id: discard} if discard is not None else {},
            {source_id: keep} if keep is not None else {},
            frozenset({source_id} if was_excluded else ()),
            started_at,
            dispatch,
        )

    def detach_session(self, session_id: str) -> None:
        """Continue the matching source in a fresh session after deletion."""
        if (card := self._end_card_sessions.pop(session_id, None)) is not None:
            card.discard(session_id)
        for source_id, header in tuple(self._sessions.items()):
            if header.id == session_id:
                del self._sessions[source_id]
                del self._written[source_id]
                self._live_discards.pop(source_id, None)
                self._keep_results.pop(source_id, None)
                break
        for source_id, reserved in tuple(self._reserved_ids.items()):
            if reserved == session_id:
                del self._reserved_ids[source_id]
                break
        self._awaiting_quit.discard(session_id)
        if not self._sessions and not self._reserved_ids:
            self.clock_origin = self._new_clock_origin()
            if self.session_origin is not None:
                self.session_origin = self.clock_origin.monotonic_s

    def end_card_discard(self, session_id: str) -> Callable[[], None]:
        """A later row Delete takes ownership of that row and its Undo."""
        candidate = {session_id}
        self._end_card_sessions[session_id] = candidate

        def discard() -> None:
            if candidate:
                self.delete_session(session_id)

        return discard

    def delete_session(self, session_id: str) -> None:
        """Queue a final Don't keep choice."""
        self._delete_session(session_id, only_unkept=True)

    def _delete_session(self, session_id: str, *, only_unkept: bool) -> None:
        if self.discard_recording is not None:
            self.discard_recording(session_id, only_unkept)
            return
        discard_audio = (
            partial(self.recording.discard_session, session_id)
            if self.recording is not None
            else None
        )
        self.recorder.delete(
            session_id, discard_audio=discard_audio, only_unkept=only_unkept
        )


def begin_history_listening(
    history: CaptionArchiveSubscription | None,
    clock: Callable[[], float] = time.perf_counter,
) -> None:
    """Give History and session recording the listening session's one epoch."""
    if history is not None:
        history.begin_listening(clock())


def caption_archive(
    store_factory: Callable[[], HistoryStore],
    *,
    rules: Retention,
    now: Callable[[], datetime],
    enabled: bool,
    perf_clock: Callable[[], float] = time.perf_counter,
    recording: SessionRecording | None = None,
    saved: Callable[[str], None] = lambda _session_id: None,
    failed: Callable[[], None] = lambda: None,
    discard_failed: Callable[[], None] = lambda: None,
    saved_words: Callable[[CaptionUpdate], Iterable[str]] = lambda _update: (),
) -> CaptionArchiveSubscription | None:
    """Compose the hidden feature; off means no worker, file, or subscription."""

    if not enabled:
        return None
    recorder = sqlite_recorder(
        store_factory,
        enabled=True,
        start_on_demand=True,
        saved=saved,
        failed=failed,
        discard_failed=discard_failed,
        saved_words=saved_words,
    )
    return CaptionArchiveSubscription(
        recorder, now, rules, perf_clock, recording=recording
    )
