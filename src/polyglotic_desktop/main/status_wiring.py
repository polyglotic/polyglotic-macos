"""Main-thread callback posting, drain, and shared WordActions wiring."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from contextlib import suppress
from queue import Empty, SimpleQueue
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject, Qt, Signal, Slot

from polyglotic_desktop.core.learning.status_owner import NotAdmitted
from polyglotic_desktop.ui_next.views.word_actions import WordActions

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.views.lookup import Learner

log = logging.getLogger("polyglotic_desktop.main")


class _Drainable(Protocol):
    @property
    def has_status_owner(self) -> bool: ...

    def drain_statuses(self, drained: Callable[[], None]) -> None: ...


class _HasVocabulary(Protocol):
    @property
    def vocabulary(self) -> _Drainable: ...


class StatusPoster(QObject):
    """Deliver worker status receipts on the Qt thread without raising on workers."""

    _ready = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pending: SimpleQueue[Callable[[], None]] = SimpleQueue()
        self._ready.connect(self.flush, Qt.ConnectionType.QueuedConnection)

    def post(self, callback: Callable[[], None]) -> None:
        try:
            self._pending.put(callback)
            self._ready.emit()
        except RuntimeError:
            log.debug("status callback dropped during teardown")

    @Slot()
    def flush(self) -> None:
        while True:
            try:
                callback = self._pending.get_nowait()
            except Empty:
                return
            try:
                callback()
            except Exception as error:  # noqa: BLE001 - finish remaining callbacks
                log.warning("status callback failed: %s", type(error).__name__)


def drain_vocabularies(
    learners: Iterable[_HasVocabulary], poster: StatusPoster | None = None
) -> None:
    """Seal every active status owner before closing its store and flush receipts."""
    for each in learners:
        vocab = each.vocabulary
        if getattr(vocab, "has_status_owner", False):
            with suppress(NotAdmitted):
                vocab.drain_statuses(lambda: None)
    if poster is not None:
        poster.flush()


def make_word_actions(learner: Learner) -> WordActions:
    """Build one WordActions instance gated on vocabularies with active owners."""
    return WordActions(
        learner,
        prepared=lambda tools: getattr(tools.vocabulary, "has_status_owner", False),
    )
