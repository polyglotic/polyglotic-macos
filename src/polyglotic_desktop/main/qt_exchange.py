"""Apply exchange events on the Qt thread and open additional learners."""

from __future__ import annotations

import logging
import sqlite3
from collections import deque
from collections.abc import Callable, Collection, Iterable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.adapters.sqlite_learning import (
    LearningStoreFormatError,
    delete_learning_data_at,
)
from polyglotic_desktop.core.learning.languages import (
    LearningLanguages,
    learned_code,
    packs_beside,
)
from polyglotic_desktop.core.learning.vocabulary import EntryText, Vocabulary
from polyglotic_desktop.core.lexicon.basic import BasicDictionary
from polyglotic_desktop.core.lexicon.meanings import short_meaning
from polyglotic_desktop.core.shared import EntryId, LearningEvent
from polyglotic_desktop.perf.turns import short_turns
from polyglotic_desktop.ui.learning import LearningTools

if TYPE_CHECKING:
    from polyglotic_desktop.main.status_wiring import StatusPoster
    from polyglotic_desktop.ui_next.views.lookup import LanguagesOffer

log = logging.getLogger("polyglotic_desktop.main")


def entry_text(tools: LearningTools, entry_id: EntryId) -> EntryText | None:
    """What a word saved on another PC keeps here, from this PC's dictionary."""
    entry = tools.entry(entry_id)
    if entry is None:
        return None
    meaning = short_meaning([entry])
    return EntryText(
        entry.headword, entry.traditional, entry.reading, meaning, entry.genders
    )


type OpenedLearner = tuple[LearningTools, BackgroundLearningStore]


class _PackLoader(Protocol):
    def __call__(
        self,
        code: str,
        *,
        data: Path,
        basic: dict[str, BasicDictionary],
        status_post: Callable[[Callable[[], None]], None] | None = None,
    ) -> OpenedLearner: ...


def open_side_learner(
    code: str, load: Callable[[str], OpenedLearner]
) -> OpenedLearner | None:
    """An older app cannot open a store written by a newer app."""
    try:
        return load(code)
    except LearningStoreFormatError as e:  # type only: content-free
        log.warning("%s's learning data left closed: %s", code, type(e).__name__)
        return None


