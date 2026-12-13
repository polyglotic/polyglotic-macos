"""Caption updates onto the Qt thread and into one session record."""

import logging
import time

from PySide6.QtCore import QObject, Qt, Signal, Slot

from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.core.listening import delays
from polyglotic_desktop.core.listening.captions import CaptionKind, CaptionUpdate
from polyglotic_desktop.core.listening.continuations import CaptionGroups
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
        self._received.connect(self._apply, Qt.ConnectionType.QueuedConnection)
        self._dropped.connect(self._end, Qt.ConnectionType.QueuedConnection)
        if tools is not None:
            tools.dictionary_ready.connect(
                self._count_waiting, Qt.ConnectionType.QueuedConnection
            )

    def worker_ingress(self, update: CaptionUpdate) -> None:
        """Enter one listening-worker update through the queued receiver."""
        self._received.emit(update)

    def apply(self, update: CaptionUpdate) -> None:
        """A caption update, on the Qt thread: applied now."""
        self._apply(update)

    def end(self, caption_id: CaptionId) -> None:
        """A caption's finished caption won't come - it failed on the server,
        was given up or was never sent - from any thread: on the Qt thread,
        if it's shown live it ends with what it shows, as if finished so
        (`CaptionHistory.ended`; polyglotic-hq 557, 529's B3), everywhere
        updates go. It stayed provisional for good."""
        self._dropped.emit(caption_id)

    @Slot(str)
    def _end(self, caption_id: str) -> None:
        if (ending := self.history.ended(CaptionId(caption_id))) is not None:
            self._apply(ending)
        self.dropped.emit(caption_id)

    @Slot(object)
    def _apply(self, update: CaptionUpdate) -> None:
        seq = None if update.times is None else update.times.seq
        trace.tracer().mark(seq, "handed")  # the interface thread has it (perf.trace)
        self.received.emit(update)
        self.show_answer(update)
        self._log_shown(update)
        if update.kind is not CaptionKind.LIVE:
            self.captioned.emit(update.source_id)

    def show_answer(self, update: CaptionUpdate) -> None:
        """Show this answer on the Qt thread, including a standalone audio refresh."""
        for shown in self.groups.project(update):
            try:
                if self.record.apply(shown):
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
            self.record.count_waiting()
            self.dictionary_ready.emit()
