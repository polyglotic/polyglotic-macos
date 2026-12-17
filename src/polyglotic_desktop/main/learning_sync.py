"""Connect learning to the server, then to the listening session and added languages."""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

from polyglotic_desktop.connection.exchange import DataExchange
from polyglotic_desktop.core.learning.languages import open_beside
from polyglotic_desktop.core.learning.vocabulary import VocabularyChanged
from polyglotic_desktop.main.feedback_reports import share_finished_days
from polyglotic_desktop.main.pack_start import LearningOffer
from polyglotic_desktop.main.qt_exchange import QtExchange

if TYPE_CHECKING:
    from pathlib import Path

    from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
    from polyglotic_desktop.adapters.background_outbox import BackgroundOutbox
    from polyglotic_desktop.app.sessions import CaptionArchiveSubscription
    from polyglotic_desktop.core.shared import LearningEvent
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.pack_delivery import PackDelivery
    from polyglotic_desktop.main.qt_exchange import OpenedLearner, _PackLoader
    from polyglotic_desktop.main.sentence_audio import OwnedSentenceClips
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.learning import LearningTools
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows

EXPOSURE_DAYS_MS = 3_600_000  # how often to hand over finished days' exposures


class LearningSync:
    """Receive changes for the primary dictionary and send changes from every learner."""

    def __init__(
        self,
        tools: LearningTools,
        desktop: DesktopApp,
        data: Path,
        outbox: BackgroundOutbox,
        dictionary: str,
    ) -> None:
        self.tools = tools
        self.desktop = desktop
        self.beside: list[BackgroundLearningStore] = []
        tools.prepare()
        self.qt = QtExchange(tools, desktop, data)
        self.exchange = exchange = DataExchange(
            outbox,
            outbox,
            self.qt,
            dictionary,
            whole_state=tools.vocabulary.learning_state,
        )
        # Hold incoming saves until the dictionary can resolve their entries.
        if tools.dictionary_problem is None:
            exchange.dictionary_whole()
        else:
            exchange.dictionary_out()
        tools.dictionary_out.connect(exchange.dictionary_out)
        if tools.learning_data_new:
            exchange.learning_data_new()

        for each in tools.every:
            each.vocabulary.subscribe(self.to_server)
            each.empty_lookup = exchange.lookup_empty

    def to_server(self, event: LearningEvent | VocabularyChanged) -> None:
        if not isinstance(event, VocabularyChanged):
            self.exchange.learning(event)

    def connect_counted(self, learned: Callable[[LearningEvent], None]) -> None:
        """Count lookups and saves only once the listening connection exists."""

        def counted(event: LearningEvent | VocabularyChanged) -> None:
            if not isinstance(event, VocabularyChanged):
                learned(event)

        self.counted = counted
        for each in self.tools.every:
            each.vocabulary.subscribe(counted)

    def start_sharing(
        self,
        hub: Hub,
        windows: CaptionWindows,
        packs: PackDelivery,
        sentence_clips: OwnedSentenceClips,
        history: CaptionArchiveSubscription | None,
        *,
        own: str | None,
        load_full: Callable[[str], OpenedLearner],
        load_pack: _PackLoader,
        follow_mandarin: Callable[[], None],
    ) -> QTimer:
        tools, desktop = self.tools, self.desktop
        exchanged, exchange = self.qt, self.exchange
        for each in tools.every:
            share_finished_days(each.vocabulary, exchange)
        sharing = QTimer(desktop, interval=EXPOSURE_DAYS_MS)
        for each in tools.every:
            sharing.timeout.connect(
                partial(share_finished_days, each.vocabulary, exchange)
            )
        sharing.start()

        tried = set(tools.also)  # the languages opened, or tried, this run

        def follow_learner(
            other: LearningTools, store: BackgroundLearningStore
        ) -> None:
            self.beside.append(store)
            other.vocabulary.sentence_clips = sentence_clips
            if history is not None:
                other.vocabulary.session_marks = history.session_marks
            other.vocabulary.subscribe(self.to_server)
            other.vocabulary.subscribe(self.counted)
            share_finished_days(other.vocabulary, exchange)
            sharing.timeout.connect(
                partial(share_finished_days, other.vocabulary, exchange)
            )
            QTimer.singleShot(0, partial(show_opened, other))

        exchanged.start_pack_opening(follow_learner, load_pack)
        if windows.card is not None and isinstance(
            windows.card.model.offer, LearningOffer
        ):
            windows.sentence_vocabulary = partial(
                exchanged.sentence_vocabulary, windows.card.model.offer
            )

        def open_added() -> None:
            """Open the other languages learned. A pack learner waits until the
            word split has warmed before opening its learning store on a worker."""
            languages = desktop.settings.value.learning_languages
            full = open_beside(languages, tools.language, own)
            if not tried.issuperset(full):
                tried.update(full)
                exchanged.open_full(full, load_full)
                follow_mandarin()
            exchanged.open_learned_packs(languages, packs.ready, tried)

        def show_opened(other: LearningTools) -> None:
            other.prepare()
            hub.language_opened(other)
            other.changed.emit("")

        # Let the settings change paint before opening learning stores.
        desktop.settings.changed.connect(lambda: QTimer.singleShot(0, open_added))
        QTimer.singleShot(0, open_added)
        packs.readied.connect(lambda: QTimer.singleShot(0, open_added))
        return sharing