class QtExchange(QObject):
    """The exchange's listener: statuses and saved words from the server,
    and the server's "deleted", arrive on a session's thread and are
    applied to the learner's vocabulary on the Qt thread (it's single-
    threaded), without being sent back. Adopt newly opened language stores
    on the same thread before applying a pending local deletion."""

    _arrived = Signal(object)
    _deleted = Signal()

    def __init__(
        self,
        tools: LearningTools,
        parent: QObject | None = None,
        data: Path | None = None,
    ) -> None:
        super().__init__(parent)
        self.tools = tools
        self.data = data
        """The data folder: where the learning data of languages not open
        is kept (`delete_closed_learning_data`)."""
        self.delete_here = False
        """Set when the user also asked to delete the data on this PC."""
        self.delete_local_clips: Callable[[], None] = lambda: None
        self._opening: dict[str, Future[OpenedLearner | None]] = {}
        self._after_opening: list[Callable[[], None]] = []
        self._pack_saves: dict[str, list[Callable[[LearningTools | None], None]]] = {}
        self._pending_server: deque[list[LearningEvent]] = deque()
        self._server_retry = QTimer(self)
        self._server_retry.setSingleShot(True)
        self._server_retry.setInterval(10)
        self._server_retry.timeout.connect(self._pump_server)
        self.status_poster: StatusPoster | None = None
        self._arrived.connect(self._apply, Qt.ConnectionType.QueuedConnection)
        self._deleted.connect(self._delete, Qt.ConnectionType.QueuedConnection)

    def start_pack_opening(
        self,
        follow: Callable[[LearningTools, BackgroundLearningStore], None],
        load: _PackLoader,
    ) -> None:
        self._follow_learner = follow
        self._load_pack_tools = load
        self._worker = ThreadPoolExecutor(1, thread_name_prefix="pack-learner")

    def open_full(
        self,
        codes: Iterable[str],
        load: Callable[[str], OpenedLearner],
    ) -> None:
        """Open each additional language independently (decision 0095).
        A missing, damaged or newer file leaves the other languages usable."""
        for code in codes:
            if code not in self.tools.also:
                opened = open_side_learner(code, load)
                if opened is not None:
                    self._adopt(*opened)

    def open_pack(self, code: str) -> None:
        if code in self._opening or code in self.tools.also:
            return
        future = self._worker.submit(self._load_pack, code, self.status_poster)
        self._opening[code] = future
        future.add_done_callback(partial(self._loaded, code))

    def open_learned_packs(
        self, languages: LearningLanguages, ready: Collection[str], tried: set[str]
    ) -> None:
        # A sentence can use the Cantonese store before its dictionary exists.
        if (
            self.data is not None
            and "yue" not in tried
            and languages.learns("yue")
            and "yue" not in ready
            and learning_file(self.data, "yue").is_file()
        ):
            ready = (*ready, "yue")
        for code in packs_beside(languages, ready):
            if code not in tried:
                tried.add(code)
                self.open_pack(code)

    def sentence_vocabulary(
        self,
        offer: LanguagesOffer,
        language: str | None,
        save: Callable[[Vocabulary | None], None],
    ) -> None:
        owner = self.tools.of(language)
        if learned_code(language or "") != "yue" or owner.language == "yue":
            save(owner.vocabulary)
            return

        def when_opened(cantonese: LearningTools | None) -> None:
            if cantonese is None:
                save(None)
                return
            offer.learn_too("yue")
            save(cantonese.vocabulary)

        self._pack_saves.setdefault("yue", []).append(when_opened)
        self.open_pack("yue")

    def finish_pending_sentence_saves(self) -> None:
        # Finish explicit saves before Quit closes Settings and the clip writer.
        for code in tuple(self._pack_saves):
            self._opened(code)

    def _load_pack(
        self, code: str, poster: StatusPoster | None = None
    ) -> OpenedLearner | None:
        assert self.data is not None
        data, basic = self.data, self.tools.basic

        def load(target: str) -> OpenedLearner:
            if poster is None:
                return self._load_pack_tools(target, data=data, basic=basic)
            return self._load_pack_tools(
                target, data=data, basic=basic, status_post=poster.post
            )

        with short_turns():
            opened = open_side_learner(code, load)
        if opened is None:
            return None
        other, store = opened
        # LearningTools has no parent or widgets. Move it before connecting
        # its signals to anything that reads or changes the interface.
        if not other.moveToThread(self.thread()):
            store.close()
            raise RuntimeError(
                "could not move the pack learner to the interface thread"
            )
        return other, store

    def _loaded(self, code: str, future: Future[OpenedLearner | None]) -> None:
        if not future.cancelled():
            QTimer.singleShot(0, self, partial(self._opened, code))

    def _opened(self, code: str) -> None:
        future = self._opening.pop(code, None)
        if future is None:
            return
        try:
            loaded = None
            try:
                loaded = future.result()
            except (OSError, RuntimeError, sqlite3.Error) as problem:
                log.warning("Could not open learning data: %s", type(problem).__name__)
            if loaded is not None:
                self._adopt(*loaded)
            for save in self._pack_saves.pop(code, []):
                save(loaded[0] if loaded is not None else None)
        finally:
            self._finish_opening()

    def _adopt(self, other: LearningTools, store: BackgroundLearningStore) -> None:
        other.vocabulary.adopt_status_owner_thread()
        self.tools.learn_beside(other)
        log.info(
            "learning data open: %s",
            ", ".join(t.language for t in self.tools.every),  # language codes only
        )
        self._follow_learner(other, store)

    def _finish_opening(self) -> None:
        if not self._opening:
            ready, self._after_opening = self._after_opening, []
            for call in ready:
                call()

    def close_learning(
        self,
        primary: BackgroundLearningStore,
        beside: list[BackgroundLearningStore],
    ) -> None:
        self._worker.shutdown(cancel_futures=True)
        # The event loop is ending. Close any store its callback hasn't adopted.
        for pending in self._opening.values():
            if not pending.cancelled() and pending.exception() is None:
                loaded = pending.result()
                if loaded is not None:
                    loaded[1].close()
        self._opening.clear()
        self._finish_opening()
        self._server_retry.stop()
        self._pending_server.clear()
        from polyglotic_desktop.main.status_wiring import drain_vocabularies

        stores = (primary, *beside)
        drain_vocabularies(self.tools.every)
        for store in stores:
            store.flush()
        if self.status_poster is not None:
            self.status_poster.flush()
        for store in stores:
            store.close()  # last: after every write queued, the file closed now

    def learning_arrived(self, events: Sequence[LearningEvent]) -> None:
        self._arrived.emit(list(events))

    def learning_deleted(self) -> None:
        self._deleted.emit()

    @Slot(object)
    def _apply(self, events: list[LearningEvent]) -> None:
        if not getattr(self.tools.vocabulary, "has_status_owner", False):
            changed = self.tools.vocabulary.apply_from_server(
                events, lambda entry_id: entry_text(self.tools, entry_id)
            )
            log.info("learning from the server: %d change(s) applied", changed)
            return
        self._pending_server.append(events)
        self._pump_server()

    def _pump_server(self) -> None:
        from polyglotic_desktop.core.learning.status_owner import NotAdmitted

        while self._pending_server:
            events = self._pending_server.popleft()
            try:
                self.tools.vocabulary.apply_from_server(
                    events,
                    lambda entry_id: entry_text(self.tools, entry_id),
                    done=self._server_applied,
                )
            except NotAdmitted:
                if not getattr(self.tools.vocabulary, "status_owner_open", False):
                    self._pending_server.clear()
                    log.warning("learning from the server dropped: status owner closed")
                    return
                self._pending_server.appendleft(events)
                if not self._server_retry.isActive():
                    self._server_retry.start()
                return

    def _server_applied(self, changed: int | None) -> None:
        if changed is not None:
            log.info("learning from the server: %d change(s) applied", changed)
        if self._pending_server:
            self._pump_server()

    @Slot()
    def _delete(self) -> None:
        """Mirror server deletion across open and closed languages, including
        set-aside copies and removed packs (decision 0175). Report each
        failure without stopping the remaining deletions."""
        log.info("learning data deleted on the server")
        if self.delete_here:
            self.delete_here = False
            # Local deletion must see the same stores as the learner's in-memory data.
            if self._opening:
                self._after_opening.append(self._delete_from_this_pc)
            else:
                self._delete_from_this_pc()

    def _delete_from_this_pc(self) -> None:
        self.delete_local_clips()
        every = self.tools.every
        for each in every:
            if not each.vocabulary.run_admitted(each.vocabulary.delete_learning_data):
                log.warning("learning delete dropped: status owner closed")
        log.info("learning data deleted on this PC: %d language(s)", len(every))
        if self.data is not None:
            delete_closed_learning_data(self.data, [each.language for each in every])


