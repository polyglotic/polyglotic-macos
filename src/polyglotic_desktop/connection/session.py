"""A session with the server: one WebSocket while the user listens, or a short sync session.

protocol.md, step by step. Opens `wss://<server>/v1/session` and says
`hello` with the device token and the session's purpose. A **listening
session**, on `welcome`, sends the user's `settings` and follows the pace
hint it carries. Then, until stopped:
- **speech out:** each decision the speech pipeline has waiting (latest
  wins there, so nothing piles up while the network is slow), as a binary
  speech frame or a `withdraw` message;
- **captions in:** each `caption_update`, as core's `CaptionUpdate`, to
  the listener - and `minutes`, `pace` and `notice` likewise; a finished
  caption that failed on the server (`processing_failed`) is told too, and
  so is a stalled connection - finished speech unanswered, or the server
  silent, for too long (core.listening.unstable) - and its end. Every
  finished caption that won't come - failed or refused on the server,
  given up, or never sent - is told by its id (`caption_dropped`), so the
  app ends its live caption: it stayed provisional for good;
- **keepalive:** `ping` every `limits.ping_seconds` (25); 60 seconds
  without any message from the server is a dead connection, closed and
  opened again;
- **reconnecting:** whenever a session ends, `Reconnects` says whether to
  back off and try again, or stop until the user acts (a new invite code,
  an update). A token the server refuses is forgotten. Waiting, the
  status says why the server couldn't be reached or ended the session,
  when that's known (`connection.failures`). A
  listening session that fails in the app itself - an exception nobody
  foresaw, in the session or in reading the credentials - is logged by
  the exception's type and where (never its text) and tries again after
  `Reconnects.after_failure`'s wait: it stopped for good until the
  learner changed sources (decision 0266);
- **learning data, consent, usage and exposures:** what the
  `DataExchange` has waiting goes out on every session, and its answers
  (`received`, `learning_state`, `learning_deleted`) go back to it.

A listening session keeps a content-free `SessionSummary` across its
reconnects (speech sent, captions back, errors, reconnects, and lookups
and saves while it's open - `learned`; what is captured - `captured` -
and what the learner did - `did`, and "Original only" from its settings); `ended()`
gives it once the session has
stopped.

A **sync session** (`purpose="sync"`, no speech) sends what the exchange
has waiting and syncs learning, then closes normally once everything is
answered - or after `Timings.sync_within`. It never reconnects by itself:
`connection.client` opens another when something waits again.

**Resuming** (server decision 0040): a reconnect's `hello` names the
listening session it had (`resume`, the last `welcome.session_id`), and
the server carries that session's captions on - their translation's
context, a caption's earlier live sections - if it lost it less than two
minutes ago; `welcome.resumed` says whether it did. Either way the new
session starts with `settings` and the unanswered speech.

Speech that waits while the connection is down stays in the pipeline and
goes out when it's back (up to two minutes of it: `core.listening.pending`).
Finished speech the server hasn't answered when a
connection drops - even a frame being sent at that moment - is kept in
memory (`UnansweredSpeech`) and sent again first on the next session.
An `error` naming a caption whose finished speech is unanswered answers
it if it says it refused finished speech (`kind`, from a server since
2026-11-11) or can only be about finished speech
(`FINISHED_SPEECH_ONLY`); otherwise it may be one of the caption's live
updates, refused. Finished speech that won't be answered -
speech sent after it has been, or it's too old to show - is given up and
counted dropped, so it doesn't hold the stall up.


**Stopping drains:** finished speech still waiting in the pipeline (or to
be sent again) goes out, and its answers are awaited for up to
`Timings.drain_within`, before the session closes - so the last thing said
before the user stops is still captioned. Live updates
still waiting are dropped. Stopped while the connection is down, the
speech waiting is dropped with the session (memory only) - unless a newer
listening session takes it on: once stopped, a session `hand_over`s the
finished speech it never had answered, and the next one `take_on`s it
and sends it again first (when what's captured
changes, the server closes the old session as the new one's `hello`
arrives, and the old one's wait ended at once).

Runs on asyncio in a thread of its own (decision 0012), so the Qt thread
and the capture threads never wait on the network: they call `start`,
`stop`, `speech_ready` and `change_settings`, which return at once. The
listener is called on the session's thread - `main` passes what the UI
needs over to the Qt thread.

Logs states, close and error codes, and aggregate listening counts.
Never logs caption text, audio, settings or the token.
"""

