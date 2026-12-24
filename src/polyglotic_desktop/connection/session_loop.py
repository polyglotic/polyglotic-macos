"""Reconnect loop, maintenance scheduling, and WebSocket lifecycle mixin."""

from __future__ import annotations

import asyncio
import contextlib
import ssl
import time
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import (
    ConnectionClosed,
    InvalidHandshake,
    InvalidProxy,
    InvalidURI,
)

from polyglotic_desktop.connection import protocol, tls
from polyglotic_desktop.connection.failures import (
    why_closed,
    why_not_opened,
    why_refused,
)
from polyglotic_desktop.connection.reconnect import (
    NO_CLOSE_FRAME,
    NORMAL,
    Ended,
    Refusal,
    RetryIn,
    Stop,
    StopReason,
)
from polyglotic_desktop.connection.session_types import (
    _NAMES,
    MAX_MESSAGE_BYTES,
    SessionState,
    Status,
    _close_code,
    _websocket_log,
    log,
)
from polyglotic_desktop.core.listening import maintenance as planned
from polyglotic_desktop.core.listening.maintenance import Maintenance
from polyglotic_desktop.core.listening.unreachable import Unreachable, after_restart
from polyglotic_desktop.core.shared.client import USER_AGENT
from polyglotic_desktop.ports.credentials import DeviceCredentials

if TYPE_CHECKING:
    from polyglotic_desktop.connection.session_types import _SessionFields as _LoopBase
else:
    _LoopBase = object


