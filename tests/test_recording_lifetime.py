from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton, QWidget
from tests.recording_lifetime_fixture import (
    AskAnswer,
    RecordingMode,
    finish_session,
)
from tests.test_audio_clips import seed_clip_file

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui_next.end_session import EndSessionCard

NOW = datetime(2026, 12, 4, tzinfo=UTC)
SAVED_PACKET = np.array([101, -202, 303], dtype="int16")
NEIGHBOUR_PACKET = np.array([-404, 505], dtype="int16")


class FolderAudio:
    def __init__(self, root: Path) -> None:
        self.root = root

    def add(self, session_id: str) -> None:
        folder = self.root / session_id
        folder.mkdir(parents=True)
        # The policy checks only the Opus name and folder. The integration
        # cases below verify removal of both real files, including the sidecar.
        (folder / "recording.opus").touch()

    def delete(self, session_id: str) -> None:
        folder = self.root / session_id
        if folder.exists():
            for item in folder.iterdir():
                item.unlink()
            folder.rmdir()


def add_session(history: SqliteHistory, session_id: str) -> None:
    header = SessionHeader(
        session_id,
        NOW.isoformat(),
        NOW.isoformat(),
        "video",
        "source",
        "ja,en",
        "Synthetic",
        "",
        False,
    )
    history.add_lines(
        header, [SessionLine(session_id, 1, NOW.isoformat(), "架空", "synthetic")]
    )


@pytest.fixture
def history() -> Iterator[SqliteHistory]:
    with closing(
        SqliteHistory(Path(":memory:"), rules=Retention(KeepFor.FOREVER))
    ) as store:
        yield store


@pytest.fixture
def file_history(history_file: Path) -> Iterator[SqliteHistory]:
    """The end-card checks read committed rows through a separate connection."""
    with closing(
        SqliteHistory(history_file, rules=Retention(KeepFor.FOREVER))
    ) as store:
        yield store


def fixture(
    tmp_path: Path, history: SqliteHistory, *session_ids: str
) -> tuple[FolderAudio, ClipStore]:
    audio = FolderAudio(tmp_path / "audio")
    clips = ClipStore(tmp_path / "clips.sqlite")
    for session_id in session_ids:
        add_session(history, session_id)
        audio.add(session_id)
    return audio, clips


def recorded(audio: FolderAudio | SessionAudio, session_id: str) -> bool:
    """A session's recording exists: an Opus file in its folder (U01's
    `SessionAudio` keeps one folder per session and has no `exists`)."""
    return any((audio.root / session_id).glob("*.opus"))


def assert_consistent(
    history: SqliteHistory, audio: FolderAudio | SessionAudio, *session_ids: str
) -> None:
    rows = {row.id for row in history.list_sessions()}
    for session_id in session_ids:
        assert (session_id in rows) == recorded(audio, session_id)


def record(audio: SessionAudio, session_id: str) -> None:
    """A synthetic recording through U01's real writer: an Opus file and its
    sidecar under the session's folder (no microphone, no real call)."""
    writer = audio.open(session_id, "source", "Synthetic", 0)
    tone = 0.1 * np.sin(np.linspace(0, 200 * np.pi, 3200, dtype="float32"))
    writer.write(tone)
    writer.close()


def recorded_sessions(
    tmp_path: Path, history: SqliteHistory, *session_ids: str
) -> SessionAudio:
    """Pair each History session with a real recording and its sidecar."""
    audio = SessionAudio(tmp_path / "session-recordings")
    for session_id in session_ids:
        add_session(history, session_id)
        record(audio, session_id)
        folder = audio.root / session_id
        assert sorted(p.suffix for p in folder.iterdir()) == [".json", ".opus"]
    return audio


def end_card(
    parent: QWidget,
    history: SqliteHistory,
    audio: SessionAudio,
    clips: ClipStore,
    session_id: str,
) -> EndSessionCard:
    """The end card for a kept session, its `delete` handing Don't keep to
    the recording lifetime as the session-end wiring will (U19 wires it in
    `main`)."""

    def discard() -> None:
        finish_session(
            history,
            audio,
            clips,
            session_id=session_id,
            mode=RecordingMode.AUTO_SAVE,
            answer=None,
            captured_ms=200,
            explicit_discard=True,
        )

    card = EndSessionCard(parent, 1, kept=True, delete=discard)
    card.show()  # as `CaptionWindows.show_session_end` shows it
    card.raise_()
    return card


