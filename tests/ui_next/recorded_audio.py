"""Play synthetic mono recordings through the native decoder without a profile."""

from io import BytesIO

import soundfile as sf

from polyglotic_desktop.app.transcript_player import FloatPcm, RecordedSession, Stretch
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE


def recorded_audio(source: str, encoded: bytes) -> RecordedSession:
    info = sf.info(BytesIO(encoded))

    def read(offset: int, count: int) -> FloatPcm:
        # Playback and seeking can read concurrently. Only the bytes are shared.
        samples, _ = sf.read(
            BytesIO(encoded), start=offset, frames=count, dtype="float32"
        )
        return samples

    stretch = Stretch(source, 0, info.samplerate, info.frames, read)
    return RecordedSession(
        (stretch,), VAD_SAMPLE_RATE, has_history_timing=True, encoded_bytes=len(encoded)
    )
