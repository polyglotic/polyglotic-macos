"""Regression tests for 2933: live multi-source grouping and orphaned-session recovery.

Driven through the real ``new_interface`` / ``HistoryPage`` / ``SqliteHistory`` /
``SessionAudio`` / ``ClipStore`` production paths with invented captions only.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt, QTimer, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from tests.ui.fakes import MemorySettingsStore
from tests.ui.test_main_wiring import ChangingAppList, FakePipeline
from tests.ui.test_sample import sources_with_sample

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import recover_interrupted_recording
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import MIC, WHOLE_SYSTEM, SourceId
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE, CaptionId
from polyglotic_desktop.main import new_interface, wire_history
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.platform.session_audio import SessionAudio
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.toast import current_toast

UTC_ZONE = QTimeZone(b"UTC")


def _finished(
    source: SourceId, caption_id: str, text: str, language_code: str
) -> CaptionUpdate:
    language = Language(language_code)
    return CaptionUpdate(
        CaptionId(caption_id),
        source,
        CaptionKind.FINISHED,
        (Clause(text),),
        language,
        (language,),
    )


def _session_rows(page: HistoryPage) -> list[tuple[str, str]]:
    """Return ``(session_id, row_text)`` for every session row (skipping day headings)."""
    rows: list[tuple[str, str]] = []
    for index in range(page.list.count()):
        item = page.list.item(index)
        session_id = item.data(Qt.ItemDataRole.UserRole)
        if session_id:
            rows.append((str(session_id), item.text()))
    return rows


def test_two_live_sources_starting_within_milliseconds_show_one_live_history_row(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Bug 1: mic ('You') and system starting within a few ms in one run must
    appear as one 'Live now' row with both sources, separate from earlier ended runs."""
    path = tmp_path / "history.db"
    now = datetime.now(UTC)
    earlier_start = now - timedelta(hours=2)
    earlier_end = now - timedelta(minutes=10)

    # Seed one normal ended multi-source session before the current run.
    seeded = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=now)
    try:
        for sid, category, source, lang in (
            ("ended-mic", "microphone", "mic", "en"),
            ("ended-sys", "system", "system", "ja"),
        ):
            header = SessionHeader(
                sid,
                earlier_start.isoformat(),
                earlier_end.isoformat(),
                category,
                source,
                lang,
                "",
                "",
                False,
            )
            seeded.add_lines(
                header,
                [
                    SessionLine(
                        sid,
                        1,
                        earlier_start.isoformat(),
                        f"earlier {source}",
                        "",
                        spoken_language=lang,
                        source_id=source,
                        by_you=source == "mic",
                    )
                ],
            )
    finally:
        seeded.close()

    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
        }
    )
    apps = ChangingAppList()
    desktop = DesktopApp(store, None, apps)
    built = new_interface(desktop, store, None, per_app=True, archive_path=path)
    try:
        assert built.history is not None and built.history_page is not None
        sources = sources_with_sample(FakePipeline(), apps)
        sources.follow(AppSettings(whole_system=True, caption_mic=True))
        tick = wire_history(built.history, sources, desktop)
        assert tick.isActive()

        # Both sources finish their first lines within a few milliseconds.
        built.transcripts.apply(_finished(MIC, "live-mic-1", "สวัสดี", "th"))
        time.sleep(0.005)
        built.transcripts.apply(_finished(WHOLE_SYSTEM, "live-sys-1", "xin chào", "vi"))
        assert built.history.recorder.flush()

        built.history_page.refresh()
        rows = _session_rows(built.history_page)
        live_rows = [(sid, text) for sid, text in rows if "Live now" in text]

        assert len(live_rows) == 1, f"Expected 1 Live now row, got {live_rows!r}"
        live_id, live_text = live_rows[0]
        assert "PC audio" in live_text or "Mac audio" in live_text, live_text
        assert "You 1" not in live_text, live_text
        assert "system" not in live_text.lower(), live_text
        assert "Thai" in live_text, live_text

        ended_rows = [(sid, text) for sid, text in rows if "Live now" not in text]
        assert len(ended_rows) == 1, f"Expected 1 ended row, got {ended_rows!r}"
        assert "You" in ended_rows[0][1] and (
            "PC audio" in ended_rows[0][1] or "Mac audio" in ended_rows[0][1]
        )
        assert "system" not in ended_rows[0][1].lower()

        # Opening the live row displays both sources in one unified transcript.
        assert built.history_page.open_session(live_id)
        session_page = built.history_page.session
        assert session_page is not None
        transcript_text = "\n".join(
            session_page.transcript.item(i).text()
            for i in range(session_page.transcript.count())
        )
        assert "สวัสดี" in transcript_text and "xin chào" in transcript_text
        assert any(ln.by_you for ln in session_page._lines)
        assert any(not ln.by_you for ln in session_page._lines)
        session_page.close()
    finally:
        built.close()
        desktop.close()