def click_dont_keep(card: EndSessionCard) -> None:
    """Click the visible Don't keep, then let the card leave: its timer calls
    `finish` after `END_CARD_SEC`, which commits the discard."""
    button = card.findChild(QPushButton, "caption.end_session.dont_keep")
    assert button is not None and button.isVisible()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    assert card.findChild(QPushButton, "caption.end_session.undo") is not None
    card.finish()


@pytest.fixture
def qapp() -> Iterator[QApplication]:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    yield app


def lines_of(path: Path, session_id: str) -> int:
    """History's stored lines for a session, read from the file itself."""
    with closing(sqlite3.connect(path)) as raw:
        (count,) = raw.execute(
            "SELECT count(*) FROM lines WHERE session_id=?", (session_id,)
        ).fetchone()
    return int(count)


@pytest.fixture
def parent(qapp: QApplication) -> Iterator[QWidget]:
    """A shown caption window stand-in for the card to sit over."""
    shown = QWidget()
    shown.resize(480, 240)
    shown.show()
    yield shown
    shown.close()
    shown.deleteLater()
    qapp.processEvents()


def saved_clips(folder: Path, *records: tuple[str, str, str, np.ndarray]) -> ClipStore:
    """Discard must remove only the targeted session from an existing clip file."""
    path = folder / "clips.sqlite"
    with seed_clip_file(path) as seed:
        for key, session, mode, packet in records:
            seed.append(
                Recording(key, session, 1.0, mode, "source", 1), [(0, flac(packet))]
            )
    return ClipStore(path)


def playback(clips: ClipStore, key: str) -> bytes:
    return b"".join(packet for packet, _rate in clips.playback(key))


def test_auto_save_keeps_lines_and_audio_until_deleted(
    tmp_path: Path, history: SqliteHistory
) -> None:
    audio, clips = fixture(tmp_path, history, "one")
    finish_session(
        history,
        audio,
        clips,
        session_id="one",
        mode=RecordingMode.AUTO_SAVE,
        answer=None,
        captured_ms=1,
        explicit_discard=False,
    )
    assert history.open_at("one", 1)
    assert recorded(audio, "one")
    assert_consistent(history, audio, "one")


@pytest.mark.parametrize(
    ("answer", "kept"),
    [(AskAnswer.KEEP, True), (AskAnswer.DONT_KEEP, False), (None, True)],
    ids=["keep", "dont_keep", "no_answer"],
)
def test_ask_keep_keeps_both_and_ask_dont_keep_removes_header_lines_and_audio(
    tmp_path: Path, history: SqliteHistory, answer: AskAnswer | None, kept: bool
) -> None:
    audio, clips = fixture(tmp_path, history, "one")
    finish_session(
        history,
        audio,
        clips,
        session_id="one",
        mode=RecordingMode.ASK,
        answer=answer,
        captured_ms=1,
        explicit_discard=False,
    )
    assert bool(history.list_sessions()) is kept
    assert recorded(audio, "one") is kept
    assert_consistent(history, audio, "one")


def test_never_keeps_no_session_content_but_saved_clips_still_play(
    disposable_store_dir: Path,
    history: SqliteHistory,
) -> None:
    audio = recorded_sessions(disposable_store_dir, history, "one")
    clips = saved_clips(
        disposable_store_dir,
        ("saved", "one", "sentence", SAVED_PACKET),
    )
    finish_session(
        history,
        audio,
        clips,
        session_id="one",
        mode=RecordingMode.NEVER,
        answer=None,
        captured_ms=1,
        explicit_discard=False,
    )
    assert history.list_sessions() == []
    assert not recorded(audio, "one")
    assert not (audio.root / "one").exists()  # the sidecar went with it
    assert clips.has("saved")
    assert playback(clips, "saved") == SAVED_PACKET.tobytes()


