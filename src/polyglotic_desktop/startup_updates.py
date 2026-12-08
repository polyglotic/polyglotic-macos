"""Composition of the update service used during normal application startup."""

from __future__ import annotations

import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from polyglotic_desktop.core.releases.updates import Found, UpdateNow, Updates
from polyglotic_desktop.ports.updates import Update, Updater

if TYPE_CHECKING:
    from PySide6.QtCore import QTimer

log = logging.getLogger("polyglotic_desktop.main")

UPDATES_AT_EXIT_SEC = 5.0  # at quit, how long to wait for the updater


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
    before the interface is built (polyglotic-hq 299)."""

    def __init__(self, updates: Updates) -> None:
        self.updates = updates
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="updates")
        self._listener: Listener | None = None
        self._last: tuple[Found, Update | None, Update | None] | None = None

    def check(self) -> None:
        self._worker.submit(self._run, "check", self._look)

    def download_anyway(self) -> None:
        """The learner's Download anyway, on a metered connection (345):
        what was held is downloaded, and the listener told."""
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
            if self._last is not None:
                listener(*self._last)

        self._worker.submit(self._run, "tell", attach)

    def _look(self) -> None:
        self._tell(self.updates.look())

    def _tell(self, found: Found) -> None:
        if found not in (Found.UP_TO_DATE, Found.READY):
            log.info("updates: %s", found.value)
        self._last = (found, self.updates.downloaded, self.updates.held)
        if self._listener is not None:
            self._listener(*self._last)

    def follow(self, channel: str | None) -> None:
        def follow_then_check() -> None:
            if self.updates.another_platforms(channel):  # never followed (579)
                log.warning(
                    "updates: the server named another platform's channel: ignored"
                )
            if self.updates.follow(channel):
                log.info("following the server's update channel")
                self._look()

        self._worker.submit(self._run, "follow", follow_then_check)

    def restart_when_quitting(self) -> None:
        """The learner's Restart now: what's downloaded applies as the app
        quits, then the new version starts - before `at_exit`, on this
        thread (polyglotic-hq 299)."""
        self._worker.submit(
            self._run, "restart now", self.updates.restart_when_quitting
        )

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

        self._worker.submit(self._run, "update now", update_now_then_say)

    def at_exit(self) -> None:
        """At quit: what must apply as the app exits, then stop."""
        done = self._worker.submit(self._run, "at exit", self.updates.at_exit)
        try:
            done.result(timeout=UPDATES_AT_EXIT_SEC)
        except TimeoutError:
            log.warning("updates: still busy at quit")
        self._worker.shutdown(wait=False, cancel_futures=True)

    @staticmethod
    def _run(name: str, call: Callable[[], object]) -> None:
        try:
            call()
        except Exception as e:  # noqa: BLE001 - the app runs on without updates
            from polyglotic_desktop.adapters.signed_feed import failure_named

            log.warning("updates: %s failed (%s)", name, failure_named(e))


def _periodic_update_checks(checking: QTimer, updates: BackgroundUpdates) -> QTimer:
    """Wire the timer that looks for a new release while the app runs."""
    checking.setObjectName("checking")
    checking.timeout.connect(updates.check)
    return checking
