"""Deliver listening session events and continuation refreshes to the Qt interface."""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject, Qt, Signal, Slot

from polyglotic_desktop.core.listening.captions import CaptionKind, CaptionUpdate
from polyglotic_desktop.core.listening.maintenance import Maintenance
from polyglotic_desktop.core.listening.recheck import (
    ANSWER_WITHIN_SEC,
    RecheckOutcome,
    RecheckRequest,
    RecheckResult,
)
from polyglotic_desktop.core.listening.settings import ListeningSettings
from polyglotic_desktop.core.listening.sources import DICTATION, Source, SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.listening.unreachable import Unreachable
from polyglotic_desktop.dialog_widgets import single_shot_weak
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.captions import CaptionFeed
from polyglotic_desktop.ui_next.account_page import AccountPage as NextAccountPage
from polyglotic_desktop.ui_next.views.plan import PlanShown, plan_line

if TYPE_CHECKING:
    from polyglotic_desktop.connection import protocol
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.session import Status
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.startup_updates import BackgroundUpdates

log = logging.getLogger("polyglotic_desktop.main")


class _MandarinScript(Protocol):
    def caption(self, update: CaptionUpdate) -> CaptionUpdate: ...


def in_maintenance(status: Status) -> bool:
    """Discard pending speech during planned maintenance."""
    from polyglotic_desktop.connection.session import SessionState

    return (
        status.state is SessionState.WAITING
        and status.unreachable is Unreachable.MAINTENANCE
    )


def connection_state(
    status: Status, shown: ConnectionState | None = None
) -> tuple[ConnectionState, float | None]:
    """Keep the current retry notice visible during each connection attempt,
    including checks for a required update or renewed Plus access."""
    from polyglotic_desktop.connection.reconnect import StopReason
    from polyglotic_desktop.connection.session import SessionState

    if status.state is SessionState.CONNECTING and shown in (
        ConnectionState.WAITING,
        ConnectionState.SERVER_BUSY,
        ConnectionState.UPDATE_NEEDED,
        ConnectionState.PLUS_ENDED,
        ConnectionState.ALLOWANCE_EXHAUSTED,
        ConnectionState.CROSS_BORDER_CONSENT_REQUIRED,
    ):
        return shown, None
    if status.state is SessionState.STOPPED:
        return {
            StopReason.SIGN_IN_NEEDED: ConnectionState.SIGN_IN_NEEDED,
            StopReason.UPDATE_REQUIRED: ConnectionState.UPDATE_NEEDED,
            StopReason.LISTENING_MOVED: ConnectionState.MOVED,
            StopReason.LIMIT_REACHED: ConnectionState.PLUS_ENDED,  # Close code 4009
            StopReason.ALLOWANCE_EXHAUSTED: ConnectionState.ALLOWANCE_EXHAUSTED,
            StopReason.REGISTRATION_REQUIRED: ConnectionState.SIGN_IN_NEEDED,
            StopReason.CROSS_BORDER_CONSENT_REQUIRED: ConnectionState.CROSS_BORDER_CONSENT_REQUIRED,
        }.get(status.stopped or StopReason.CLOSED, ConnectionState.STOPPED), None
    if status.state is SessionState.WAITING and status.server_busy:
        return ConnectionState.SERVER_BUSY, status.retry_in
    return {
        SessionState.CONNECTING: ConnectionState.CONNECTING,
        SessionState.LISTENING: ConnectionState.LISTENING,
        SessionState.WAITING: ConnectionState.WAITING,
    }[status.state], status.retry_in


def unreachable_shown(
    status: Status,
    shown: ConnectionState | None = None,
    said: Unreachable | None = None,
) -> Unreachable | None:
    """Keep the last connection failure visible throughout each retry."""
    from polyglotic_desktop.connection.session import SessionState

    if status.state is SessionState.WAITING and not status.server_busy:
        return status.unreachable
    if status.state is SessionState.CONNECTING and shown is ConnectionState.WAITING:
        return said
    return None


def plan_shown(plan: protocol.PlanState) -> PlanShown:
    """The server's plan as the plan line reads it. A date that can't be
    read is left out: the line then names no date rather than a wrong one."""
    from polyglotic_desktop.connection.protocol import parse_at

    until = None
    if plan.until is not None:
        with contextlib.suppress(ValueError):
            until = parse_at(plan.until)
    code = plan.message.code if plan.message is not None else None
    return PlanShown(plan.tier, plan.source, plan.status, until, code)


