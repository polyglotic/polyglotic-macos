"""Caption updates onto the Qt thread and into one session record."""

import logging
import time
from collections.abc import Callable
from contextlib import nullcontext
from enum import StrEnum

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtGui import QKeySequence

from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.core.listening import delays
from polyglotic_desktop.core.listening.captions import CaptionKind, CaptionUpdate
from polyglotic_desktop.core.listening.continuations import CaptionGroups
from polyglotic_desktop.core.listening.dictation_keys import DictationKey
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.perf import trace
from polyglotic_desktop.ui.learning import LearningTools

caption_log = logging.getLogger(delays.CAPTION_LOG)


class CaptionFeed(QObject):
    refresh_requested = Signal(str)  # the later audio needs its own answer again
    received = Signal(object)  # one server update, with its own speech ID
    dropped = Signal(str)  # a finished response will not come
    changed = Signal()  # the history changed
    captioned = Signal(str)  # a source's caption finished or was withdrawn
    applied = Signal(object)
    """Each caption update once applied (a CaptionUpdate): for other views
    keeping captions of their own (the new interface's caption windows)."""
    dictionary_ready = Signal()
    """The dictionary's word-split data is read and the captions that
    arrived before it are counted: marks drawn again. On the Qt thread."""
    _received = Signal(object)  # a CaptionUpdate, from any thread
    _dropped = Signal(str)  # a caption id whose finished caption won't come

    def __init__(
        self,
        history: CaptionHistory,
        tools: LearningTools | None,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.record = CaptionSessionRecord(history, tools)
        self.history, self.tools = self.record.history, tools
        self.groups = CaptionGroups(history, self.refresh_requested.emit)
        self._learning = None
        if self.record.owners:
            from polyglotic_desktop.app.listening.learning_delivery import (
                LearningDelivery,
            )

            self._learning = LearningDelivery(self.record)
        self._received.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        self._dropped.connect(self._end, Qt.ConnectionType.QueuedConnection)
        if tools is not None:
            tools.dictionary_ready.connect(
                self._count_waiting, Qt.ConnectionType.QueuedConnection
            )

    @property
    def has_learning_delivery(self) -> bool:
        """Whether this feed uses LearningDelivery for an owned vocabulary."""
        return self._learning is not None

    def worker_ingress(self, update: CaptionUpdate) -> None:
        """Enter one listening-worker update through the queued receiver."""
        if self._learning is None:
            self._received.emit(update)
        else:
            self._learning.post(self._received.emit, update)

    def drain_learning(self, done: Callable[[bool], None]) -> None:
        """On the Qt thread, after stopping production and before store close."""
        if self._learning is None:
            raise RuntimeError("Learning delivery requires a status owner")
        self._learning.drain(done)

    def apply(self, update: CaptionUpdate) -> None:
        """A caption update, on the Qt thread: applied now."""
        with (
            self._learning.receiving(queued=False) if self._learning else nullcontext()
        ):
            self._apply(update)

    def end(self, caption_id: CaptionId) -> None:
        """End a live caption when no finished caption will arrive.

        Callable from any thread. On the Qt thread, all views keep the last
        live text as the finished caption.
        """
        if self._learning is None:
            self._dropped.emit(caption_id)
        else:
            self._learning.post(self._dropped.emit, caption_id)

    @Slot(str)
    def _end(self, caption_id: str) -> None:
        with self._learning.receiving() if self._learning else nullcontext():
            if (ending := self.history.ended(CaptionId(caption_id))) is not None:
                self._apply(ending)
            self.dropped.emit(caption_id)

    @Slot(object)
    def _receive(self, update: CaptionUpdate) -> None:
        with self._learning.receiving() if self._learning else nullcontext():
            self._apply(update)

    def _apply(self, update: CaptionUpdate) -> None:
        seq = None if update.times is None else update.times.seq
        trace.tracer().mark(seq, "handed")  # the interface thread has it (perf.trace)
        with (
            self.record.delivery(update)
            if self._learning
            else nullcontext(self.record.apply)
        ) as apply:
            self.received.emit(update)
            self._show(update, apply)
        self._log_shown(update)
        if update.kind is not CaptionKind.LIVE:
            self.captioned.emit(update.source_id)

    def show_answer(self, update: CaptionUpdate) -> None:
        """Show this answer on the Qt thread, including a standalone audio refresh."""
        with (
            self._learning.receiving(queued=False) if self._learning else nullcontext(),
            (
                self.record.delivery()
                if self._learning
                else nullcontext(self.record.apply)
            ) as apply,
        ):
            self._show(update, apply)

    def _show(
        self, update: CaptionUpdate, apply: Callable[[CaptionUpdate], bool]
    ) -> None:
        for shown in self.groups.project(update):
            try:
                if apply(shown):
                    self.changed.emit()
                self.applied.emit(shown)
            finally:
                self.record.clear_last_split()

    def _log_shown(self, update: CaptionUpdate) -> None:
        """The caption log's line for an update the windows now show (they
        draw it as this returns): how long since its speech started and
        ended, and how long it took here, on the interface's thread."""
        times = update.times
        found = None if times is None else delays.delay(update, time.perf_counter())
        if times is None or found is None:
            return
        ms = delays.milliseconds
        caption_log.info(
            delays.line(
                "shown",
                update.caption_id,
                kind=update.kind.value,
                since_start_ms=ms(found.from_start),
                since_end_ms=ms(found.from_end),
                interface_ms=ms(found.from_end) - ms(times.received - times.speech_end),
            )
        )

    @Slot()
    def _count_waiting(self) -> None:
        if self.tools is not None:
            if self._learning is None:
                self.record.count_waiting()
            else:
                self._learning.dictionary_ready()
            self.dictionary_ready.emit()


class ConnectionState(StrEnum):
    """The listening session's state, as Home shows it."""

    NOT_CONNECTED = "not_connected"
    CONNECTING = "connecting"
    LISTENING = "listening"
    WAITING = "waiting"  # to reconnect
    SERVER_BUSY = "server_busy"  # to reconnect: the server is full
    SIGN_IN_NEEDED = "sign_in_needed"  # no device token, or it was refused
    UPDATE_NEEDED = "update_needed"  # the server needs a newer app
    MOVED = "moved"  # the account listens on another device
    PLUS_ENDED = "plus_ended"  # the server closed listening when Plus ended
    ALLOWANCE_EXHAUSTED = "allowance_exhausted"
    CROSS_BORDER_CONSENT_REQUIRED = "cross_border_consent_required"
    STOPPED = "stopped"  # for another reason, until the user acts


QT_KEYS = {
    "minus": "-", "equal": "=", "bracket_left": "[", "bracket_right": "]",
    "backslash": "\\", "semicolon": ";", "apostrophe": "'", "grave": "`",
    "comma": ",", "period": ".", "slash": "/", "space": "Space", "enter": "Return",
    "tab": "Tab", "backspace": "Backspace", "delete": "Del", "left": "Left",
    "right": "Right", "up": "Up", "down": "Down", "home": "Home", "end": "End",
    "page_up": "PgUp", "page_down": "PgDown", "insert": "Ins", "escape": "Esc",
    "pause": "Pause", "scroll_lock": "ScrollLock", "print_screen": "Print",
    "menu": "Menu", "media_play": "Media Toggle Play/Pause",
    "media_stop": "Media Stop", "media_next": "Media Next",
    "media_prev": "Media Previous", "volume_up": "Volume Up",
    "volume_down": "Volume Down", "volume_mute": "Volume Mute",
}  # fmt: skip
QT_MODIFIERS = {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "win": "Meta"}


def key_sequence(key: DictationKey | None) -> QKeySequence:
    """A hotkey's key as Qt's shortcut; an empty one for none."""
    if key is None or key.held_alone:
        return QKeySequence()
    held = [QT_MODIFIERS[part] for part in key.parts[:-1]]
    name = key.parts[-1]
    return QKeySequence("+".join([*held, QT_KEYS.get(name) or name.upper()]))
