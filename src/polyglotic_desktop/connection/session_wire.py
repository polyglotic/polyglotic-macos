"""WebSocket receive/dispatch, send/drain/resend, and watchdog mixin."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from websockets.asyncio.client import ClientConnection
from websockets.exceptions import ConnectionClosed

from polyglotic_desktop.connection import listening, protocol
from polyglotic_desktop.connection.failures import ANNOUNCED_GOING_AWAY
from polyglotic_desktop.connection.session_types import (
    FINISHED_SPEECH_ONLY,
    SPEECH_TIMES_KEPT,
    Status,
    _close_code,
    caption_log,
    log,
)
from polyglotic_desktop.core.listening import delays, unstable
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    SpeechTimes,
)
from polyglotic_desktop.core.listening.held_back import (
    LIVE_UPDATES_HELD_BACK,
)
from polyglotic_desktop.core.listening.recheck import (
    ANSWER_WITHIN_SEC,
)
from polyglotic_desktop.core.listening.timing import (
    CaptionId,
    Decision,
    SpeechKind,
    TranscriptionRequest,
)
from polyglotic_desktop.core.listening.unstable import stalled
from polyglotic_desktop.perf import trace

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.maintenance import Maintenance


if TYPE_CHECKING:
    from polyglotic_desktop.connection.session_types import _SessionFields as _WireBase
else:
    _WireBase = object


class SessionWireMixin(_WireBase):
    """Message receive/dispatch, speech sending/draining, and stall watchdog."""

    if TYPE_CHECKING:

        def _told(
            self, window: protocol.MaintenanceWindow | None
        ) -> Maintenance | None: ...
        def _hold(self, window: Maintenance | None) -> None: ...

    async def _receive(self, websocket: ClientConnection) -> None:
        translations = listening.LiveTranslations(SPEECH_TIMES_KEPT)
        while True:
            try:
                data = await websocket.recv()
            except ConnectionClosed as closed:
                self._closed_with = _close_code(closed)
                return
            self._last_heard = time.monotonic()
            message = self._decode(data)
            if self._dispatch(message, translations):
                return

    def _dispatch(
        self,
        message: protocol.Message | None,
        translations: listening.LiveTranslations,
    ) -> bool:
        if isinstance(message, protocol.CaptionUpdate):
            self._caption(message, translations)
        elif isinstance(message, protocol.LiveTranslation):
            if self._live_translation and self._settings.live_translation:
                translated = translations.translated(message)
                if translated is not None:
                    self._notify(self._listener.caption_updated, translated)
        elif isinstance(message, protocol.Pace):
            self._notify(self._listener.pace_changed, message.live_interval_min)
        elif isinstance(message, protocol.Minutes):
            self._notify(self._listener.minutes_changed, message.used, message.left)
        elif isinstance(message, protocol.AllowanceUpdate):
            self._notify(self._listener.allowance_changed, message)
        elif isinstance(message, protocol.Notice):
            self._going_away_told |= message.code in ANNOUNCED_GOING_AWAY
            self._notify(self._listener.notice, message.code)
        elif isinstance(message, protocol.Plan):
            self._notify(self._listener.plan_changed, message)
        elif isinstance(message, protocol.Maintenance):
            self._hold(self._told(message.window))
        elif isinstance(message, protocol.LimitReached):
            log.info("listening stops: %s", message.kind)
            if message.plan is not None:
                self._notify(self._listener.plan_changed, message.plan)
        elif isinstance(message, protocol.RecheckResult):
            self._notify(self._listener.rechecked, listening.recheck_result(message))
        elif isinstance(message, protocol.Error):
            self._progress.errors += 1
            self._server_error(message)
            if (
                self._purpose == "listen"
                and message.code == "processing_failed"
                and self._failures.failed()
            ):
                log.info("reconnecting after consecutive failed captions")
                return True
        elif self._exchange is not None and isinstance(
            message,
            protocol.Received | protocol.LearningState | protocol.LearningDeleted,
        ):
            self._exchange.heard(message)
            self._wake.set()
        elif isinstance(
            message,
            protocol.AllowanceExhausted
            | protocol.RegistrationRequired
            | protocol.CrossBorderConsentRequired,
        ):
            self._terminal = message
            if isinstance(message, protocol.AllowanceExhausted):
                self._notify(self._listener.allowance_changed, message)
            return True
        return False

    def _caption(
        self, message: protocol.CaptionUpdate, translations: listening.LiveTranslations
    ) -> None:
        if message.kind != "live":
            self.unanswered.answered(message.caption_id, message.replaces or ())
        if message.kind != "withdrawn":
            self._failures.captioned()
        update = self._timed(listening.caption_update(message), message.trace)
        is_respoken = getattr(self._listener, "respoken", None)
        if is_respoken is not None and is_respoken(update.caption_id):
            update = replace(update, respoken=True)
        if self._live_translation:
            translations.original(update, message.trace.seq if message.trace else None)
        self._summary.caption_updated(update, time.perf_counter())
        self._notify(self._listener.caption_updated, update)

    def _server_error(self, message: protocol.Error) -> None:
        caption_id = message.caption_id
        if caption_id is not None and self._answers_finished_speech(
            message.code, caption_id, message.kind
        ):
            ended = self._ends_the_caption(message)
            self.unanswered.answered(caption_id)
            self._summary.failed(CaptionId(caption_id))
            self._speech_sent.pop((caption_id, "finished"), None)
            if ended:
                self._notify(self._listener.caption_dropped, CaptionId(caption_id))
        if caption_id is not None:
            caption_log.info(
                delays.line("error", caption_id, code=message.code, kind=message.kind)
            )
        if message.code == "processing_failed":
            self._notify(self._listener.caption_failed)
        if self._refuses_a_live_update(message):
            self._live_update_held(self._held_back.refused(time.monotonic()))
        else:
            log.warning("the server: error %s (fatal: %s)", message.code, message.fatal)
        if self._exchange is not None:
            self._exchange.heard(message)

    def _ends_the_caption(self, message: protocol.Error) -> bool:
        """Whether an `error` naming a caption means its finished caption
        won't come, so its live caption ends: it refused or failed the
        finished speech - said so (`kind`), only ever said of finished
        speech (`FINISHED_SPEECH_ONLY`), or, from a server that doesn't say,
        about a caption whose finished speech awaits its answer. Not a live
        update refused before its finished speech was sent: that comes."""
        if message.kind is not None:
            return message.kind == "finished"
        return (
            message.code in FINISHED_SPEECH_ONLY
            or message.caption_id in self.unanswered
        )

    def _refuses_a_live_update(self, message: protocol.Error) -> bool:
        """Whether an `error` is the server refusing a live update at its
        speech limit: the caption carries on, and so does the session. A
        server that doesn't say which kind it refused (before 2026-11-11)
        is taken to mean a live update unless the caption's finished
        speech is waiting for its answer."""
        if message.code != "speech_limit_reached" or message.caption_id is None:
            return False
        if message.kind is not None:
            return message.kind == "live"
        return message.caption_id not in self.unanswered

    def _live_update_held(self, tell: bool) -> None:
        """A live update was held back - it waited its turn in the app, or
        the server refused it: the learner is told once in a while
        (`HeldBack`), and the log says how many once a minute."""
        if tell:
            self._notify(self._listener.notice, LIVE_UPDATES_HELD_BACK)
        counted = self._held_back.to_log(time.monotonic())
        if counted is not None:
            self._log_held_back(counted.waited, counted.refused)

    @staticmethod
    def _log_held_back(waited: int, refused: int) -> None:
        if refused:
            log.warning(
                "live updates held back since the last such line: the server "
                "refused %d at its speech limit, %d waited their turn here",
                refused,
                waited,
            )
        else:
            log.info(
                "live updates held back since the last such line: %d waited "
                "their turn under the speech ceiling",
                waited,
            )

    def _answers_finished_speech(
        self, code: str, caption_id: str, kind: str | None
    ) -> bool:
        """Whether an `error` naming a caption answers the caption's
        finished speech - the caption then failed - or may be refusing one
        of its live updates. A server since 2026-11-11 says which (`kind`,
        its decision 0052): refused finished speech is answered, and isn't
        waited for (waiting, it held "Connection
        unstable" up for good). One that doesn't say: while the caption's
        finished speech is unanswered, only `processing_failed` answers it;
        any other error (a live update refused by `speech_limit_reached`
        above all) leaves the caption waiting for its finished answer, and
        a reconnect still sends its speech again - until it's given up
        (`UnansweredSpeech.give_up`)."""
        if kind == "finished":
            return True
        return code in FINISHED_SPEECH_ONLY or caption_id not in self.unanswered

    async def _send(self, websocket: ClientConnection) -> None:
        try:
            while True:
                await self._wake.wait()
                self._wake.clear()
                if self._settings_changed.is_set():
                    self._settings_changed.clear()
                    if (
                        self._purpose == "listen"
                        and self._live_translation != self._settings.live_translation
                    ):
                        return
                    settings = listening.settings(self._settings, self._limits.targets)
                    await websocket.send(protocol.encode(settings))
                if self._exchange is not None:
                    first, self._first = self._first, []
                    for message in first + self._exchange.more():
                        await websocket.send(message)
                again, self._again = self._again, []
                for frame in again + self._take_handed():
                    await websocket.send(self._resend(frame))
                    self._progress.sent()
                rechecks, self._rechecks = self._rechecks, []
                for asked, frame in rechecks:
                    if time.monotonic() - asked < ANSWER_WITHIN_SEC:
                        await websocket.send(frame)
                while (item := self._take_speech()) is not None:
                    decision, speech = item
                    seq = self._numbered(decision)
                    out = listening.outgoing(
                        decision, speech, self._settings, self._limits.targets, seq
                    )
                    if out is None:
                        self._not_sent(decision, "no_audio", seq)
                        continue
                    if (
                        isinstance(out, bytes)
                        and len(out) > self._limits.speech_frame_bytes
                    ):
                        log.warning(
                            "a %d-byte speech frame is over the limit", len(out)
                        )
                        self._not_sent(decision, "over_frame_limit", seq)
                        continue
                    if (
                        isinstance(decision, TranscriptionRequest)
                        and decision.kind is SpeechKind.FINISHED
                        and isinstance(out, bytes)
                    ):
                        self.unanswered.sending(
                            decision.caption_id, decision.replaces, out
                        )
                    if isinstance(decision, TranscriptionRequest):
                        self._summary.speech_sent(decision, time.perf_counter())
                        if decision.held:
                            self._live_update_held(
                                self._held_back.waited(time.monotonic())
                            )
                    else:  # withdrawn: the server answers nothing more for it
                        self.unanswered.withdrawn(decision.caption_id)
                    self._sending(decision, out, seq)
                    await websocket.send(out)
                    if isinstance(out, bytes):
                        self._progress.sent()
                    trace.tracer().mark(seq, "sent")
        except ConnectionClosed as closed:
            self._closed_with = _close_code(closed)

    async def _ping(self, websocket: ClientConnection, every: float) -> None:
        try:
            while True:
                await asyncio.sleep(every)
                await websocket.send(protocol.encode(protocol.Ping()))
        except ConnectionClosed as closed:
            self._closed_with = _close_code(closed)

    async def _drain_send(
        self, websocket: ClientConnection, out: str | bytes, deadline: float
    ) -> bool:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        if self._stop_deadline is None:
            await websocket.send(out)
        else:
            await asyncio.wait_for(websocket.send(out), remaining)
        return True

    async def _drain(
        self, websocket: ClientConnection, receive: asyncio.Task[Any]
    ) -> None:
        """Stopping: the finished speech still waiting goes out, and its
        answers are awaited for up to `drain_within` (or the caller's stop
        deadline if earlier)."""
        deadline = time.monotonic() + self._timings.drain_within
        if self._stop_deadline is not None:
            deadline = min(deadline, self._stop_deadline)
        if time.monotonic() >= deadline:
            return
        try:
            again, self._again = self._again, []
            for frame in again + self._take_handed():
                if not await self._drain_send(websocket, self._resend(frame), deadline):
                    return
                self._progress.sent()
            while (item := self._take_speech()) is not None:
                if time.monotonic() >= deadline:
                    return
                decision, speech = item
                if (
                    isinstance(decision, TranscriptionRequest)
                    and decision.kind is SpeechKind.LIVE
                ):
                    continue
                seq = self._numbered(decision) if self._live_translation else None
                out = listening.outgoing(
                    decision, speech, self._settings, self._limits.targets, seq
                )
                if out is None or (
                    isinstance(out, bytes)
                    and len(out) > self._limits.speech_frame_bytes
                ):
                    continue
                if isinstance(decision, TranscriptionRequest) and isinstance(
                    out, bytes
                ):
                    self.unanswered.sending(decision.caption_id, decision.replaces, out)
                    self._summary.speech_sent(decision, time.perf_counter())
                self._sending(decision, out, seq)
                if not await self._drain_send(websocket, out, deadline):
                    return
                if isinstance(out, bytes):
                    self._progress.sent()
                trace.tracer().mark(seq, "sent")
            while (
                len(self.unanswered)
                and not receive.done()
                and time.monotonic() < deadline
            ):
                await asyncio.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
        except (ConnectionClosed, TimeoutError):
            return
        if len(self.unanswered):
            log.info(
                "stopped with %d finished caption(s) unanswered", len(self.unanswered)
            )

    def _resend(self, frame: bytes) -> bytes:
        """A retried finished frame keeps its caption but has a fresh wire revision."""
        if not self._live_translation:
            return frame
        h, audio = protocol.read_speech_frame(frame)
        now = time.perf_counter()
        seq = trace.tracer().sending(
            trace.speech_key(h.caption_id, h.kind, h.section, h.speech_end),
            h.source.category,
            h.speech_end - h.speech_start,
            now,
        )
        self._remember_sent(
            h.caption_id, h.kind, h.speech_start, h.speech_end, now, seq
        )
        trace.tracer().mark(seq, "sent")
        return protocol.speech_frame(h.model_copy(update={"seq": seq}), audio)

    def _take_handed(self) -> list[bytes]:
        """On the session's thread: finished speech handed over since last
        asked (`take_on`), kept as this session's own unanswered speech;
        returns its frames, to send."""
        with self._handed_lock:
            handed, self._handed = self._handed, []
        if handed:
            self.unanswered.take_on(handed)
            log.info(
                "%d finished caption(s) a closed session left unanswered,"
                " sent again here",
                len(handed),
            )
        return [h.frame for h in handed]

    async def _settled(self) -> None:
        """Returns once a sync session's exchange is done, or it has had
        `sync_within` seconds."""
        deadline = time.monotonic() + self._timings.sync_within
        while time.monotonic() < deadline:
            if self._exchange is None or (not self._first and self._exchange.settled()):
                return
            await asyncio.sleep(0.05)
        log.info("sync session: not every answer came in time")

    async def _watch(self) -> None:
        """Watch for a dead connection, a stalled answer or an idle speech sender."""
        every = self._timings.ping_every or float(self._limits.ping_seconds)
        opened = time.monotonic()
        try:
            while True:
                now = time.monotonic()
                silent = now - self._last_heard
                if silent >= self._timings.dead_after:
                    log.info("no message from the server for %.0fs", silent)
                    return
                if self._purpose == "listen":
                    if await self._progress.needs_reconnect(
                        now, self._timings.speech_idle_after
                    ):
                        return
                    self._give_up()
                    waiting = self.unanswered.waiting_since()
                    self._say_stalled(
                        stalled(
                            # speech sent again after a reconnect waits from
                            # now: this connection hasn't kept it waiting yet
                            None if waiting is None else max(waiting, opened),
                            self._last_heard,
                            every,
                            now,
                        )
                    )
                await asyncio.sleep(min(1.0, self._timings.dead_after - silent))
        finally:
            self._say_stalled(
                False
            )  # this connection is over: its state says what's next

    def _give_up_for_maintenance(self) -> None:
        """A planned maintenance window: finished speech still unanswered
        from before it isn't sent after it - minutes old by then, and every
        app at once. Counted as dropped."""
        for caption_id in self.unanswered.give_up_all():
            caption_log.info(delays.line("dropped", caption_id, why="maintenance"))
            self._speech_sent.pop((caption_id, "finished"), None)
            self._summary.failed(CaptionId(caption_id))
            self._notify(self._listener.caption_dropped, CaptionId(caption_id))

    def _give_up(self) -> None:
        """Finished speech that won't be answered stops being waited for,
        and counts as dropped: it mustn't hold the stall up for good."""
        for caption_id, why in self.unanswered.give_up(unstable.STALL_SEC):
            log.warning("a finished caption went unanswered: %s", why.value)
            caption_log.info(delays.line("dropped", caption_id, why=why.value))
            self._speech_sent.pop((caption_id, "finished"), None)
            self._summary.failed(CaptionId(caption_id))
            self._notify(self._listener.caption_dropped, CaptionId(caption_id))

    # --- The caption log, and each update's times (core.listening.delays) ----

    def _numbered(self, decision: Decision) -> int | None:
        """A transcription request the send loop just took: its number in
        the caption timelines (perf.trace), sent in its header. None for a
        withdrawal."""
        if not isinstance(decision, TranscriptionRequest):
            return None
        return trace.tracer().sending(
            trace.speech_key(
                decision.caption_id,
                decision.kind.value,
                decision.section,
                decision.speech_end,
            ),
            decision.source.category.value,
            decision.speech_end - decision.speech_start,
            time.perf_counter(),
        )

    def _sending(
        self, decision: Decision, out: bytes | str, seq: int | None = None
    ) -> None:
        """Speech (or a withdrawal) is about to go: logged, and its times
        kept for its answer."""
        if not isinstance(decision, TranscriptionRequest):
            caption_log.info(delays.line("withdrawn", decision.caption_id, by="app"))
            return
        now = time.perf_counter()
        kind = decision.kind.value
        self._remember_sent(
            decision.caption_id,
            kind,
            decision.speech_start,
            decision.speech_end,
            now,
            seq,
        )
        caption_log.info(
            delays.line(
                "sent",
                decision.caption_id,
                kind=kind,
                section=decision.section,
                source=decision.source.category.value,
                mode=self._timeline_label,
                audio_s=f"{decision.speech_end - decision.speech_start:.2f}",
                bytes=len(out),
                joins=len(decision.replaces) or None,
                since_end_ms=delays.milliseconds(now - decision.speech_end),
            )
        )

    def _remember_sent(
        self,
        caption_id: str,
        kind: str,
        start: float,
        end: float,
        now: float,
        seq: int | None,
    ) -> None:
        self._speech_sent[(caption_id, kind)] = (
            start,
            end,
            now,
        )
        while len(self._speech_sent) > SPEECH_TIMES_KEPT:
            del self._speech_sent[next(iter(self._speech_sent))]
        if seq is not None:
            self._sent_by_seq[seq] = (start, end, now)
            self._latest_seq[(caption_id, kind)] = seq
            while len(self._latest_seq) > SPEECH_TIMES_KEPT:
                del self._latest_seq[next(iter(self._latest_seq))]
            while len(self._sent_by_seq) > SPEECH_TIMES_KEPT:
                del self._sent_by_seq[next(iter(self._sent_by_seq))]

    def _not_sent(self, decision: Decision, why: str, seq: int | None = None) -> None:
        trace.tracer().dropped(seq, f"not_sent:{why}")
        kind = (
            decision.kind.value if isinstance(decision, TranscriptionRequest) else None
        )
        caption_log.info(
            delays.line("dropped", decision.caption_id, kind=kind, why=why)
        )
        if kind == SpeechKind.FINISHED.value:  # never sent: it won't come
            self._notify(self._listener.caption_dropped, decision.caption_id)

    def _timed(
        self, update: CaptionUpdate, traced: protocol.UpdateTrace | None = None
    ) -> CaptionUpdate:
        """`update` with its speech's times, if this session sent that
        speech; its answer logged, and marked in the caption timelines
        with the server's `traced` times (perf.trace)."""
        now = time.perf_counter()
        live = update.kind is CaptionKind.LIVE
        key = (str(update.caption_id), "live" if live else "finished")
        sent = self._speech_sent.get(key) if live else self._speech_sent.pop(key, None)
        latest = self._latest_seq.get(key) if live else self._latest_seq.pop(key, None)
        seq = None
        if traced is not None and traced.seq in self._sent_by_seq:
            seq = traced.seq  # the very frame it answers, not the latest sent
            sent = self._sent_by_seq.pop(seq)
            trace.tracer().answered(
                seq,
                now,
                {
                    "waited": traced.waited_ms,
                    "queued": traced.queued,
                    "server": traced.server_ms,
                    **traced.stages_ms,
                },
                {n.seq: n.why for n in traced.unanswered},
            )
        elif traced is None and latest is not None and sent is not None:
            seq = latest  # an older server: the latest sent, as before
            server = None if update.processing_ms is None else update.processing_ms
            trace.tracer().answered(
                seq, now, None if server is None else {"processing": server}
            )
        times = None if sent is None else SpeechTimes(*sent, received=now, seq=seq)
        if not live:
            for caption_id in (update.caption_id, *update.replaces):
                self._speech_sent.pop((str(caption_id), "live"), None)
        caption_log.info(
            delays.line(
                "answered", update.caption_id, **delays.answered_fields(update, times)
            )
        )
        return update if times is None else replace(update, times=times)

    def _say_stalled(self, now_stalled: bool) -> None:
        if now_stalled != self._stalled:
            self._stalled = now_stalled
            if now_stalled:
                waiting = self.unanswered.waiting_since()
                now = time.monotonic()
                log.info(
                    "connection stalled: %d finished caption(s) unanswered, the"
                    " oldest for %.1fs; the server last heard %.1fs ago",
                    len(self.unanswered),
                    0.0 if waiting is None else now - waiting,
                    now - self._last_heard,
                )
            else:
                log.info("connection no longer stalled")
            self._notify(self._listener.connection_stalled, now_stalled)

    def _decode(self, data: str | bytes) -> protocol.Message | None:
        if isinstance(data, bytes):
            return None  # the server sends no binary frames
        try:
            return protocol.decode(data)
        except protocol.ProtocolError as error:
            log.warning("a message from the server was dropped: %s", error)
            return None

    def _status(self, status: Status) -> None:
        self._notify(self._listener.status_changed, status)

    def _notify[*A](self, call: Callable[[*A], None], *args: *A) -> None:
        """Calls the listener; its failure doesn't end the session."""
        try:
            call(*args)
        except Exception:  # noqa: BLE001 - listener callback boundary
            log.exception("the session's listener failed")