import asyncio
import contextlib
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from polyglotic_desktop.connection import listening, protocol
from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.connection.exchange import DataExchange
from polyglotic_desktop.connection.reconnect import Reconnects, Refusal, StopReason
from polyglotic_desktop.connection.session_loop import SessionLoopMixin
from polyglotic_desktop.connection.session_types import (
    FINISHED_SPEECH_ONLY,
    MAX_MESSAGE_BYTES,
    SPEECH_TIMES_KEPT,
    SessionListener,
    SessionState,
    SpeechSource,
    Status,
    Timings,
    _no_speech,
    caption_log,
    log,
    session_url,
)
from polyglotic_desktop.connection.session_wire import SessionWireMixin
from polyglotic_desktop.connection.speech_watch import CaptureMonitor, SpeechWatch
from polyglotic_desktop.connection.unanswered import Handed, UnansweredSpeech
from polyglotic_desktop.core.listening.failing import FailingCaptions
from polyglotic_desktop.core.listening.held_back import HeldBack
from polyglotic_desktop.core.listening.maintenance import Maintenance
from polyglotic_desktop.core.listening.pace import WordCount, spaced_word_count
from polyglotic_desktop.core.listening.recheck import RecheckRequest
from polyglotic_desktop.core.listening.settings import ListeningSettings
from polyglotic_desktop.core.listening.sources import Capture
from polyglotic_desktop.core.listening.summary import (
    ListeningSessionEnded,
    SessionAction,
    SessionSummary,
)
from polyglotic_desktop.core.listening.timing import (
    LIVE_UPDATE_INTERVAL_SEC,
)
from polyglotic_desktop.core.shared import LearningEvent, WordLookedUp, WordSaved
from polyglotic_desktop.perf import trace
from polyglotic_desktop.perf.trace_summary import SessionTimelines
from polyglotic_desktop.ports.credentials import CredentialStore

__all__ = [
    "FINISHED_SPEECH_ONLY",
    "MAX_MESSAGE_BYTES",
    "SPEECH_TIMES_KEPT",
    "ListeningSession",
    "SessionListener",
    "SessionState",
    "SpeechSource",
    "Status",
    "Timings",
    "caption_log",
    "log",
    "session_url",
]


