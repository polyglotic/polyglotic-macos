"""Shared types, constants, loggers, and helpers for listening sessions."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from websockets.exceptions import ConnectionClosed

from polyglotic_desktop.connection import protocol
from polyglotic_desktop.connection.addresses import SECURE, server_address
from polyglotic_desktop.connection.reconnect import NO_CLOSE_FRAME, StopReason
from polyglotic_desktop.core.listening import delays
from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.maintenance import Maintenance
from polyglotic_desktop.core.listening.recheck import RecheckResult
from polyglotic_desktop.core.listening.timing import CaptionId, Decision
from polyglotic_desktop.core.listening.unreachable import Unreachable

log = logging.getLogger("polyglotic_desktop.connection.session")
caption_log = logging.getLogger(delays.CAPTION_LOG)
SPEECH_TIMES_KEPT = 256
"""How many sent frames' times wait for an answer at most: live updates
that latest wins dropped are never answered, and mustn't pile up."""

_websocket_log = logging.getLogger("polyglotic_desktop.connection.session.websocket")
# websockets logs every frame at DEBUG - hello's token, caption text. Its
# logger here never goes below INFO, whatever the app's logging is set to.
_websocket_log.setLevel(logging.INFO)

SpeechSource = Callable[[], tuple[Decision, bytes | None] | None]
"""Where speech waits to be sent: returns the next decision with its Ogg
Opus audio, or None (the speech pipeline's `take`)."""

MAX_MESSAGE_BYTES = 1 << 20  # the largest message accepted from the server
_NAMES = {"listen": "listening", "sync": "sync"}

FINISHED_SPEECH_ONLY = frozenset({"processing_failed"})
"""The `error` codes naming a caption that the server sends only for its
finished speech (protocol.md). The others that name one -
`settings_missing`, `codec_not_supported`, `speech_header_not_valid`,
`speech_not_decodable`, `speech_limit_reached` - and any code this app
doesn't know may be about a live update instead."""


class SessionState(StrEnum):
    CONNECTING = "connecting"
    LISTENING = "listening"
    WAITING = "waiting"  # to reconnect
    STOPPED = "stopped"


@dataclass(frozen=True, slots=True)
class Status:
    """Where the session is. `retry_in`: seconds until the next attempt
    (waiting). `stopped`: why it stopped. `close_code`: how the last
    connection ended. `session_id`: the server's id (listening).
    `channel`: the update channel the server says to follow (listening,
    from `welcome`; any string - the updater ignores channels it doesn't
    know). `account_id`: the account signed in, from `welcome` (None from
    a server before 2026-11-05), for the user to quote. `server_busy`:
    waiting because the server is full (it refused `hello` with
    `server_busy`), not because of the learner's connection. `tier`:
    the tier a listening session holds until it ends - its `welcome`'s
    plan's (None: the server didn't say). A plan that lowers it mid-session
    is shown at once, but the session keeps it (protocol.md, `plan`).
    `unreachable`: waiting, why the server couldn't be reached or ended
    the session, if that's known (connection.failures).
    `source_fields`: listening, the optional fields of a speech header's
    `source` the server uses, from `welcome` (none from a server before
    2026-11-09); None when not listening. `cohort`: the
    account's test group, from `welcome` (alpha testers get "Report a
    problem" with everything attached)."""

    state: SessionState
    retry_in: float | None = None
    stopped: StopReason | None = None
    close_code: int | None = None
    session_id: str | None = None
    channel: str | None = None
    account_id: str | None = None
    server_busy: bool = False
    tier: str | None = None
    unreachable: Unreachable | None = None
    source_fields: tuple[str, ...] | None = None
    cohort: str | None = None
    clock_looks_wrong: bool = False
    """Listening, but let through only once the leaf's dates were checked
    against when the app was built, with this PC's time outside them: its
    date or time looks wrong (connection.tls, decision 0104)."""


class SessionListener(Protocol):
    """What the session tells the rest of the app, on the session's thread."""

    def status_changed(self, status: Status) -> None: ...

    def caption_updated(self, update: CaptionUpdate) -> None:
        return None

    def pace_changed(self, live_interval_min: float | None) -> None:
        """The server's pace hint (None: none); the timing rules follow it."""
        return

    def minutes_changed(self, used: float, left: float | None) -> None:
        return None

    def allowance_changed(
        self, allowance: protocol.AllowanceUpdate | protocol.AllowanceExhausted
    ) -> None:
        return None

    def notice(self, code: str) -> None:
        """Something to show, by protocol.md's code; unknown codes may come."""
        return

    def connection_stalled(self, stalled: bool) -> None:
        """The connection is stalled (True) - finished speech unanswered, or
        the server silent, for too long - or answers flow again (False)
        (core.listening.unstable.stalled)."""
        return

    def caption_failed(self) -> None:
        """A finished caption failed on the server (`error`
        `processing_failed`): it is counted dropped; several in a row mean
        captions are failing there (core.listening.failing)."""
        return

    def caption_dropped(self, caption_id: CaptionId) -> None:
        """A caption's finished caption won't come: it failed or was refused
        on the server, was given up, or was never sent. Its live caption, if
        shown, is to end with what it shows."""
        return

    def rechecked(self, result: RecheckResult) -> None:
        """The server's version of the rechecked line or why it has none."""
        return

    def plan_changed(self, plan: protocol.PlanState) -> None:
        """The account's plan, as the server states it: in `welcome`, then
        again whenever it changes."""
        ...

    def maintenance_changed(self, window: Maintenance | None) -> None:
        """The planned maintenance window the app holds changed - told in
        `welcome`, a `maintenance` message or a refusal for it - or there's
        none now (core.listening.maintenance)."""
        ...


