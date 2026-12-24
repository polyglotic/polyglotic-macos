"""Build the speech pipeline and connect the live caption session after first paint."""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from polyglotic_desktop.connection.milestones import Milestones
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.timing import INSTANT_RULES, CaptionTiming
from polyglotic_desktop.main.panels_and_offers import MandarinScript, shows_traditional
from polyglotic_desktop.main.qt_listener import QtListener, wire_continuation_refresh
from polyglotic_desktop.main.releases_and_notices import wire_maintenance
from polyglotic_desktop.main.settings_projection import second_languages
from polyglotic_desktop.main.speech_queue import speech_notifier
from polyglotic_desktop.main.window_wiring import open_session_after_close
from polyglotic_desktop.platform.speech_detection import (
    MIC_GAIN_MAX,
    ModelOnDemand,
    SpeechDetector,
    load_model,
)
from polyglotic_desktop.ui_next.kit.languages import show_mandarin_in_traditional
from polyglotic_desktop.ui_next.views.home import JustEndedSession

if TYPE_CHECKING:
    from polyglotic_desktop.connection.app import AppInfo
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.core.listening.settings import ListeningSettings
    from polyglotic_desktop.main.panels_and_offers import Interface
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ports.consent import Agreement
    from polyglotic_desktop.ports.outbox import Outbox
    from polyglotic_desktop.startup_updates import BackgroundUpdates
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.learning import LearningTools
    from polyglotic_desktop.ui.settings import AppSettings
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows


class _FirstChoice(Protocol):
    @property
    def choices(self) -> tuple[bool, bool, bool, bool]: ...

    @property
    def agreement(self) -> Agreement | None: ...


class _Connect(Protocol):
    def __call__(
        self,
        listener: QtListener,
        windows: CaptionWindows,
        *,
        milestones: Milestones,
        capture_restarts: Callable[[], int],
        tools: LearningTools,
    ) -> Connection: ...


@dataclass(frozen=True)
class LiveSession:
    pipeline: SpeechPipeline
    listener: QtListener
    mandarin: MandarinScript
    connection: Connection
    speech_ready: Callable[[], None]
    chosen: Callable[[], ListeningSettings]


def caption_timing(value: AppSettings) -> CaptionTiming:
    return CaptionTiming(
        value.live_interval,
        rules=INSTANT_RULES,
        max_wait=value.max_wait_for_text,
    )


def wire_live_session(
    desktop: DesktopApp,
    interface: Interface,
    tools: LearningTools,
    recording: SessionRecordingCoordinator,
    *,
    chosen: Callable[[], ListeningSettings],
    timing: CaptionTiming,
    clips: ClipRecorder,
    outputs_playing: Callable[[], int | None],
    make_pipeline: type[SpeechPipeline],
    outbox: Outbox,
    exchange: DataExchange,
    app_info: AppInfo,
    first: _FirstChoice | None,
    updates: BackgroundUpdates,
    connect: _Connect,
) -> LiveSession:
    windows, hub = interface.windows, interface.hub
    connection: Connection | None = None
    speech_ready = speech_notifier(
        lambda: connection.listening if connection is not None else None
    )
    model = ModelOnDemand(load_model)
    pipeline = make_pipeline(
        lambda: SpeechDetector(model.result()),
        timing,
        on_ready=speech_ready,
        clips=clips,
        outputs_playing=outputs_playing,
        new_mic_detector=lambda: SpeechDetector(
            model.result(), MIC_GAIN_MAX, beds=False
        ),
        preparing=model.start,
        dropped=desktop.feed.end,
    )
    milestones = Milestones(outbox, exchange, app_info)
    # The worker's first outbox read must wait for any consent writes.
    if first is not None:
        exchange.choose_consent(*first.choices, agreement=first.agreement)
    threading.Thread(
        target=lambda: milestones.started(fresh=not exchange.has_connected()),
        name="milestones",
        daemon=True,
    ).start()
    listener = QtListener(desktop, pipeline, updates, hub.account)
    from polyglotic_desktop.ui_next.session_review import SessionReview

    windows.session_review = SessionReview(
        desktop.feed.record, interface.transcripts, tools
    )

    def closed_session_end(session_id: str, saved: int, new_words: int) -> None:
        hub.home.show_just_ended(JustEndedSession(session_id, saved, new_words))
        interface.refresh_recent_sessions()
        open_session_after_close(
            session_id,
            open_on_close=desktop.settings.value.open_transcript_on_close,
            quitting=interface.quitting or desktop.quitting,
            hub=hub,
            history_page=interface.history_page,
        )

    windows.on_closed_session_end = closed_session_end
    recording.wire_listener(listener)

    def chinese() -> ChineseDictionary | None:
        """The Chinese dictionary open now, the learner's or one beside."""
        dictionary = tools.of("zh").dictionary
        return dictionary if isinstance(dictionary, ChineseDictionary) else None

    listener.mandarin = mandarin = MandarinScript(chinese)

    def follow_script() -> None:
        value = desktop.settings.value
        mandarin.traditional = shows_traditional(value)
        show_mandarin_in_traditional(mandarin.traditional)
        mandarin.seconds = second_languages(value)

    follow_script()
    desktop.settings.changed.connect(follow_script)
    listener.busy_changed.connect(windows.set_busy)
    listener.spoken_per_source.connect(windows.set_spoken_per_source)
    listener.busy_changed.connect(hub.set_busy)
    listener.update_found.connect(hub.set_update_found)
    listener.clock_doubted.connect(hub.home.state.set_clock_looks_wrong)
    connection = connect(
        listener,
        windows,
        milestones=milestones,
        capture_restarts=pipeline.take_restarts,
        tools=tools,
    )
    recording.has_active_listening = lambda: connection.has_open_listening
    wire_continuation_refresh(desktop.feed, listener, pipeline, connection, chosen)
    wire_maintenance(connection, listener, desktop, hub, windows)
    return LiveSession(pipeline, listener, mandarin, connection, speech_ready, chosen)