class ListeningSession(SessionLoopMixin, SessionWireMixin):
    """One session with the server: a listening session, kept open until
    stopped, or (`purpose="sync"`) a sync session, closed once done."""

    def __init__(
        self,
        server: str,
        credentials: CredentialStore,
        app: AppInfo,
        settings: ListeningSettings,
        take_speech: SpeechSource,
        listener: SessionListener,
        *,
        timings: Timings | None = None,
        reconnects: Reconnects | None = None,
        exchange: DataExchange | None = None,
        purpose: protocol.Purpose = "listen",
        live_interval: float | None = LIVE_UPDATE_INTERVAL_SEC,
        timeline_label: str | None = None,
        capture: Capture | None = None,
        maintenance: Maintenance | None = None,
        wall_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        capture_restarts: Callable[[], int] | None = None,
        pipeline: CaptureMonitor | None = None,
        time_zone: str | None = None,
        count_words: WordCount = spaced_word_count,
    ) -> None:
        """`live_interval` is the live-update interval followed (None:
        none). `timeline_label` is the optional published timing label for
        detailed telemetry. `capture` is what is captured as it starts (None:
        not known yet), for the session's summary; so is `capture_restarts`,
        the captures' restarts since it
        was last called (the speech pipeline's `take_restarts`). `maintenance`: the
        planned maintenance window the app
        holds as it starts (kept between starts);
        `wall_clock`: this PC's time, which the window is placed against."""
        self._url = session_url(server)
        self._clock_looks_wrong = False
        """The last session's leaf let through with this PC's time outside
        its dates (connection.tls)."""
        self._exchange = exchange
        self._purpose: protocol.Purpose = purpose
        self._live_translation = False
        self._time_zone = time_zone
        self._capture_restarts = capture_restarts
        self.unanswered = UnansweredSpeech()
        """Finished speech sent and not yet answered, across reconnects."""
        self._handed: list[Handed] = []
        """Finished speech a session before this one never had answered,
        handed over from another thread (`take_on`): the session's own
        thread takes it into `unanswered` and sends it."""
        self._handed_lock = threading.Lock()
        self._held_back = HeldBack()
        self._summary = SessionSummary(
            live_interval,
            settings.targets[0] if settings.targets else None,
            capture,
            time.perf_counter(),
            count_words=count_words,
        )
        if settings.original_only:
            self._summary.did(SessionAction.ORIGINAL_ONLY)
        self._welcomes = 0
        self._lost_at: float | None = None
        """When the last session open ended (time.monotonic), until the
        next `welcome`: the log says how long the learner was without
        captions."""
        self._resume: str | None = None
        """The listening session to resume on the next connection."""
        self._again: list[bytes] = []
        self._rechecks: list[tuple[float, bytes]] = []  # when asked, the frame
        self._first: list[str] = []
        if purpose == "sync":
            take_speech = _no_speech
        self._credentials = credentials
        self._app = app
        self._settings = settings
        self._take_speech = take_speech
        self._listener = listener
        self._timings = timings or Timings()
        self._reconnects = reconnects or Reconnects()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main_task: asyncio.Task[None] | None = None
        self._stop_deadline: float | None = None
        self._started = threading.Event()
        self._last_heard = 0.0
        self._progress = SpeechWatch(
            pipeline if isinstance(pipeline, CaptureMonitor) else None,
            self._timings.diagnostics_every,
        )
        self._failures = FailingCaptions()
        self._stalled = False  # as last told (`connection_stalled`)
        self._listening = False
        self._closed_with: int | None = None
        self._terminal: Refusal | None = None
        self._limits = protocol.Limits()
        self._stopped_for = StopReason.CLOSED  # what `stop` was asked for
        self._timeline_label = timeline_label
        self._live_interval = live_interval
        # the session's caption timelines, summarised for its usage
        # statistics (perf.trace)
        self._timelines = SessionTimelines(trace.tracer())
        self._speech_sent: dict[tuple[str, str], tuple[float, float, float]] = {}
        # each numbered frame's speech times and when it went (perf.trace):
        # its answer names it, so a live update's round trip is its own
        self._sent_by_seq: dict[int, tuple[float, float, float]] = {}
        # each caption's latest numbered frame of each kind: what an answer
        # from a server that doesn't echo the number (before its decision
        # 0104) is taken to answer, as the caption log always took it
        self._latest_seq: dict[tuple[str, str], int] = {}
        """Speech sent and not yet answered, by caption and kind: its start
        and end and when it went, for its answer's times (the latest live
        update's; `SPEECH_TIMES_KEPT` at most)."""
        self._restarting_since: float | None = None
        """When the server last said it's restarting (close 1001), until a
        session opens again (core.listening.unreachable.after_restart)."""
        self._going_away_told = False
        """This session's server announced its close 1001 (a `notice` in
        `failures.ANNOUNCED_GOING_AWAY`): only then is it a restart."""
        self._maintenance = maintenance
        """The planned maintenance window held: what the last `welcome`,
        `maintenance` message or refusal for it said."""
        self._wall_clock = wall_clock
        self._ahead = maintenance.pc_ahead if maintenance else timedelta(0)
        """How far this PC's clock is ahead of the server's: from the last
        `welcome.server_time`, else the window held."""

    # --- From any thread ----------------------------------------------------

    def start(self) -> None:
        """Opens the session on a thread of its own."""
        if self._thread is not None:
            raise RuntimeError("the session has already started")
        if self._purpose == "listen":
            self._timelines.start()
        self._thread = threading.Thread(
            target=asyncio.run, args=(self._main(),), name="session", daemon=True
        )
        self._thread.start()
        self._started.wait()

    def stop(
        self,
        timeout: float | None = None,
        reason: StopReason = StopReason.CLOSED,
        *,
        cancel_on_timeout: bool = True,
    ) -> None:
        """Closes the session (normally) once finished speech still
        waiting has gone out and been answered, or `drain_within` has
        passed; waits for its thread (by default as long as that and the
        closing handshake can take). When `timeout` is given and
        `cancel_on_timeout` is true, caps both the drain/close wait inside
        the loop and `thread.join()`. Its last status says it stopped for
        `reason` - `SIGN_IN_NEEDED` when the user signed out, so Home asks
        them to sign in rather than saying it stopped."""
        bounded = timeout is not None and cancel_on_timeout
        if timeout is not None:
            if bounded:
                deadline = time.monotonic() + max(0.0, timeout)
                self._stop_deadline = (
                    deadline
                    if self._stop_deadline is None
                    else min(self._stop_deadline, deadline)
                )
                join_timeout = max(0.0, self._stop_deadline - time.monotonic())
            else:
                join_timeout = max(0.0, timeout)
        else:
            timings = self._timings
            join_timeout = timings.drain_within + timings.close_within + 1.0
        self._stopped_for = reason
        self._call(lambda: self._stop.set())
        if self._thread is not None:
            self._thread.join(join_timeout)
            if bounded and self._thread.is_alive():
                task = self._main_task
                if task is not None:

                    def cancel_main() -> None:
                        task.cancel()

                    self._call(cancel_main)

    def speech_ready(self) -> None:
        """Something new waits in the speech source (called by the speech
        pipeline, on a capture thread)."""
        self.wake()

    def wake(self) -> None:
        self._call(lambda: self._wake.set())

    def recheck(self, request: RecheckRequest) -> bool:
        """Queue a finished line for rechecking (server decision 0031).
        The listener receives the answer via `rechecked`. Return False for
        a sync session, a missing or closed loop or an oversized frame.
        On reconnect, drop requests that have reached `ANSWER_WITHIN_SEC`."""
        if self._purpose != "listen":
            return False
        frame = listening.recheck_frame(request)
        if len(frame) > self._limits.speech_frame_bytes:
            return False
        loop = self._loop
        if loop is None or loop.is_closed():
            return False

        def queue() -> None:
            self._rechecks.append((time.monotonic(), frame))
            self._wake.set()

        self._call(queue)
        return True

    def take_on(self, handed: list[Handed]) -> None:
        """Finished speech the listening session before this one sent and
        never had answered (its `hand_over`): sent again first - as soon
        as this session is open, or now if it is - and waited for as this
        session's own."""
        if not handed:
            return
        with self._handed_lock:
            self._handed.extend(handed)
        self.wake()

    def hand_over(self) -> list[Handed]:
        """Once stopped - its thread over - the finished speech it sent, or
        took on, that was never answered, oldest first: for the next
        listening session to send (`take_on`). Empty while its thread
        runs on."""
        if self._thread is not None and self._thread.is_alive():
            return []
        with self._handed_lock:
            waiting, self._handed = self._handed, []
        return waiting + self.unanswered.hand_over()

    def change_settings(self, settings: ListeningSettings) -> None:
        def change() -> None:
            self._settings = settings
            if settings.original_only:
                self._summary.did(SessionAction.ORIGINAL_ONLY)
            self._settings_changed.set()
            self._wake.set()

        loop = self._loop
        if loop is None or loop.is_closed():
            # not started yet (or over): no thread reads them, so the first
            # session's `settings` carries these
            self._settings = settings
            if settings.original_only:
                self._summary.did(SessionAction.ORIGINAL_ONLY)
            return
        self._call(change)

    def learned(self, event: LearningEvent) -> None:
        """One of Learning's events while the session is open: a lookup or
        a save is counted in its summary (on the session's thread, which
        owns the summary)."""
        if isinstance(event, WordLookedUp):
            self._call(self._summary.looked_up)
        elif isinstance(event, WordSaved):
            self._call(self._summary.saved)

    def captured(self, capture: Capture) -> None:
        at = time.perf_counter()
        self._call(lambda: self._summary.captured(capture, at))

    def did(self, action: SessionAction) -> None:
        self._call(lambda: self._summary.did(action))

    def songs(self, on: bool) -> None:
        at = time.perf_counter()
        self._call(lambda: self._summary.songs(on, at))

    def ended(self) -> ListeningSessionEnded | None:
        """The session's summary, once it has stopped (None for a sync
        session or while its thread is still alive)."""
        if self._purpose != "listen" or (
            self._thread is not None and self._thread.is_alive()
        ):
            return None
        left = self._held_back.left_to_log()
        if left is not None:
            self._log_held_back(left.waited, left.refused)
        self._timelines.stop()
        restarts = self._capture_restarts
        exchange = self._exchange
        return self._summary.ended(
            time.perf_counter(),
            capture_restarts=restarts() if restarts is not None else 0,
            unreadable_dropped=exchange.take_unreadable() if exchange else 0,
        )

    def timelines(self) -> dict[str, protocol.UsageValue] | None:
        """Where the session's caption time went, as the tracking plan's
        `caption_timeline_summarised` - once it has stopped (`ended`); None
        for a sync session, while its thread is still alive, or one that
        sent nothing and had no sound go unheard (a session that heard no
        speech at all in sound that went on is the one to see)."""
        if self._purpose != "listen" or (
            self._thread is not None and self._thread.is_alive()
        ):
            return None
        summary = self._timelines.summary
        if not (summary.updates or summary.unheard.stretches):
            return None
        return listening.timeline_summarised(
            self._timelines, self._timeline_label, self._live_interval
        )

    def _call(self, action: Callable[[], None]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        with contextlib.suppress(RuntimeError):  # closed meanwhile
            loop.call_soon_threadsafe(action)