@dataclass(frozen=True, slots=True)
class Timings:
    """protocol.md's numbers; tests shorten them."""

    dead_after: float = 60.0  # no message from the server for this long
    answer_within: float = 10.0  # connecting, and the answer to `hello`
    close_within: float = 2.0  # waiting for a closing handshake
    ping_every: float | None = None  # None: as `welcome.limits` says
    sync_within: float = 30.0  # a sync session closes after this, answered or not
    drain_within: float = 3.0  # stopping: wait this long for the last answers
    update_retry: float = 300.0
    """Update required, or Plus ended (4009): a listening session asks
    again this often, so the app listens again by itself once the server
    takes its version again - each refusal sends it to
    the updater again - or once the account has Plus again: nothing else
    is open to bring the new plan."""
    speech_idle_after: float = 90.0
    """Positive seconds of unpaused detected speech without a send. Allow many
    normal segments before restarting capture, then as much again to reconnect."""
    diagnostics_every: float = 60.0
    """Positive listening seconds per log entry. One minute locates gaps cheaply."""


def session_url(server: str) -> str:
    """The session's address from the server's: `https://host` ->
    `wss://host/v1/session`; `http://127.0.0.1:8080` -> `ws://...`. Plain
    `ws://` only to this PC (connection/addresses.py): the token is in `hello`."""
    scheme, _, rest = server_address(server).partition("://")
    websocket = "wss" if scheme in SECURE else "ws"
    return f"{websocket}://{rest}/v1/session"


def _close_code(closed: ConnectionClosed) -> int:
    return closed.rcvd.code if closed.rcvd is not None else NO_CLOSE_FRAME


def _no_speech() -> tuple[Decision, bytes | None] | None:
    return None


if TYPE_CHECKING:
    import asyncio
    import threading
    from datetime import datetime, timedelta

    from polyglotic_desktop.connection.app import AppInfo
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.connection.reconnect import Reconnects, Refusal
    from polyglotic_desktop.connection.speech_watch import SpeechWatch
    from polyglotic_desktop.connection.unanswered import Handed, UnansweredSpeech
    from polyglotic_desktop.core.listening.failing import FailingCaptions
    from polyglotic_desktop.core.listening.held_back import HeldBack
    from polyglotic_desktop.core.listening.settings import ListeningSettings
    from polyglotic_desktop.core.listening.summary import SessionSummary
    from polyglotic_desktop.perf.trace_summary import SessionTimelines
    from polyglotic_desktop.ports.credentials import CredentialStore

    class _SessionFields:
        """Shared attribute typing stub for ListeningSession mixins."""

        _url: str
        _clock_looks_wrong: bool
        _exchange: DataExchange | None
        _purpose: protocol.Purpose
        _live_translation: bool
        _time_zone: str | None
        _capture_restarts: Callable[[], int] | None
        _handed: list[Handed]
        _handed_lock: threading.Lock
        _held_back: HeldBack
        _summary: SessionSummary
        _welcomes: int
        _lost_at: float | None
        _resume: str | None
        _again: list[bytes]
        _rechecks: list[tuple[float, bytes]]
        _first: list[str]
        _credentials: CredentialStore
        _app: AppInfo
        _settings: ListeningSettings
        _take_speech: SpeechSource
        _listener: SessionListener
        _timings: Timings
        _reconnects: Reconnects
        _thread: threading.Thread | None
        _loop: asyncio.AbstractEventLoop | None
        _main_task: asyncio.Task[None] | None
        _stop_deadline: float | None
        _started: threading.Event
        _last_heard: float
        _progress: SpeechWatch
        _failures: FailingCaptions
        _stalled: bool
        _listening: bool
        _closed_with: int | None
        _terminal: Refusal | None
        _limits: protocol.Limits
        _stopped_for: StopReason
        _timeline_label: str | None
        _live_interval: float | None
        _timelines: SessionTimelines
        _speech_sent: dict[tuple[str, str], tuple[float, float, float]]
        _sent_by_seq: dict[int, tuple[float, float, float]]
        _latest_seq: dict[tuple[str, str], int]
        _restarting_since: float | None
        _going_away_told: bool
        _maintenance: Maintenance | None
        _wall_clock: Callable[[], datetime]
        _ahead: timedelta
        _stop: asyncio.Event
        _settings_changed: asyncio.Event
        _wake: asyncio.Event
        unanswered: UnansweredSpeech