def wire_continuation_refresh(
    feed: CaptionFeed,
    listener: QtListener,
    pipeline: SpeechPipeline,
    connection: Connection,
    chosen: Callable[[], ListeningSettings],
) -> None:
    """If a first stretch changes independently, ask for the second's own
    audio. A newer answer, withdrawal, timeout or failed check wins over
    an outstanding refresh. Only the display uses its result."""
    pending: dict[CaptionId, tuple[SourceId, float]] = {}

    def forget_answered(update: CaptionUpdate) -> None:
        if update.continues is None and update.kind is not CaptionKind.LIVE:
            pending.pop(update.caption_id, None)
        for gone in update.replaces:
            pending.pop(gone, None)

    def request(cid: CaptionId) -> None:
        held = pipeline.get(cid)
        if cid in pending or held is None:
            return
        settings = chosen()
        source = held.source_id
        request = RecheckRequest(
            cid,
            Source(source, held.category),
            held.start,
            held.end,
            held.audio,
            settings.spoken_language_of(source),
            settings.targets_of(source),
            settings.second_languages,
        )
        if connection.recheck(request):
            expires = time.monotonic() + ANSWER_WITHIN_SEC
            pending[cid] = (source, expires)

            def expire() -> None:
                if pending.get(cid) == (source, expires):
                    pending.pop(cid)

            single_shot_weak(round(ANSWER_WITHIN_SEC * 1000), feed, lambda _f: expire())

    def answered(result: RecheckResult) -> None:
        waiting = pending.pop(result.caption_id, None)
        if (
            waiting is None
            or time.monotonic() > waiting[1]
            or result.outcome is not RecheckOutcome.CHECKED
            or not result.clauses
        ):
            return
        update = CaptionUpdate(
            result.caption_id,
            waiting[0],
            CaptionKind.FINISHED,
            result.clauses,
            result.language,
            result.languages_heard,
        )
        feed.show_answer(
            listener.mandarin.caption(update) if listener.mandarin else update
        )

    feed.refresh_requested.connect(request)
    feed.received.connect(forget_answered)
    listener.refresh_answer.connect(answered, Qt.ConnectionType.QueuedConnection)


