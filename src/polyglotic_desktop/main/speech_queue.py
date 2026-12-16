"""Speech for the current listening session, with dictation first (decision 0073)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TYPE_CHECKING

from polyglotic_desktop.core.listening.pending import PendingSpeech
from polyglotic_desktop.core.listening.timing import Decision, TranscriptionRequest

if TYPE_CHECKING:
    from polyglotic_desktop.connection.session import ListeningSession, SpeechSource


def speech_notifier(
    current: Callable[[], ListeningSession | None],
) -> Callable[[], None]:
    """The pipeline starts before the connection and outlives individual sessions."""

    def speech_ready() -> None:
        session = current()
        if session is not None:
            session.speech_ready()

    return speech_ready


class SpeechQueue:
    """Send dictation before the pipeline's captions while the learner waits."""

    def __init__(
        self, speech_ready: Callable[[], None], take_captions: SpeechSource
    ) -> None:
        self._speech_ready = speech_ready
        self._take_captions = take_captions
        self._waiting: PendingSpeech[bytes | None] = PendingSpeech()
        self._lock = threading.Lock()

    def dictation_send(self, request: TranscriptionRequest, speech: bytes) -> None:
        with self._lock:
            self._waiting.put(request, speech)
        self._speech_ready()

    def dictation_forget(self) -> None:
        """Discard unsent pieces when dictation gives them up (polyglotic-hq 299)."""
        with self._lock:
            self._waiting.clear()

    def take(self) -> tuple[Decision, bytes | None] | None:
        with self._lock:
            ready = self._waiting.take()
        return ready if ready is not None else self._take_captions()
