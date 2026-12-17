"""Apply a settled capture choice once, including changes made by the windows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from polyglotic_desktop.connection import listening
from polyglotic_desktop.core.listening.summary import SessionAction
from polyglotic_desktop.core.listening.timing import INSTANT_RULES
from polyglotic_desktop.main.settings_projection import chosen_capture
from polyglotic_desktop.ui_next.views.caption_window import LIMIT

if TYPE_CHECKING:
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.main.sources import Sources
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ui.settings import AppSettings, Settings


@dataclass(eq=False)
class CaptureSettings:
    settings: Settings
    sources: Sources
    pipeline: SpeechPipeline
    connection: Connection
    exchange: DataExchange
    follow_windows: Callable[[], None]
    follow_transcripts: Callable[[], None]
    handoff: Callable[[], None]
    follow_songs: Callable[[], None]
    stop_sample: Callable[[], None]
    follow_dictation: Callable[[], None]
    follow_demand: Callable[[], None]
    record_exclusions: Callable[[], None]

    def __post_init__(self) -> None:
        initial = self.settings.value
        self._chosen = chosen_capture(initial)
        self._apps = initial.apps[:LIMIT]
        self._lyrics = initial.lyrics
        self._running = False
        self._pending = False

    def connect(self) -> None:
        self.settings.changed.connect(self.changed)

    def disconnect(self) -> None:
        self.settings.changed.disconnect(self.changed)

    def changed(self) -> None:
        self._pending = True
        if self._running:
            return
        self._running = True
        try:
            while self._pending:
                self._pending = False
                self.follow_windows()
                self.follow_transcripts()
                self.handoff()
                # Rebuilding windows can change mic choices synchronously.
                # Bring the views up to date before touching live capture.
                if not self._pending:
                    self._apply(self.settings.value)
        finally:
            self._running = False

    def _apply(self, value: AppSettings) -> None:
        if value.lyrics != self._lyrics:
            self._lyrics = value.lyrics
            self.connection.did(SessionAction.LYRICS_SWITCHED)
        self.follow_songs()
        self.pipeline.set_timing(
            INSTANT_RULES, value.live_interval, value.max_wait_for_text
        )
        sample_was_on = self.sources.sample_on
        self.sources.follow(value)
        if sample_was_on and not self.sources.sample_on:
            self.stop_sample()
        self._sources_chosen(value)
        self.follow_dictation()
        self.follow_demand()
        self.record_exclusions()

    def _sources_chosen(self, value: AppSettings) -> None:
        now, picked = chosen_capture(value), value.apps[:LIMIT]
        if now == self._chosen and set(picked) == set(self._apps):
            return
        added = next((a for a in picked if a not in self._apps), None)
        self._apps, self._chosen = picked, now
        # Only after Sources.follow can we report the category of a new app.
        category = self.sources.category_of(added) if added else None
        self.exchange.usage(
            listening.SOURCE_SELECTED,
            listening.source_selected(now, category),
            datetime.now(UTC),
        )
