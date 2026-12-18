"""Composition of the update service used during normal application startup."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING

from polyglotic_desktop.adapters.run_health import QUIT_DEADLINE_SECONDS
from polyglotic_desktop.core.releases.updates import Found, UpdateNow, Updates
from polyglotic_desktop.ports.updates import Update, Updater

if TYPE_CHECKING:
    from PySide6.QtCore import QTimer

log = logging.getLogger("polyglotic_desktop.main")

UPDATES_AT_EXIT_MARGIN_SEC = 1.5
"""Margin left inside `QUIT_DEADLINE_SECONDS` for the other quit steps
(seconds, 0.5-2.0; half the 3 s deadline leaves room for stores, outbox,
packs and the running note)."""
UPDATES_AT_EXIT_SEC = QUIT_DEADLINE_SECONDS - UPDATES_AT_EXIT_MARGIN_SEC
"""Maximum wait for the updater at quit (seconds, 0.5-2.5; strictly less
than `QUIT_DEADLINE_SECONDS` by `UPDATES_AT_EXIT_MARGIN_SEC`)."""
UPDATES_EXIT_POLL_SEC = 0.02
"""Poll slice while checking the exit clock against `UPDATES_AT_EXIT_SEC`
(seconds, 0.005-0.1; 20 ms keeps deadline checks prompt without busy-waiting)."""


def start_updates(
    *,
    store_copy: bool,
    feed: str,
    channel: str,
    metered: Callable[[], bool],
    apply_on_quit: bool,
    make_updater: Callable[[str], Updater],
) -> BackgroundUpdates:
    """Build the normal startup updater and begin its first check.

    The Store owns updates for its copy, so its core service deliberately has
    no updater backend. Other copies retain the platform's metered-connection
    and apply-on-quit choices.
    """
    backend = None if store_copy else make_updater(feed)
    updates = BackgroundUpdates(
        Updates(backend, channel, metered, apply_on_quit=apply_on_quit)
    )
    updates.check()
    return updates


Listener = Callable[[Found, Update | None, Update | None], None]
"""What a look found, what's downloaded and what's held (`BackgroundUpdates`)."""


class BackgroundUpdates:
    """Core's update rules on a thread of their own, one call at a time, so
    the network never holds up start-up or the interface (decision 0017).
    A failure - no network, no feed yet - is logged, never raised. What
    each look found goes to `tell`'s listener on the worker. The worker
    replays the last result when a listener attaches: the first look runs
    before the interface is built."""

    def __init__(
        self,
        updates: Updates,
        *,
        at_exit_timeout: float = UPDATES_AT_EXIT_SEC,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.updates = updates
        self._at_exit_timeout = at_exit_timeout
        self._clock = clock
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="updates")
        self._listener: Listener | None = None
        self._last: tuple[Found, Update | None, Update | None] | None = None
        self._state_lock = threading.Lock()
        self._restart_wanted = False
        self._closing = False
        self._exited = False

    def check(self) -> None:
        with self._state_lock:
            if self._closing or (
                self._restart_wanted and self.updates.downloaded is not None
            ):
                return
        self._worker.submit(self._run, "check", self._look)

    def download_anyway(self) -> None:
        """The learner's Download anyway, on a metered connection:
        what was held is downloaded, and the listener told."""
        with self._state_lock:
            if self._closing:
                return
        self._worker.submit(
            self._run,
            "download anyway",
            lambda: self._tell(self.updates.download_anyway()),
        )

    def tell(self, listener: Listener) -> None:
        """Queue registration on the worker, which calls
        `listener(found, downloaded, held)` for the last and each later
        look. `held` is an update waiting for download on a metered connection."""

        def attach() -> None:
            self._listener = listener
            if self._last is not None and not self._closing:
                listener(*self._last)

        with self._state_lock:
            if self._closing:
                return
        self._worker.submit(self._run, "tell", attach)

    def _look(self) -> None:
        with self._state_lock:
            if self._closing or (
                self._restart_wanted and self.updates.downloaded is not None
            ):
                return
        self._tell(self.updates.look())

    def _tell(self, found: Found) -> None:
        if found not in (Found.UP_TO_DATE, Found.READY):
            log.info("updates: %s", found.value)
        self._last = (found, self.updates.downloaded, self.updates.held)
        if self._listener is not None and not self._closing:
            self._listener(*self._last)

    def follow(self, channel: str | None) -> None:
        def follow_then_check() -> None:
            if self._closing:
                return
            if self.updates.another_platforms(channel):  # never followed
                log.warning(
                    "updates: the server named another platform's channel: ignored"
                )
            if self.updates.follow(channel):
                log.info("following the server's update channel")
                self._look()

        with self._state_lock:
            if self._closing:
                return
        self._worker.submit(self._run, "follow", follow_then_check)

    def restart_when_quitting(self) -> None:
        """The learner's Restart now: what's downloaded applies as the app
        quits, then the new version starts - directly when already downloaded
        so it never queues behind an in-flight check."""
        with self._state_lock:
            self._restart_wanted = True
            if self.updates.downloaded is not None:
                self.updates.restart_when_quitting()
                return
            if self._closing:
                return
        self._worker.submit(
            self._run, "restart now", self.updates.restart_when_quitting
        )

    def restart_if_downloaded(self) -> bool:
        """Ask the updater to apply and relaunch on quit when an update is
        already downloaded; return True if so, else False."""
        with self._state_lock:
            if self.updates.downloaded is not None:
                self._restart_wanted = True
                self.updates.restart_when_quitting()
                return True
            return False

    def update_now(self, found: Callable[[UpdateNow], None]) -> None:
        """Straight to the updater; `found` is told what it found, on the
        updates' thread - after a failure, whether a downloaded update
        installs at the next start."""

        def update_now_then_say() -> None:
            try:
                outcome = self.updates.update_now()
            except Exception:
                downloaded = self.updates.downloaded is not None
                found(UpdateNow.DOWNLOADED if downloaded else UpdateNow.NONE_YET)
                raise
            found(outcome)

        with self._state_lock:
            if self._closing:
                return
        self._worker.submit(self._run, "update now", update_now_then_say)

    def at_exit(self) -> None:
        """At quit: apply what must apply within `UPDATES_AT_EXIT_SEC`, then stop.

        When an update is already downloaded, queued checks are cancelled and
        the apply runs on its own thread so an in-flight check cannot block it
        past `QUIT_DEADLINE_SECONDS`."""
        with self._state_lock:
            if self._exited:
                return
            self._exited = True
            self._closing = True
            restart_wanted = self._restart_wanted
            already_downloaded = self.updates.downloaded is not None
            if already_downloaded and restart_wanted:
                self.updates.restart_when_quitting()
        if already_downloaded:
            self._worker.shutdown(wait=False, cancel_futures=True)
            apply_worker = ThreadPoolExecutor(1, thread_name_prefix="updates-apply")
            try:
                done = apply_worker.submit(self._run, "at exit", self.updates.at_exit)
                if not self._wait_until(done, self._at_exit_timeout):
                    log.warning("updates: still busy at quit")
            finally:
                apply_worker.shutdown(wait=False, cancel_futures=True)
            return
        done = self._worker.submit(self._run, "at exit", self._apply_at_exit)
        if not self._wait_until(done, self._at_exit_timeout):
            log.warning("updates: still busy at quit")
        self._worker.shutdown(wait=False, cancel_futures=True)

    def _apply_at_exit(self) -> None:
        if self._restart_wanted:
            self.updates.restart_when_quitting()
        self.updates.at_exit()

    def _wait_until(self, done: Future[None], timeout: float) -> bool:
        deadline = self._clock() + timeout
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                return done.done()
            try:
                done.result(timeout=min(remaining, UPDATES_EXIT_POLL_SEC))
            except TimeoutError:
                if self._clock() >= deadline:
                    return done.done()
            else:
                return True

    @staticmethod
    def _run(name: str, call: Callable[[], object]) -> None:
        try:
            call()
        except Exception as e:  # noqa: BLE001 - the app runs on without updates
            from polyglotic_desktop.adapters.signed_feed import failure_named

            log.warning("updates: %s failed (%s)", name, failure_named(e))


def language_restart_action(updates: BackgroundUpdates) -> bool:
    """Decide whether exit should call `relaunch_app` after a language change.

    When an update is already downloaded, delegate relaunch to the updater so
    the apply-on-quit step does not race `relaunch_app` (returns False).
    Otherwise return True so the caller relaunches the current executable.
    """
    if updates.restart_if_downloaded():
        log.info(
            "restart now: applying downloaded update while relaunching into"
            " the chosen interface language"
        )
        return False
    log.info("restart now: relaunching into the chosen interface language")
    return True


def _periodic_update_checks(checking: QTimer, updates: BackgroundUpdates) -> QTimer:
    """Wire the timer that looks for a new release while the app runs."""
    checking.setObjectName("checking")
    checking.timeout.connect(updates.check)
    return checking