def test_explicit_discard_spares_the_neighbouring_session_and_saved_clips(
    disposable_store_dir: Path,
    history: SqliteHistory,
) -> None:
    audio = recorded_sessions(disposable_store_dir, history, "one", "two")
    clips = saved_clips(
        disposable_store_dir,
        ("saved", "one", "sentence", SAVED_PACKET),
        ("session-one", "one", "session", SAVED_PACKET),
        ("session-two", "two", "session", NEIGHBOUR_PACKET),
    )
    finish_session(
        history,
        audio,
        clips,
        session_id="one",
        mode=RecordingMode.ASK,
        answer=AskAnswer.KEEP,
        captured_ms=1,
        explicit_discard=True,
    )
    assert {row.id for row in history.list_sessions()} == {"two"}
    assert recorded(audio, "two") and clips.has("saved")
    assert not clips.has("session-one")
    assert clips.has("session-two")
    assert playback(clips, "saved") == SAVED_PACKET.tobytes()
    assert playback(clips, "session-two") == NEIGHBOUR_PACKET.tobytes()
    assert_consistent(history, audio, "one", "two")


def test_an_empty_capture_leaves_no_header_and_no_folder(
    tmp_path: Path, history: SqliteHistory
) -> None:
    audio, clips = fixture(tmp_path, history, "one")
    finish_session(
        history,
        audio,
        clips,
        session_id="one",
        mode=RecordingMode.AUTO_SAVE,
        answer=None,
        captured_ms=0,
        explicit_discard=False,
    )
    assert history.list_sessions() == []
    assert not (audio.root / "one").exists()


@pytest.mark.parametrize("value", ["Never ", "auto_save", "keep", "", "NEVER"])
def test_an_unknown_recording_mode_is_refused_not_read_as_keep(
    tmp_path: Path, history: SqliteHistory, value: str
) -> None:
    """A mode outside the learner's three choices is refused at the
    session-end boundary - never read as keep everything - and the
    session is left as it was (desk FIX item 4)."""
    audio, clips = fixture(tmp_path, history, "one")
    with pytest.raises(ValueError):
        finish_session(
            history,
            audio,
            clips,
            session_id="one",
            mode=value,  # type: ignore[arg-type]  # as an untyped caller might
            answer=None,
            captured_ms=1,
            explicit_discard=False,
        )
    assert recorded(audio, "one")
    assert_consistent(history, audio, "one")


def test_listening_end_dont_keep_disposes_recording_but_saved_clip_plays(
    parent: QWidget, disposable_store_dir: Path, file_history: SqliteHistory
) -> None:
    audio = recorded_sessions(disposable_store_dir, file_history, "one")
    clips = saved_clips(
        disposable_store_dir,
        ("saved", "one", "sentence", SAVED_PACKET),
        ("session-one", "one", "session", SAVED_PACKET),
    )
    card = end_card(parent, file_history, audio, clips, "one")

    click_dont_keep(card)

    assert file_history.list_sessions() == []
    assert isinstance(file_history.path, Path)
    assert lines_of(file_history.path, "one") == 0
    assert not (audio.root / "one").exists()
    assert not clips.has("session-one")
    assert clips.has("saved")
    assert playback(clips, "saved") == SAVED_PACKET.tobytes()


def test_listening_end_discard_spares_neighbouring_session_and_clips(
    parent: QWidget, disposable_store_dir: Path, file_history: SqliteHistory
) -> None:
    """Don't keep on one session's end card leaves its neighbour whole."""
    audio = recorded_sessions(disposable_store_dir, file_history, "one", "two")
    clips = saved_clips(
        disposable_store_dir,
        ("session-one", "one", "session", SAVED_PACKET),
        ("session-two", "two", "session", NEIGHBOUR_PACKET),
    )
    two = sorted(p.name for p in (audio.root / "two").iterdir())
    card = end_card(parent, file_history, audio, clips, "one")

    click_dont_keep(card)

    assert {row.id for row in file_history.list_sessions()} == {"two"}
    assert isinstance(file_history.path, Path)
    assert (
        lines_of(file_history.path, "one") == 0
        and lines_of(file_history.path, "two") == 1
    )
    assert not (audio.root / "one").exists()
    assert sorted(p.name for p in (audio.root / "two").iterdir()) == two
    assert not clips.has("session-one")
    assert playback(clips, "session-two") == NEIGHBOUR_PACKET.tobytes()
    assert_consistent(file_history, audio, "one", "two")