class QtListener(QObject):
    """The session's listener: its calls come on the session's thread and
    go to the interface on the Qt thread. The channel the server names, and
    its "update required", go to the updates."""

    _status = Signal(object)
    _minutes = Signal(float, object)
    _notice = Signal(str)
    _failed = Signal()
    refresh_answer = Signal(object)
    _stalled = Signal(bool)
    _pace = Signal(object)
    listening_ended = Signal(object)
    _plan = Signal(object)
    allowance_seen = Signal(object)
    plan_shown = Signal(object)
    """The account's plan as its line (`PlanLine`), on the interface thread."""
    busy_changed = Signal(bool)
    """The server's pace hint began (True) or stopped slowing live updates
    - a busy time - on the interface thread."""
    spoken_per_source = Signal(bool)
    """Whether the server accepts per-window spoken languages (`welcome.source_fields`)."""
    update_found = Signal(object)
    """What the updater found after "update required" (`UpdateNow`), on the
    interface thread: what Home tells the learner to do."""
    cohort_seen = Signal(str)
    """The account cohort from the session's welcome message."""
    clock_doubted = Signal(bool)
    """Whether TLS accepted a certificate outside the local clock's date range."""
    _maintenance = Signal(object)
    maintenance_seen = Signal(object)
    """The current planned maintenance window or None."""

    def __init__(
        self,
        desktop: DesktopApp,
        pipeline: SpeechPipeline | None,
        updates: BackgroundUpdates | None = None,
        account: NextAccountPage | None = None,
    ) -> None:
        """`account`: the Account page the session's sign-in state goes to."""
        super().__init__(desktop)
        self.desktop = desktop
        # A late worker callback still belongs to the original feed's drain.
        self._feed = desktop.feed
        self.pipeline = pipeline
        self.updates = updates
        self.account = account
        self.session_id: str | None = None
        """The last listening session's id, for feedback to name."""
        self.dictated: Callable[[CaptionUpdate], None] | None = None
        """Route dictation answers outside the caption feed (decision 0073)."""
        self.mandarin: _MandarinScript | None = None
        """Mandarin captions in the learner's preferred script."""
        self._status.connect(self._show_status, Qt.ConnectionType.QueuedConnection)
        self._minutes.connect(desktop.set_minutes, Qt.ConnectionType.QueuedConnection)
        self._notice.connect(desktop.show_notice, Qt.ConnectionType.QueuedConnection)
        self._failed.connect(desktop.caption_failed, Qt.ConnectionType.QueuedConnection)
        self._stalled.connect(
            desktop.connection_stalled, Qt.ConnectionType.QueuedConnection
        )
        self._busy = False
        self._pace.connect(self._show_pace, Qt.ConnectionType.QueuedConnection)
        self._plan.connect(self._show_plan, Qt.ConnectionType.QueuedConnection)
        self._maintenance.connect(
            self._show_maintenance, Qt.ConnectionType.QueuedConnection
        )
        self._held: str | None = None
        """The tier the open listening session holds until it ends (its
        `welcome`'s), on the interface thread; None when none is open."""
        self._last_plan: PlanShown | None = None

    def status_changed(self, status: Status) -> None:
        log.info("session %s", status.state.value)
        if self.pipeline is not None:
            self.pipeline.hold_speech(not in_maintenance(status))
        if status.session_id is not None:
            self.session_id = status.session_id
        if status.channel is not None and self.updates is not None:
            self.updates.follow(status.channel)
        self._status.emit(status)

    def caption_updated(self, update: CaptionUpdate) -> None:
        if update.source_id == DICTATION:  # Typed separately (decision 0073).
            if self.dictated is not None:
                self.dictated(update)
            return
        if self.mandarin is not None:
            update = self.mandarin.caption(update)
        self._feed.worker_ingress(update)  # queued to the Qt thread

    def pace_changed(self, live_interval_min: float | None) -> None:
        if self.pipeline is not None:
            self.pipeline.set_pace_hint(live_interval_min)
        self._pace.emit(live_interval_min)

    def session_ended(self, summary: object) -> None:
        """Queue the completed local summary for Home's last-session card."""
        self.listening_ended.emit(summary)

    def minutes_changed(self, used: float, left: float | None) -> None:
        self._minutes.emit(used, left)

    def allowance_changed(
        self, allowance: protocol.AllowanceUpdate | protocol.AllowanceExhausted
    ) -> None:
        self.allowance_seen.emit(allowance)

    def notice(self, code: str) -> None:
        log.info("notice %s", code)
        self._notice.emit(code)

    def caption_failed(self) -> None:
        self._failed.emit()  # queued after the captions before it

    def caption_dropped(self, caption_id: CaptionId) -> None:
        # Queue the end after all pending updates to this caption.
        self._feed.end(caption_id)

    def connection_stalled(self, stalled: bool) -> None:
        self._stalled.emit(stalled)

    def rechecked(self, result: RecheckResult) -> None:
        self.refresh_answer.emit(result)

    def plan_changed(self, plan: protocol.PlanState) -> None:
        log.info("plan %s (%s, %s)", plan.tier, plan.source, plan.status)
        self._plan.emit(plan)

    def maintenance_changed(self, window: Maintenance | None) -> None:
        self._maintenance.emit(window)  # on the session's thread

    @Slot(object)
    def _show_maintenance(self, window: Maintenance | None) -> None:
        self.maintenance_seen.emit(window)  # on the interface thread

    @Slot(object)
    def _show_plan(self, plan: protocol.PlanState) -> None:
        """A Plus session retains its tier until it ends. Show a mid-session
        downgrade as pending, but apply welcome and limit messages immediately."""
        from polyglotic_desktop.connection.protocol import Plan

        self._last_plan = plan_shown(plan)
        held = self._held if isinstance(plan, Plan) else None
        self.plan_shown.emit(plan_line(self._last_plan, held))

    @Slot(object)
    def _show_pace(self, live_interval_min: float | None) -> None:
        busy = live_interval_min is not None
        if busy != self._busy:
            self._busy = busy
            self.busy_changed.emit(busy)

    @Slot(object)
    def _show_status(self, status: Status) -> None:
        from polyglotic_desktop.connection.reconnect import StopReason
        from polyglotic_desktop.connection.session import SessionState

        shown = self.desktop.connection
        state, retry_in = connection_state(status, shown)
        why = unreachable_shown(status, shown, self.desktop.unreachable)
        self.desktop.set_connection(state, retry_in, why)
        self._follow_held(status)
        if status.source_fields is not None:  # a listening session's `welcome`
            self.spoken_per_source.emit("spoken_language" in status.source_fields)
        if status.cohort is not None:  # any session's `welcome`
            self.cohort_seen.emit(status.cohort)
        if status.state is SessionState.LISTENING:  # any session's `welcome`
            self.clock_doubted.emit(status.clock_looks_wrong)
        if self.account is not None and state is ConnectionState.SIGN_IN_NEEDED:
            self.account.set_signed_in(False)
        if self.account is not None and status.account_id is not None:
            self.account.show_account(status.account_id)
        if status.stopped is StopReason.UPDATE_REQUIRED and self.updates is not None:
            self.updates.update_now(self.update_found.emit)  # straight to the updater

    def _follow_held(self, status: Status) -> None:
        """The listening session's tier, from its `welcome`, until it ends;
        when it ends, the last plan's own line - unless the account signed
        out, whose plan isn't shown any more."""
        from polyglotic_desktop.connection.reconnect import StopReason
        from polyglotic_desktop.connection.session import SessionState

        if status.stopped is StopReason.SIGN_IN_NEEDED:
            self._held = self._last_plan = None
            return
        if status.state is SessionState.LISTENING:
            self._held = status.tier
            return
        ended, self._held = self._held is not None, None
        if ended and self._last_plan is not None:
            self.plan_shown.emit(plan_line(self._last_plan))