def test_orphaned_open_sessions_close_on_restart_and_only_owned_shows_live_now(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Bug 2: sessions left open by an earlier process close on next start at
    their last line's time (or start time if empty), and only the running app's
    owned session may show 'Live now'."""
    path = tmp_path / "history.db"
    yesterday = datetime(2026, 12, 10, 8, 32, 0, tzinfo=UTC)
    mic_last = yesterday + timedelta(minutes=1, seconds=15)
    sys_start = yesterday + timedelta(milliseconds=5)
    sys_last = yesterday + timedelta(minutes=1, seconds=20)
    empty_start = yesterday - timedelta(hours=1)

    # Simulate an earlier process that exited uncleanly with open sessions.
    earlier = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=yesterday)
    try:
        mic_header = SessionHeader(
            "orphan-mic",
            yesterday.isoformat(),
            None,
            "microphone",
            "mic",
            "en",
            "",
            "",
            False,
        )
        earlier.add_lines(
            mic_header,
            [
                SessionLine(
                    "orphan-mic",
                    1,
                    yesterday.isoformat(),
                    "first mic line",
                    "",
                    spoken_language="en",
                    by_you=True,
                    source_id="mic",
                ),
                SessionLine(
                    "orphan-mic",
                    2,
                    mic_last.isoformat(),
                    "last mic line",
                    "",
                    spoken_language="en",
                    by_you=True,
                    source_id="mic",
                ),
            ],
        )
        sys_header = SessionHeader(
            "orphan-sys",
            sys_start.isoformat(),
            None,
            "system",
            "system",
            "en",
            "",
            "",
            False,
        )
        earlier.add_lines(
            sys_header,
            [
                SessionLine(
                    "orphan-sys",
                    1,
                    sys_start.isoformat(),
                    "first system line",
                    "",
                    spoken_language="en",
                    source_id="system",
                ),
                SessionLine(
                    "orphan-sys",
                    2,
                    sys_last.isoformat(),
                    "last system line",
                    "",
                    spoken_language="en",
                    source_id="system",
                ),
            ],
        )
        empty_header = SessionHeader(
            "orphan-empty",
            empty_start.isoformat(),
            None,
            "video",
            "player",
            "en",
            "Empty orphan",
            "",
            False,
        )
        earlier.add_session(empty_header)
    finally:
        earlier.close()

    # Restart: next launch via new_interface.
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.FOREVER.value,
            "kept_session_notice_shown": True,
        }
    )
    apps = ChangingAppList()
    desktop = DesktopApp(store, None, apps)
    built = new_interface(desktop, store, None, per_app=True, archive_path=path)
    try:
        assert built.history is not None
        assert built.history_archive is not None
        assert built.history_page is not None

        re_mic = built.history_archive.get_session("orphan-mic")
        re_sys = built.history_archive.get_session("orphan-sys")
        re_empty = built.history_archive.get_session("orphan-empty")
        assert re_mic is not None and re_mic.ended_at == mic_last.isoformat()
        assert re_sys is not None and re_sys.ended_at == sys_last.isoformat()
        assert re_empty is not None and re_empty.ended_at == empty_start.isoformat()
        built.history_archive.check("orphan-mic")
        built.history_archive.check("orphan-sys")
        built.history_archive.check("orphan-empty")

        rows = _session_rows(built.history_page)
        assert not any("Live now" in text for _, text in rows), rows
        # Overlapping recovered mic + system collapse into one ended row; empty stays separate.
        assert len(rows) == 2, rows
        assert "You" in rows[0][1] and (
            "PC audio" in rows[0][1] or "Mac audio" in rows[0][1]
        ), rows[0]
        assert "system" not in rows[0][1].lower(), rows[0]
        assert "Empty orphan" in rows[1][1], rows[1]

        # Even if an unowned ended_at=None row were inserted externally, only
        # sessions owned by this running app may show 'Live now'.
        unowned_start = datetime.now(UTC) - timedelta(minutes=5)
        built.history_archive.add_session(
            SessionHeader(
                "unowned-open",
                unowned_start.isoformat(),
                None,
                "video",
                "other-process",
                "es",
                "Foreign open",
                "",
                False,
            )
        )
        sources = sources_with_sample(FakePipeline(), apps)
        sources.follow(AppSettings(whole_system=False, caption_mic=True))
        wire_history(built.history, sources, desktop)
        built.transcripts.apply(_finished(MIC, "owned-1", "current run", "en"))
        assert built.history.recorder.flush()

        built.history_page.refresh()
        rows_after = _session_rows(built.history_page)
        live_rows = [(sid, text) for sid, text in rows_after if "Live now" in text]
        assert len(live_rows) == 1, live_rows
        assert "You" in live_rows[0][1]
        assert "Foreign open" not in live_rows[0][1]
        foreign_rows = [text for _, text in rows_after if "Foreign open" in text]
        assert len(foreign_rows) == 1 and "Live now" not in foreign_rows[0]
    finally:
        built.close()
        desktop.close()


def test_retention_treats_recovered_sessions_like_ordinary_sessions(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Bug 2 retention: recovered sessions obey Never keep, Keep/Ask, clips, and deletion."""
    path = tmp_path / "history.db"
    recordings_root = tmp_path / "session-recordings"
    clips_path = tmp_path / "audio-clips.sqlite"
    started = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
    excluded_id = str(uuid.uuid4())
    kept_id = str(uuid.uuid4())
    ask_id = str(uuid.uuid4())
    unkept_id = str(uuid.uuid4())

    # Seed non-overlapping orphaned open sessions from an unclean exit, plus clips.
    earlier = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=started)
    expected_ends: dict[str, str] = {}
    try:
        for index, (sid, source, title) in enumerate(
            (
                (excluded_id, "PrivateApp.exe", "Excluded orphan"),
                (kept_id, "Player.exe", "Recovered player"),
                (ask_id, "Browser.exe", "Recovered ask"),
                (unkept_id, "Other.exe", "Recovered unkept"),
            )
        ):
            session_start = started + timedelta(minutes=index * 10)
            session_end = session_start + timedelta(minutes=2)
            expected_ends[sid] = session_end.isoformat()
            header = SessionHeader(
                sid,
                session_start.isoformat(),
                None,
                "video",
                source,
                "en",
                title,
                "",
                False,
            )
            earlier.add_lines(
                header,
                [
                    SessionLine(
                        sid, 1, session_end.isoformat(), f"line from {source}", ""
                    )
                ],
            )
    finally:
        earlier.close()

    # Unsealed session audio + ClipStore session audio + saved sentence clip.
    audio = SessionAudio(recordings_root, recover_on_open=False)
    samples = np.full(VAD_SAMPLE_RATE // 4, 0.25, dtype=np.float32)
    pcm = np.rint(samples * 32768).astype(np.int16)
    for sid, source in ((excluded_id, "PrivateApp.exe"), (kept_id, "Player.exe")):
        writer = audio.open(sid, source, source, 0)
        writer.write(samples)
        writer.seal()  # leaves end_ms=None like a crash
    clip_store = ClipStore(clips_path)
    clip_store.append(
        Recording("kept-session-clip", kept_id, 0.0, ClipMode.SESSION, "Player.exe", 0),
        [(0, flac(pcm))],
    )
    clip_store.append(
        Recording("saved-sentence", kept_id, 0.0, ClipMode.SENTENCE, "Player.exe", 0),
        [(0, flac(pcm))],
    )

    # Restart with KeepFor.ASK and PrivateApp.exe in never_keep_from.
    store = MemorySettingsStore(
        {
            "learning": "zh",
            "history_enabled": True,
            "history_keep_for": KeepFor.ASK.value,
            "history_never_keep_from": ["PrivateApp.exe"],
            "kept_session_notice_shown": True,
        }
    )
    desktop = DesktopApp(store, None, ChangingAppList())
    built = new_interface(desktop, store, None, per_app=True, archive_path=path)
    try:
        assert built.history_archive is not None and built.history_page is not None
        archive = built.history_archive

        # Never keep: excluded orphan is discarded on restart; others close at last line.
        assert archive.get_session(excluded_id) is None
        kept_header = archive.get_session(kept_id)
        ask_header = archive.get_session(ask_id)
        unkept_header = archive.get_session(unkept_id)
        assert (
            kept_header is not None and kept_header.ended_at == expected_ends[kept_id]
        )
        assert ask_header is not None and ask_header.ended_at == expected_ends[ask_id]
        assert (
            unkept_header is not None
            and unkept_header.ended_at == expected_ends[unkept_id]
        )

        # Run interrupted recording recovery & pending audio deletions like _start_and_run.
        recovered_audio = SessionAudio(
            recordings_root,
            choose_recovery=lambda rec: recover_interrupted_recording(
                archive, rec, recovered_sessions=built.recovered_orphans
            ),
            pending_deletions=archive.pending_audio_deletions(),
            recover_on_open=archive.opened_existing,
        )
        for pending_id in archive.pending_audio_deletions():
            recovered_audio.prevent_playback(pending_id)
            clip_store.discard_session(pending_id)
            recovered_audio.delete(pending_id)
            archive.complete_audio_deletion(pending_id)
        assert not (recordings_root / excluded_id).exists()
        assert recovered_audio.recorded_session(kept_id) is not None

        # Wire real clip deletion for HistoryPage row Delete.
        clips = ClipRecorder(clip_store, session_audio=recovered_audio)

        def finish_deleted(sid: str) -> None:
            clips.discard_session(sid)
            clips.drain()
            archive.complete_audio_deletion(sid)

        try:
            built.history_page.finish_deleted_recording = finish_deleted
            built.history_page.refresh()

            # Under KeepFor.ASK, pinning a recovered session marks keep=True.
            built.history_page.keep_session(ask_id)
            pinned = archive.get_session(ask_id)
            assert pinned is not None and pinned.keep is True

            # Deleting a recovered session removes its DB row and session clips,
            # while keeping any saved sentence clip intact.
            def confirm_delete() -> None:
                dialog = QApplication.activeModalWidget()
                if isinstance(dialog, QMessageBox):
                    delete = next(
                        (
                            btn
                            for btn in dialog.buttons()
                            if dialog.buttonRole(btn)
                            == QMessageBox.ButtonRole.DestructiveRole
                        ),
                        None,
                    )
                    assert delete is not None
                    delete.click()

            QTimer.singleShot(0, confirm_delete)
            built.history_page.delete_session(kept_id)
            toast = current_toast()
            assert toast is not None
            toast.dismiss()
            QApplication.processEvents()
            assert archive.get_session(kept_id) is None
            assert recovered_audio.recorded_session(kept_id) is None
            assert clip_store.session_audio(kept_id) is None
            assert list(clip_store.playback("saved-sentence"))

            # Switching to KeepFor.NEVER and choosing "Delete them" deletes unkept
            # recovered sessions while keeping pinned ones.
            built.history_page.refresh()
            built.history_page.choose_keep_for(KeepFor.NEVER)
            assert built.history_page.keep_question.isVisibleTo(built.history_page)
            QTest.mouseClick(
                built.history_page.delete_existing, Qt.MouseButton.LeftButton
            )
            assert built.history is not None and built.history.recorder.flush()
            QApplication.processEvents()
            assert archive.get_session(unkept_id) is None
            assert archive.get_session(ask_id) is not None
        finally:
            clips.close()
    finally:
        built.close()
        desktop.close()
