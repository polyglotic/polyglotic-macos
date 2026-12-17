"""Follow the learner's current demand for live listening."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

from polyglotic_desktop.main.settings_projection import (
    SettingsHandoff,
    listening_settings,
)
from polyglotic_desktop.main.speech_queue import SpeechQueue
from polyglotic_desktop.ui.app import ConnectionState
from polyglotic_desktop.ui_next import capture_status

if TYPE_CHECKING:
    from polyglotic_desktop.core.listening.settings import ListeningSettings
    from polyglotic_desktop.main.host import OsAdapters
    from polyglotic_desktop.main.hub import Hub
    from polyglotic_desktop.main.live_session import LiveSession
    from polyglotic_desktop.main.session_recording import SessionRecordingCoordinator
    from polyglotic_desktop.ports.credentials import CredentialStore
    from polyglotic_desktop.ui.app import DesktopApp
    from polyglotic_desktop.ui.settings import AppSettings
    from polyglotic_desktop.ui_next.caption_windows import CaptionWindows


class _Transition(Protocol):
    def __call__(
        self,
        kind: Literal["start", "restart", "follow"],
        sample: bool = False,
        dictating: bool = False,
    ) -> None: ...


@dataclass(frozen=True)
class ListeningControl:
    handoff: SettingsHandoff
    queue: SpeechQueue
    transition: _Transition


def chosen(desktop: DesktopApp, windows: CaptionWindows) -> ListeningSettings:
    """Read the current settings and each source's languages on every call."""
    return listening_settings(
        desktop.settings.value,
        windows.targets(),
        windows.spoken_languages(),
    )


def captioning(
    value: AppSettings, *, sample: bool = False, dictating: bool = False
) -> bool:
    """An idle desktop should not hold one of the account's listening slots."""
    return value.source_chosen or value.caption_mic or sample or dictating


def wire_listening(
    desktop: DesktopApp,
    hub: Hub,
    live: LiveSession,
    *,
    credentials: CredentialStore,
    signing_out: Callable[[], bool],
    recording: SessionRecordingCoordinator,
    system: OsAdapters,
) -> ListeningControl:
    connection = live.connection

    handoff = SettingsHandoff(lambda: connection.listening, live.chosen, desktop)

    speech_queue = SpeechQueue(live.speech_ready, live.pipeline.take)

    def listen() -> None:
        if credentials.load() is None or signing_out():
            return
        recording.begin_listening_session()
        current, settings = desktop.settings.value, live.chosen()
        session = connection.start_listening(
            settings,
            speech_queue.take,
            current.live_interval,
            timeline_label="live",
        )
        handoff.started(session, settings)
        if system.platform_kind == "crostini":
            hub.home.state.show_capture_problem(capture_status.chromebook_help())

    def not_listening() -> None:
        """Home's state while nothing is chosen to caption (no session)."""
        if system.platform_kind == "crostini":
            hub.home.state.show_capture_problem("")
        signed_in = credentials.load() is not None
        desktop.set_connection(
            ConnectionState.NOT_CONNECTED
            if signed_in
            else ConnectionState.SIGN_IN_NEEDED
        )

    def transition(
        kind: Literal["start", "restart", "follow"],
        sample: bool = False,
        dictating: bool = False,
    ) -> None:
        """Start, restart, or follow demand using settings current now."""
        if kind == "restart":
            connection.stop_listening()
        starting = kind != "follow"
        active = connection.follow_listening(
            captioning(desktop.settings.value, sample=sample, dictating=dictating),
            listen,
            starting=starting,
            opened=desktop.source_listening_opened,
        )
        if starting and not active:
            not_listening()

    return ListeningControl(handoff, speech_queue, transition)
