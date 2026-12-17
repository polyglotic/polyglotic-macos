"""Start capture after first paint and keep the listening controls in sync."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer

import polyglotic_desktop.main.window_wiring as wiring
from polyglotic_desktop.core.listening.captions import CaptionKind
from polyglotic_desktop.core.listening.summary import SessionAction
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.main.capture_settings import CaptureSettings
from polyglotic_desktop.main.hub_pickers import sample_language
from polyglotic_desktop.main.releases_and_notices import (
    follow_unlock_spot,
    tell_how_to_unlock,
)
from polyglotic_desktop.main.session_recording import listening_continues_on_close
from polyglotic_desktop.main.session_retention import wire_session_retention
from polyglotic_desktop.main.sources import Sources, fell_back_text
from polyglotic_desktop.platform.sample import SampleCapture, sample_file
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ui import sample_captions
from polyglotic_desktop.ui.app import ConnectionState
from polyglotic_desktop.ui.settings import SOURCE_KEY_SAMPLE

if TYPE_CHECKING:
    from polyglotic_desktop.connection.client import Connection
    from polyglotic_desktop.connection.exchange import DataExchange
    from polyglotic_desktop.core.listening.captions import CaptionUpdate
    from polyglotic_desktop.core.listening.sources import SourceId
    from polyglotic_desktop.main.dictation_setup import Dictation
    from polyglotic_desktop.main.host import OsAdapters
    from polyglotic_desktop.main.panels_and_offers import Interface
    from polyglotic_desktop.main.recording_setup import CaptureBindings
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
    from polyglotic_desktop.main.settings_projection import SettingsHandoff
    from polyglotic_desktop.main.sources import AppsOneByOne
    from polyglotic_desktop.platform.clip_recorder import ClipRecorder
    from polyglotic_desktop.platform.sample import SoundOut
    from polyglotic_desktop.platform.speech_detection import Audio
    from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.apps_with_sound import AppsWithSound

APP_CHECK_MS = 5000  # how often to look for a chosen app that isn't open
HEARING_MS = 100  # how often the listening mark asks whose speech is under way


@dataclass(frozen=True)
class Capture:
    sources: Sources
    dictation: Dictation
    settings: CaptureSettings
    looking: QTimer
    hearing: QTimer


def start_capture(
    desktop: DesktopApp,
    interface: Interface,
    system: OsAdapters,
    *,
    apps: AppsWithSound,
    per_app: AppsOneByOne,
    aloud: SoundOut,
    pipeline: SpeechPipeline,
    connection: Connection,
    exchange: DataExchange,
    recording: SessionRecordingCoordinator,
    clips: ClipRecorder,
    handoff: SettingsHandoff,
    initially_signed_in: bool,
    bindings: CaptureBindings,
    start_dictation: Callable[[Sources], Dictation],
    follow_demand: Callable[[bool, bool], None],
    on_linux: Callable[[], bool],
) -> Capture:
    windows, transcripts, hub = interface.windows, interface.transcripts, interface.hub

    def sample_capture() -> SampleCapture | None:
        """The sample in the language learned, played aloud as it starts."""
        found = sample_file(sample_language(desktop.settings.value, desktop.tools))
        if found is None:
            return None

        def play(audio: Audio, rate: int) -> Callable[[], None]:
            aloud.play(audio, rate)
            return aloud.stop

        return SampleCapture(found, play)

    def made_sample() -> tuple[sample_captions.Track, SampleCapture] | None:
        found = sample_file(sample_language(desktop.settings.value, desktop.tools))
        targets = desktop.settings.value.targets
        if sources.signed_in or found is None or not targets:
            return None
        track = sample_captions.track(found, targets[0])
        return None if track is None else (track, SampleCapture(found))

    def made_shown(update: CaptionUpdate) -> None:
        if sources.sample_on and not sources.signed_in:
            windows.apply(update)
        else:  # an app chosen, or signed in: the made sample is done
            made_captions.stop()

    def made_ended() -> None:
        if sources.sample_on and not sources.signed_in:
            try_sample(None)

    made_captions = sample_captions.MadeCaptions(made_shown, made_ended)

    def capture_sources_changed(shown: dict[SourceId, tuple[str, str]]) -> None:
        desktop.set_app_sources(shown)
        recording.follow_record_exclusions()

    sources = Sources(
        pipeline,
        apps,
        per_app,
        lambda process_id, name: system.app_capture(process_id, name, per_app.trial),
        system.system_capture,
        system.mic_capture,
        capture_sources_changed,
        connection.captured,  # per app vs whole system, in the session's summary
        initially_signed_in,  # nothing captured while signed out
        everything_else_capture=lambda left_out: system.everything_else_capture(
            left_out, per_app.trial
        ),
        sample_capture=sample_capture,
    )
    bindings.is_running = lambda source: source in sources._running
    if interface.history is not None:
        wiring.wire_history(interface.history, sources, desktop, windows=windows)
        recording.follow_record_exclusions()

    wire_session_retention(
        hub.home,
        hub.settings,
        desktop.settings,
        hub.picker,
        windows,
        interface.history,
        on_live_discard=recording.follow_record_exclusions,
    )

    def signed_in_or_out(state: ConnectionState, _retry_in: object) -> None:
        shown = sources.sample_shown
        sources.set_signed_in(
            state
            not in (
                ConnectionState.SIGN_IN_NEEDED,
                ConnectionState.ALLOWANCE_EXHAUSTED,
                ConnectionState.CROSS_BORDER_CONSENT_REQUIRED,
            )
        )
        if shown and not sources.sample_shown:
            wiring.follow_settings(windows, desktop, sources)
            hub.follow()

    desktop.connection_changed.connect(signed_in_or_out)

    dictation = start_dictation(sources)
    dictating = dictation.controller

    tools = desktop.tools
    assert tools is not None

    def listened(update: CaptionUpdate) -> None:
        ours = tools.of(update.language)
        if (
            update.kind is CaptionKind.FINISHED
            and ours.learns(update.language)
            and not desktop.feed.history.is_yours(update.source_id)
        ):
            category = sources.category_of_source(update.source_id)
            if category is not SourceCategory.MIC:
                ours.vocabulary.listened(category.value)

    desktop.feed.received.connect(listened)

    def follow_songs() -> None:
        songs = windows.songs_sources()
        pipeline.set_songs(songs)
        connection.songs(bool(songs))

    recording.listening_continues = lambda: listening_continues_on_close(
        source_chosen=desktop.settings.value.source_chosen,
        show_mic_anywhere=windows.show_mic_anywhere,
        sample_on=sources.sample_on,
        dictating=dictating.session_wanted,
    )

    settings = CaptureSettings(
        desktop.settings,
        sources,
        pipeline,
        connection,
        exchange,
        follow_windows=partial(wiring.follow_settings, windows, desktop, sources),
        follow_transcripts=transcripts.follow,
        handoff=handoff.changed,
        follow_songs=follow_songs,
        stop_sample=made_captions.stop,
        follow_dictation=dictation.follow,
        follow_demand=lambda: follow_demand(
            sources.sample_on, dictating.session_wanted
        ),
        record_exclusions=recording.follow_record_exclusions,
    )

    def try_sample(on: bool | None) -> None:
        """At natural end (None), keep the window for lookups. Prepared
        captions play locally without opening a listening session."""
        made = made_sample() if on else None
        made_captions.stop()
        if on is None:
            sources.end_sample()
        else:
            sources.play_sample(on)
        wiring.follow_settings(windows, desktop, sources)
        if on is not None:
            handoff.changed()  # its window's languages
        if made is not None and sources.sample_on:
            track, sample = made

            def play() -> Callable[[], None]:
                aloud.play(sample.audio, VAD_SAMPLE_RATE)
                return aloud.stop

            made_captions.start(track, sample.seconds, play)
        live_sample = on is not None and sources.sample_on and made is None
        follow_demand(live_sample, dictating.session_wanted)
        hub.follow()

    hub.sample = try_sample
    hub.list_devices = system.sound_devices
    hub.read_mic_peak = sources.mic_peak
    windows.read_mic_peak = sources.mic_peak

    def sample_window_closed(key: str) -> None:
        if key == SOURCE_KEY_SAMPLE and sources.sample_shown:  # its x: it goes
            try_sample(False)

    windows.stop_wanted.connect(sample_window_closed)

    def apps_changed() -> None:
        settings.changed()
        hub.follow()
        if per_app.fell_back:
            words = fell_back_text()
            desktop.home_notice.emit(words)
            desktop.caption_notice.emit(words)

    per_app.changed.connect(apps_changed)
    hub.sources = sources

    wiring.wire_caption_windows(
        windows,
        desktop,
        handoff.changed,
        system.mic_permission,
        follow_language_settings=False,
    )
    if system.unlock_spot:
        follow_unlock_spot(windows, desktop)
    if on_linux():
        tell_how_to_unlock(windows, desktop)
    wiring.wire_transcripts(transcripts, desktop)
    transcripts.opened.connect(lambda: connection.did(SessionAction.TRANSCRIPT_OPENED))
    windows.joined_changed.connect(connection.joined)
    connection.joined(windows.joined_window is not None)
    desktop.pause.toggled.connect(pipeline.set_paused)
    windows.paused_changed.connect(
        lambda: pipeline.set_paused_sources(windows.paused_sources())
    )
    pipeline.set_paused_sources(windows.paused_sources())
    windows.languages_changed.connect(follow_songs)
    follow_songs()
    # a hidden window whose transcript is open is being read: not paused
    windows.reading = transcripts.is_open
    # a chosen app opened later: looked for off the interface thread
    apps.found.connect(lambda: sources.follow(desktop.settings.value))
    looking = QTimer(desktop, interval=APP_CHECK_MS)
    looking.timeout.connect(apps.look)
    looking.start()
    hearing = QTimer(desktop, interval=HEARING_MS)  # for the listening mark

    def heard() -> None:
        windows.heard(pipeline.hearing())
        for window in windows.windows.values():
            window.record_button.show_mode(clips.mode(window.source))
        if system.platform_kind:
            windows.show_capture_status(
                pipeline.capture_status(), system.platform_kind == "crostini"
            )
        if sources.sample_done:
            try_sample(None)

    hearing.timeout.connect(heard)
    hearing.start()
    return Capture(sources, dictation, settings, looking, hearing)