def learning_file(data: Path, code: str) -> Path:
    """Where a language's learning data is kept: each its own file, so
    switching back finds it as it was - `learning.sqlite` for Chinese (the
    first there was), `learning-<code>.sqlite` for every other: English's,
    and each pack language's (`learning-ru.sqlite`; decision 0175)."""
    return data / ("learning.sqlite" if code == "zh" else f"learning-{code}.sqlite")


def delete_closed_learning_data(data: Path, open_languages: Iterable[str]) -> int:
    """Empties the learning data of every language that isn't open - one
    learned before and stopped, a pack language whose pack was removed
    (decision 0175) - and deletes the copies set aside from each, as an
    open language's own deletion does (`Vocabulary.delete_learning_data`):
    the level and the categories stay. The learner asked for all of it to
    go from this PC, and the server's copy of these is gone. One that can't
    be opened or emptied (from a newer app, in use) is logged and left; the
    others still go. Returns how many were emptied."""
    in_use = {learning_file(data, code) for code in open_languages}
    emptied = 0
    for path in sorted(data.glob("learning*.sqlite")):
        if path in in_use:
            continue
        if delete_learning_data_at(path):
            emptied += 1
    if emptied:
        log.info("learning data deleted on this PC: %d language(s) not open", emptied)
    return emptied
