"""Small on-disk History profiles for deletion, restart and Undo tests."""

from collections.abc import Mapping
from pathlib import Path

import numpy as np

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine


def history_settings(settings: Mapping[str, object] | None) -> dict[str, object]:
    return {
        **(settings or {}),
        "history_enabled": True,
        "history_keep_for": KeepFor.FOREVER.value,
        "kept_session_notice_shown": True,
        "learning": "zh",
    }


def seed_sessions(
    archive: SqliteHistory, at: str, text: str, *sessions: str, kept: str | None = None
) -> None:
    for session in sessions:
        header = SessionHeader(
            session, at, at, "video", "test", "en", "", "", session == kept
        )
        archive.add_lines(header, [SessionLine(session, 1, at, text, text)])


def seed_audio(
    path: Path,
    samples: np.ndarray,
    *,
    clips: tuple[tuple[str, str, ClipMode], ...],
    recordings: tuple[str, ...],
) -> None:
    store = ClipStore(path / "audio-clips.sqlite")
    for identifier, session, mode in clips:
        store.append(
            Recording(identifier, session, 0, mode, "test", 0), [(0, flac(samples))]
        )
    audio = SessionAudio(path / "session-recordings")
    for session in recordings:
        recording = audio.open(session, "fixture", "Fixture", 0)
        recording.write(samples.astype(np.float32) / 32768)
        recording.close()