class SessionLoopMixin(_LoopBase):
    """Async session loop, backoff/reconnect, maintenance, and connection lifecycle."""

    if TYPE_CHECKING:

        def _status(self, status: Status) -> None: ...
        def _notify(self, call: Callable[..., Any], *args: object) -> None: ...
        async def _receive(self, websocket: ClientConnection) -> None: ...
        async def _send(self, websocket: ClientConnection) -> None: ...
        async def _ping(self, websocket: ClientConnection, every: float) -> None: ...
        async def _drain(
            self, websocket: ClientConnection, receive: asyncio.Task[Any]
        ) -> None: ...
        async def _watch(self) -> None: ...
        async def _settled(self) -> None: ...
        def _decode(self, data: str | bytes) -> protocol.Message | None: ...
        def _take_handed(self) -> list[bytes]: ...
        def _give_up_for_maintenance(self) -> None: ...
        def _say_stalled(self, now_stalled: bool) -> None: ...

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._main_task = asyncio.current_task()
        self._stop = asyncio.Event()
        self._wake = asyncio.Event()
        self._settings_changed = asyncio.Event()
        self._started.set()
        try:
            await self._keep_open()
        except asyncio.CancelledError:
            self._status(
                Status(
                    SessionState.STOPPED, stopped=self._stopped_for, close_code=NORMAL
                )
            )
        except Exception:  # noqa: BLE001 - top-level session boundary
            log.exception("the session failed")
            self._status(Status(SessionState.STOPPED, stopped=StopReason.CLOSED))

    async def _keep_open(self) -> None:
        while not self._stop.is_set():
            began = time.monotonic()
            try:
                credentials = self._credentials.load()
            except Exception as error:
                if self._purpose != "listen":
                    raise  # a sync session stops; the next one tries again
                await self._wait_after(
                    self._failed("reading the sign-in", began, error)
                )
                continue
            if credentials is None:
                self._status(
                    Status(SessionState.STOPPED, stopped=StopReason.SIGN_IN_NEEDED)
                )
                return
            self._status(Status(SessionState.CONNECTING))
            session = asyncio.create_task(self._one_session(credentials))
            stopping = asyncio.create_task(self._stop.wait())
            try:
                await asyncio.wait(
                    {session, stopping}, return_when=asyncio.FIRST_COMPLETED
                )
                if (
                    not session.done() and not self._listening
                ):  # stopped while connecting
                    session.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await session
                    break
                try:
                    ended = await session  # a listening session closes itself, normally
                except Exception as error:
                    if self._purpose != "listen" or self._stop.is_set():
                        raise
                    await self._wait_after(self._failed("the session", began, error))
                    continue
            finally:
                if not stopping.done():
                    stopping.cancel()
                if not session.done():
                    session.cancel()
            if ended.lasted > 0 or self._lost_at is None:
                self._lost_at = time.monotonic()  # away from now, till welcomed
            if self._stop.is_set():
                break
            if ended.new_hello:
                continue
            step = self._reconnects.after(ended)
            if self._purpose == "sync" and not isinstance(step, Stop):
                log.info("sync session ended (close %s)", ended.close_code)
                self._status(
                    Status(
                        SessionState.STOPPED,
                        stopped=StopReason.CLOSED,
                        close_code=ended.close_code,
                    )
                )
                return
            if isinstance(step, Stop):
                log.info(
                    "session stopped (close %s): %s", ended.close_code, step.reason
                )
                if step.reason is StopReason.SIGN_IN_NEEDED:
                    self._credentials.forget()
                self._status(
                    Status(
                        SessionState.STOPPED,
                        stopped=step.reason,
                        close_code=ended.close_code,
                    )
                )
                if not self._asks_again(step.reason):
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self._stop.wait(), self._timings.update_retry
                    )
                continue
            why = self._unreachable(ended)
            step = self._in_maintenance(why, ended, step)
            if why is Unreachable.MAINTENANCE:
                self._give_up_for_maintenance()
            log.info(
                "session ended (close %s, %s) after %.0fs; trying again in %.1fs",
                ended.close_code,
                why,
                ended.lasted,
                step.seconds,
            )
            self._status(
                Status(
                    SessionState.WAITING,
                    retry_in=step.seconds,
                    close_code=ended.close_code,
                    server_busy=isinstance(ended.refusal, protocol.ServerBusy)
                    and why is not Unreachable.MAINTENANCE,
                    unreachable=why,
                )
            )
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), step.seconds)
        self._status(
            Status(SessionState.STOPPED, stopped=self._stopped_for, close_code=NORMAL)
        )

    def _failed(self, what: str, began: float, error: Exception) -> float:
        """`what` failed in the app itself with `error`, `began` (monotonic)
        being when this attempt started: logged by the error's type and
        where (the log file's `ContentFreeLog` - never its text), and how
        long to wait before trying again (decision 0266)."""
        step = self._reconnects.after_failure(time.monotonic() - began)
        self._summary.session_failed()  # counted in its summary
        log.error(
            "%s failed (%d in a row); trying again in %.1fs",
            what,
            self._reconnects.failures,
            step.seconds,
            exc_info=error,
        )
        if self._lost_at is None:
            self._lost_at = time.monotonic()  # away from now, till welcomed
        return step.seconds

    async def _wait_after(self, seconds: float) -> None:
        """Waiting to try again after a failure: said, and over early if
        the session is stopped."""
        self._status(Status(SessionState.WAITING, retry_in=seconds))
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), seconds)

    def _unreachable(self, ended: Ended) -> Unreachable | None:
        """Why the server couldn't be reached, or ended the session - a
        restart said as one while the server comes back from it."""
        why = (
            ended.unreachable
            or why_refused(ended.refusal)
            or why_closed(ended.close_code, self._going_away_told)
        )
        self._going_away_told = False  # said of this session's end only
        now = time.monotonic()
        if why is Unreachable.RESTARTING:
            self._restarting_since = now
        if why is None:
            return None
        since = self._restarting_since
        why = after_restart(why, None if since is None else now - since)
        return planned.during_maintenance(why, self._maintenance, self._wall_clock())

    def _in_maintenance(
        self, why: Unreachable | None, ended: Ended, step: RetryIn
    ) -> RetryIn:
        """Waiting in a planned maintenance window the app holds: try again
        at most every 2 minutes, then at its end plus a random 0-60 s - not
        every few seconds, and not all apps in the same second. A
        refusal for the window already waits so (`Reconnects`)."""
        window = self._maintenance
        if why is not Unreachable.MAINTENANCE or window is None or ended.refusal:
            return step
        seconds = planned.wait(window, self._wall_clock(), self._reconnects.random())
        return step if seconds is None else RetryIn(seconds)

    def _told(self, window: protocol.MaintenanceWindow | None) -> Maintenance | None:
        """A window as the server wrote it, placed with the clock difference held."""
        if window is None:
            return None
        return planned.told(window.starts_at, window.ends_at, self._pc_ahead())

    def _pc_ahead(self) -> timedelta:
        held = self._maintenance
        return held.pc_ahead if held is not None else self._ahead

    def _hold_welcomes(self, welcome: protocol.Welcome) -> None:
        """`welcome` says the window that stands, or none - a server from
        before 2026-11-14 plans none, so a window held from a newer one is
        let go - and the server's time places it."""
        ahead = planned.pc_ahead_of(welcome.server_time, self._wall_clock())
        if ahead is not None:
            self._ahead = ahead
        window = welcome.maintenance
        self._hold(
            None
            if window is None
            else planned.told(window.starts_at, window.ends_at, self._ahead)
        )

    def _hold(self, window: Maintenance | None) -> None:
        if window == self._maintenance:
            return
        self._maintenance = window
        log.info(
            "planned maintenance: %s",
            "none"
            if window is None
            else f"{window.starts_at:%Y-%m-%d %H:%M}Z to {window.ends_at:%H:%M}Z",
        )
        self._notify(self._listener.maintenance_changed, window)

    @property
    def maintenance(self) -> Maintenance | None:
        return self._maintenance

    def _asks_again(self, reason: StopReason) -> bool:
        """A listening session refused for its version asks again later:
        the server may take it again (its minimum lowered), and there may
        be nothing to update to yet. So does one Plus ending stopped (4009):
        Plus bought or renewed on the site reaches the app only in a new
        session's `welcome.plan` - Help and Home promise captions "start
        again by themselves". Every other stop
        waits for the user."""
        return self._purpose == "listen" and reason in (
            StopReason.UPDATE_REQUIRED,
            StopReason.LIMIT_REACHED,
        )

    async def _one_session(self, credentials: DeviceCredentials) -> Ended:
        began = time.monotonic()
        try:
            secure = tls.context() if self._url.startswith("wss://") else None
            try:
                websocket = await self._connect(secure)
            except ssl.SSLCertVerificationError as error:
                # a certificate's dates: once more, everything else still
                # checked (connection.tls, decision 0104)
                failed = tls.on_dates(error)
                if failed is None:
                    raise
                secure = tls.context(failed)
                websocket = await self._connect(secure)
            self._clock_looks_wrong = tls.clock_looks_wrong(tls.let_for(secure))
            async with websocket:
                try:
                    return await self._open(websocket, credentials)
                except asyncio.CancelledError:
                    transport = getattr(websocket, "transport", None)
                    if transport is not None:
                        transport.abort()
                    raise
        except (
            OSError,
            TimeoutError,
            InvalidHandshake,
            InvalidURI,
            InvalidProxy,  # the PC's proxy setting: not one websockets can use
        ) as error:
            why = why_not_opened(error)
            # how long it took tells a reset at once from no answer at all
            log.info(
                "couldn't open a session after %.1fs: %s (%s)",
                time.monotonic() - began,
                type(error).__name__,
                why,
            )
            return Ended(None, unreachable=why)
        except ConnectionClosed as closed:
            return Ended(_close_code(closed))

    async def _connect(self, secure: ssl.SSLContext | None) -> ClientConnection:
        """The WebSocket, opened: over `wss://` with connection.tls's
        context `secure` - after a failure on dates, the one that checks the
        leaf's dates itself (decision 0104). `ws://` (a server on this PC)
        has none; websockets refuses `ssl=None` for `wss://`."""
        return await connect(
            self._url,
            open_timeout=self._timings.answer_within,
            close_timeout=self._timings.close_within,
            ping_interval=None,  # the app's own `ping` (protocol.md)
            compression=None,  # speech is Opus already
            max_size=MAX_MESSAGE_BYTES,
            logger=_websocket_log,
            # the app's own name, as every other request (core/shared/
            # client.py): websockets' default is "Python/3.x websockets/y"
            user_agent_header=USER_AGENT,
            ssl=secure,
        )

    async def _open(
        self, websocket: ClientConnection, credentials: DeviceCredentials
    ) -> Ended:
        self._live_translation = (
            self._purpose == "listen" and self._settings.live_translation
        )
        hello = protocol.Hello(
            live_translation=self._live_translation or None,
            app_version=self._app.app_version,
            install_id=credentials.install_id,
            channel=self._app.channel,
            os=self._app.os,
            purpose=self._purpose,
            auth=protocol.HelloAuth(device_token=credentials.device_token),
            resume=self._resume,
            time_zone=self._time_zone,
        )
        await websocket.send(protocol.encode(hello))
        try:
            answer = await asyncio.wait_for(
                websocket.recv(), self._timings.answer_within
            )
        except TimeoutError:
            log.warning("the server didn't answer hello")
            return Ended(None, unreachable=Unreachable.SERVER_ERROR)
        message = self._decode(answer)
        if isinstance(message, Refusal):
            log.info("the server refused the session: %s", message.type)
            if isinstance(message, protocol.LimitReached) and message.plan:
                self._notify(self._listener.plan_changed, message.plan)
            if isinstance(message, protocol.AllowanceExhausted):
                self._notify(self._listener.allowance_changed, message)
            if (
                isinstance(message, protocol.ServerBusy)
                and message.reason == "maintenance"
            ):  # the window's end, which may have moved since it was told
                self._hold(
                    planned.ends_at(
                        self._maintenance, message.until, self._wall_clock()
                    )
                )
            try:
                await asyncio.wait_for(websocket.recv(), self._timings.close_within)
            except ConnectionClosed as closed:
                return Ended(_close_code(closed), message)
            except TimeoutError:
                pass
            return Ended(websocket.close_code, message)
        if not isinstance(message, protocol.Welcome):
            log.warning("the server didn't answer hello with welcome")
            return Ended(None, unreachable=Unreachable.SERVER_ERROR)
        return await self._listen(websocket, message, credentials.install_id)

    async def _listen(
        self, websocket: ClientConnection, welcome: protocol.Welcome, install_id: str
    ) -> Ended:
        welcomed = time.monotonic()
        self._last_heard = welcomed
        self._progress.opened(welcomed)
        self._failures.captioned()
        self._listening = True
        self._restarting_since = None  # back: a restart's over
        self._going_away_told = False
        try:
            return await self._listen_until_closed(
                websocket, welcome, welcomed, install_id
            )
        finally:
            self._listening = False
            self._progress.closed(time.monotonic())
            if self._exchange is not None:
                self._exchange.closed()

    async def _listen_until_closed(
        self,
        websocket: ClientConnection,
        welcome: protocol.Welcome,
        welcomed: float,
        install_id: str,
    ) -> Ended:
        self._closed_with = None
        self._terminal = None
        self._limits = welcome.limits
        self._welcomes += 1
        if self._welcomes > 1:
            self._summary.reconnected()
            log.info(
                "session resumed: %s, %.1fs after the last one ended",
                "yes" if welcome.resumed else "no",
                0.0 if self._lost_at is None else time.monotonic() - self._lost_at,
            )
        self._lost_at = None
        if self._purpose == "listen":
            self._resume = welcome.session_id
        if self._exchange is not None:
            self._first = self._exchange.opened(
                install_id, welcome.limits, welcome.learning_epoch, welcome.account_id
            )
        self._take_handed()  # sent below, with what this session kept
        self._again = self.unanswered.to_send_again()
        if self._again:
            log.info(
                "sending %d unanswered finished caption(s) again", len(self._again)
            )
        log.info(
            "%s session open (protocol %d)", _NAMES[self._purpose], welcome.protocol
        )
        self._status(
            Status(
                SessionState.LISTENING,
                session_id=welcome.session_id,
                channel=welcome.channel,
                account_id=welcome.account_id,
                cohort=welcome.cohort,
                tier=welcome.plan.tier if welcome.plan is not None else None,
                source_fields=welcome.source_fields,
                clock_looks_wrong=self._clock_looks_wrong,
            )
        )
        if welcome.plan is not None:
            self._notify(self._listener.plan_changed, welcome.plan)
        self._hold_welcomes(welcome)
        if self._purpose == "listen":
            self._notify(self._listener.pace_changed, welcome.live_interval_min)
            self._settings_changed.set()  # a new session starts with `settings`
        self._wake.set()  # and sends whatever waited while it was away
        every = self._timings.ping_every or float(welcome.limits.ping_seconds)
        tasks = {
            asyncio.create_task(self._receive(websocket), name="receive"),
            asyncio.create_task(self._send(websocket), name="send"),
            asyncio.create_task(self._ping(websocket, every), name="ping"),
            asyncio.create_task(self._watch(), name="watch"),
            asyncio.create_task(self._stop.wait(), name="stop"),
        }
        if self._purpose == "sync":
            tasks.add(asyncio.create_task(self._settled(), name="settled"))
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        (receive,) = [t for t in tasks if t.get_name() == "receive"]
        draining = (
            self._purpose == "listen"
            and self._stop.is_set()
            and self._closed_with is None
            and not receive.done()
        )
        for task in pending:
            if not (draining and task is receive):
                task.cancel()
        await asyncio.gather(
            *(t for t in pending if t is not receive or not draining),
            return_exceptions=True,
        )
        if draining:
            await self._drain(websocket, receive)
            receive.cancel()
            await asyncio.gather(receive, return_exceptions=True)
        for task in done:
            failure = None if task.cancelled() else task.exception()
            if failure is not None:
                raise failure
        lasted = time.monotonic() - welcomed
        if self._terminal is not None:
            return Ended(self._closed_with, self._terminal, lasted)
        if self._stop.is_set() or any(t.get_name() == "settled" for t in done):
            await self._close_websocket(websocket)
            return Ended(NORMAL, lasted=lasted)
        if (
            self._closed_with is None
            and self._purpose == "listen"
            and self._live_translation != self._settings.live_translation
        ):
            # A hello capability changed. Resume immediately with the new
            # choice. Unanswered finished speech is retained across the close.
            await self._close_websocket(websocket)
            return Ended(NORMAL, lasted=lasted, new_hello=True)
        if self._closed_with is None:  # local recovery, through the ordinary retry path
            with contextlib.suppress(Exception):
                await self._close_websocket(websocket)
            return Ended(NO_CLOSE_FRAME, lasted=lasted)
        return Ended(self._closed_with, lasted=lasted)

    def _close_within(self) -> float:
        if self._stop_deadline is None:
            return self._timings.close_within
        return max(
            0.0,
            min(self._timings.close_within, self._stop_deadline - time.monotonic()),
        )

    async def _close_websocket(self, websocket: ClientConnection) -> None:
        close_wait = self._close_within()
        if close_wait <= 0:
            transport = getattr(websocket, "transport", None)
            if transport is not None:
                transport.abort()
            return
        try:
            await asyncio.wait_for(websocket.close(NORMAL), close_wait)
        except (TimeoutError, OSError, ConnectionClosed):
            transport = getattr(websocket, "transport", None)
            if transport is not None:
                transport.abort()
