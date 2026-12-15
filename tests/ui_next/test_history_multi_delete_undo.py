"""Tests for 3051/3179: multi-select session delete, confirm dialog & Ctrl+Z batch undo.

Drives real ``HistoryPage``, ``SessionPage``, ``SqliteHistory``, ``Vocabulary``,
``SqliteLearningStore``, ``ClipStore`` and ``ClipRecorder`` production paths
with synthetic data only.
"""

from __future__ import annotations

import sqlite3
import time
from concurrent.futures import Future
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
from PySide6.QtCore import QCoreApplication, QEvent, Qt, QTimer, QTimeZone
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
)
from tests.lexicon.sample import english_sample

from polyglotic_desktop import os_words
from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.toast import (
    current_toast,
    hide_toast,
    show_toast,
    toast_text,
)
from polyglotic_desktop.ui_next.views.list_selection import UNDO_TOAST_SEC

NOW = datetime(2026, 12, 15, 18, tzinfo=UTC)
UTC_ZONE = QTimeZone(b"UTC")
PCM = np.zeros(VAD_SAMPLE_RATE // 10, dtype=np.int16)
_DELETE_BODY = (
    "Their transcripts and recordings will be deleted. "
    "Saved sentences and their audio stay."
)
_EXCLUDED_LIVE_NOTE = "Live sessions can't be deleted and were left out."


def _archive(tmp_path: Path) -> SqliteHistory:
    return SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )


def _add_session(
    archive: SqliteHistory,
    session_id: str,
    offset_hours: int,
    title: str,
    *,
    live: bool = False,
    keep: bool = True,
    line_text: str = "hola",
) -> SessionHeader:
    started = NOW - timedelta(hours=offset_hours)
    ended = None if live else (started + timedelta(minutes=5)).isoformat()
    header = SessionHeader(
        session_id,
        started.isoformat(),
        ended,
        "video",
        "Video Player",
        "es",
        title,
        "",
        keep,
    )
    archive.add_lines(
        header,
        [
            SessionLine(
                session_id,
                1,
                started.isoformat(),
                line_text,
                "hello",
                spoken_language="es",
                source_id="Video Player",
            )
        ],
    )
    return header


def _show(page: HistoryPage) -> HistoryPage:
    page.setStyleSheet(style.stylesheet(style.Theme()))
    page.resize(900, 600)
    page.show()
    page.activateWindow()
    QApplication.processEvents()
    return page


def _row(page: HistoryPage, session_id: str) -> QListWidgetItem:
    for index in range(page.list.count()):
        item = page.list.item(index)
        if item.data(Qt.ItemDataRole.UserRole) == session_id:
            return item
    raise AssertionError(f"missing row {session_id}")


def _click_row(
    page: HistoryPage,
    session_id: str,
    modifiers: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
) -> None:
    item = _row(page, session_id)
    pos = page.list.visualItemRect(item).center()
    QTest.mouseClick(page.list.viewport(), Qt.MouseButton.LeftButton, modifiers, pos)
    QApplication.processEvents()


def _flush() -> None:
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()


def _handle_confirm_dialog(
    *,
    confirm: bool = True,
    escape: bool = False,
    delete_saved: bool = False,
    captured: list[dict[str, object]] | None = None,
) -> None:
    def respond() -> None:
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, QMessageBox):
            return
        checkbox = dialog.checkBox()
        delete_button = next(
            (
                btn
                for btn in dialog.buttons()
                if dialog.buttonRole(btn) == QMessageBox.ButtonRole.DestructiveRole
            ),
            None,
        )
        cancel_button = next(
            (
                btn
                for btn in dialog.buttons()
                if dialog.buttonRole(btn) == QMessageBox.ButtonRole.RejectRole
            ),
            None,
        )
        if captured is not None:
            captured.append(
                {
                    "title": dialog.windowTitle(),
                    "text": dialog.text(),
                    "informative": dialog.informativeText(),
                    "checkbox_text": checkbox.text() if checkbox is not None else None,
                    "checkbox_checked": (
                        checkbox.isChecked() if checkbox is not None else None
                    ),
                    "delete_text": (
                        delete_button.text() if delete_button is not None else None
                    ),
                    "cancel_text": (
                        cancel_button.text() if cancel_button is not None else None
                    ),
                    "default_is_cancel": (
                        dialog.defaultButton() is cancel_button
                        and cancel_button is not None
                    ),
                    "escape_is_cancel": (
                        dialog.escapeButton() is cancel_button
                        and cancel_button is not None
                    ),
                }
            )
        if isinstance(checkbox, QCheckBox) and delete_saved:
            checkbox.setChecked(True)
        if escape:
            QTest.keyClick(dialog, Qt.Key.Key_Escape)
        elif confirm and delete_button is not None:
            delete_button.click()
        elif cancel_button is not None:
            cancel_button.click()
        else:
            dialog.reject()

    QTimer.singleShot(0, respond)


def _assert_confirm_dialog(
    captured: list[dict[str, object]],
    expected_title: str,
    *,
    excluded_live: bool = False,
) -> None:
    assert len(captured) == 1
    assert captured[0]["text"] == expected_title
    expected_informative = (
        f"{_DELETE_BODY}\n\n{_EXCLUDED_LIVE_NOTE}" if excluded_live else _DELETE_BODY
    )
    assert captured[0]["informative"] == expected_informative
    if not os_words.on_a_mac():
        assert captured[0]["title"] == expected_title


def test_multi_select_delete_of_three_removes_three_via_ctrl_shift_and_ctrl_a(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Case 1: Ctrl-click, Shift-click and Ctrl+A select multiple rows; Delete acts on all."""
    archive = _archive(tmp_path)
    for idx, sid in enumerate(("s1", "s2", "s3", "s4"), start=1):
        _add_session(archive, sid, idx * 2, f"Session {idx}")
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        # Ctrl-click selects s1, s2, s4 (leaving s3 unselected).
        _click_row(page, "s1")
        _click_row(page, "s2", Qt.KeyboardModifier.ControlModifier)
        _click_row(page, "s4", Qt.KeyboardModifier.ControlModifier)
        selected_ids = {
            item.data(Qt.ItemDataRole.UserRole) for item in page.list.selectedItems()
        }
        assert selected_ids == {"s1", "s2", "s4"}

        # Delete key acts on the whole selection after single confirmation dialog.
        captured: list[dict[str, object]] = []
        _handle_confirm_dialog(confirm=True, captured=captured)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()

        _assert_confirm_dialog(captured, "Delete 3 sessions?")
        assert captured[0]["checkbox_text"] == (
            "Also delete saved sentences from these sessions, with their audio"
        )
        assert captured[0]["checkbox_checked"] is False
        assert captured[0]["delete_text"] == "Delete"
        assert captured[0]["cancel_text"] == "Cancel"
        assert captured[0]["default_is_cancel"] is True
        assert captured[0]["escape_is_cancel"] is True
        assert {h.id for h in archive.list_sessions()} == {"s3"}
        hide_toast()

        # Re-add 3 sessions and test Shift-click + tile delete action + Ctrl+A.
        _add_session(archive, "s5", 10, "Session 5")
        _add_session(archive, "s6", 12, "Session 6")
        page.refresh()
        _click_row(page, "s3")
        _click_row(page, "s6", Qt.KeyboardModifier.ShiftModifier)
        assert {
            item.data(Qt.ItemDataRole.UserRole) for item in page.list.selectedItems()
        } == {"s3", "s5", "s6"}

        # Ctrl+A selects all session rows (never day headings).
        _click_row(page, "s3")
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        assert {
            item.data(Qt.ItemDataRole.UserRole) for item in page.list.selectedItems()
        } == {"s3", "s5", "s6"}

        # Existing tile delete action also acts on the whole selection.
        captured.clear()
        _handle_confirm_dialog(confirm=True, captured=captured)
        QTest.mouseClick(page.tile_actions.delete_button, Qt.MouseButton.LeftButton)
        _flush()
        _assert_confirm_dialog(captured, "Delete 3 sessions?")
        assert archive.list_sessions() == []
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_cancel_and_escape_keep_all_three_sessions(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Case 2: Cancel button and Esc key keep all 3 selected sessions untouched."""
    archive = _archive(tmp_path)
    for idx, sid in enumerate(("s1", "s2", "s3"), start=1):
        _add_session(archive, sid, idx * 2, f"Session {idx}")
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()

        captured: list[dict[str, object]] = []
        _handle_confirm_dialog(confirm=False, captured=captured)
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        assert len(captured) == 1
        assert captured[0]["default_is_cancel"] is True
        assert {h.id for h in archive.list_sessions()} == {"s1", "s2", "s3"}
        assert current_toast() is None

        # Esc also cancels without deleting.
        _handle_confirm_dialog(confirm=False, escape=True)
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        assert {h.id for h in archive.list_sessions()} == {"s1", "s2", "s3"}
        assert current_toast() is None
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_saved_sentences_checkbox_unticked_keeps_them_and_ticked_removes_them(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Case 3: Checkbox unticked keeps saved sentences & audio; ticked removes them."""
    archive = _archive(tmp_path)
    _add_session(archive, "s1", 2, "Session 1", line_text="uno")
    _add_session(archive, "s2", 4, "Session 2", line_text="dos")
    learning_store = SqliteLearningStore(tmp_path / "learning.sqlite")
    vocab = Vocabulary(learning_store, lambda _entry, _scheme: None, "es", lambda: NOW)
    clip_store = ClipStore(tmp_path / "clips.sqlite")
    clips = ClipRecorder(clip_store)
    vocab.sentence_clips = clips
    s1_saved = vocab.save_sentence(
        [SentencePart("uno", "one")], "uno", "one", session_id="s1", line_number=1
    )
    s2_saved = vocab.save_sentence(
        [SentencePart("dos", "two")], "dos", "two", session_id="s2", line_number=1
    )
    for sent, sid in ((s1_saved, "s1"), (s2_saved, "s2")):
        clip_store.append(
            Recording(sent.id, sid, 1.0, ClipMode.SENTENCE, "Video Player", 0),
            [(0, flac(PCM))],
        )
    page = _show(HistoryPage(archive, vocabulary=vocab, now=NOW, zone=UTC_ZONE))
    try:
        # Delete s1 with checkbox UNTICKED (default) -> saved sentence & audio stay.
        _click_row(page, "s1")
        captured: list[dict[str, object]] = []
        _handle_confirm_dialog(confirm=True, delete_saved=False, captured=captured)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        _assert_confirm_dialog(captured, "Delete this session?")
        assert captured[0]["checkbox_checked"] is False
        assert archive.get_session("s1") is None
        assert vocab.sentence(s1_saved.id) is not None
        assert clip_store.has(s1_saved.id)
        hide_toast()
        clips.drain()
        assert vocab.sentence(s1_saved.id) is not None
        assert clip_store.has(s1_saved.id)

        # Delete s2 with checkbox TICKED -> saved sentence & audio removed.
        _click_row(page, "s2")
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        clips.drain()
        assert archive.get_session("s2") is None
        assert vocab.sentence(s2_saved.id) is None
        assert not clip_store.has(s2_saved.id)
        assert list(clip_store.playback(s2_saved.id)) == []
        # After Undo expires (toast dismissed), clip is permanently deleted.
        hide_toast()
        clips.drain()
        assert not clip_store.has(s2_saved.id)
        # s1's saved sentence and audio were untouched.
        assert vocab.sentence(s1_saved.id) is not None
        assert clip_store.has(s1_saved.id)
    finally:
        hide_toast()
        page.close()
        clips.close()
        learning_store.close()
        archive.close()


def test_one_ctrl_z_restores_all_three_sessions_and_removed_saved_sentences(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Case 4: One Ctrl+Z restores all 3 sessions & saved sentences (History + SessionPage)."""
    archive = _archive(tmp_path)
    for idx, sid in enumerate(("s1", "s2", "s3", "keep"), start=1):
        _add_session(archive, sid, idx * 2, f"Session {idx}", line_text=f"line {idx}")
    learning_store = SqliteLearningStore(tmp_path / "learning.sqlite")
    vocab = Vocabulary(learning_store, lambda _entry, _scheme: None, "es", lambda: NOW)
    clip_store = ClipStore(tmp_path / "clips.sqlite")
    clips = ClipRecorder(clip_store)
    vocab.sentence_clips = clips
    saved = [
        vocab.save_sentence(
            [SentencePart(f"line {idx}", f"meaning {idx}")],
            f"line {idx}",
            f"meaning {idx}",
            session_id=sid,
            line_number=1,
        )
        for idx, sid in enumerate(("s1", "s2", "s3"), start=1)
    ]
    for sent in saved:
        assert sent.session_id is not None
        clip_store.append(
            Recording(sent.id, sent.session_id, 1.0, ClipMode.SENTENCE, "Player", 0),
            [(0, flac(PCM))],
        )
    page = _show(HistoryPage(archive, vocabulary=vocab, now=NOW, zone=UTC_ZONE))
    try:
        # Select s1, s2, s3 and delete with saved sentences checked.
        _click_row(page, "s1")
        _click_row(page, "s2", Qt.KeyboardModifier.ControlModifier)
        _click_row(page, "s3", Qt.KeyboardModifier.ControlModifier)
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        clips.drain()

        assert {h.id for h in archive.list_sessions()} == {"keep"}
        assert all(vocab.sentence(s.id) is None for s in saved)
        assert all(not clip_store.has(s.id) for s in saved)
        assert current_toast() is not None

        # One Ctrl+Z while History page has focus restores all 3 + saved sentences + audio.
        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        clips.drain()
        assert {h.id for h in archive.list_sessions()} == {"s1", "s2", "s3", "keep"}
        assert all(vocab.sentence(s.id) is not None for s in saved)
        assert all(clip_store.has(s.id) for s in saved)
        assert current_toast() is None

        # Also verify Ctrl+Z works while an open SessionPage has focus.
        _click_row(page, "s1")
        _click_row(page, "s2", Qt.KeyboardModifier.ControlModifier)
        _click_row(page, "s3", Qt.KeyboardModifier.ControlModifier)
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        clips.drain()
        assert {h.id for h in archive.list_sessions()} == {"keep"}

        assert page.open_session("keep")
        assert page.session is not None
        page.session.activateWindow()
        page.session.transcript.setFocus()
        QApplication.processEvents()
        QTest.keyClick(
            page.session.transcript, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier
        )
        _flush()
        clips.drain()
        assert {h.id for h in archive.list_sessions()} == {"s1", "s2", "s3", "keep"}
        assert all(vocab.sentence(s.id) is not None for s in saved)
        assert all(clip_store.has(s.id) for s in saved)
    finally:
        hide_toast()
        page.close()
        clips.close()
        learning_store.close()
        archive.close()


def test_ctrl_z_in_text_field_edits_text_and_does_not_undo_delete(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Case 5: Ctrl+Z in History search or SessionPage find box edits text, not delete."""
    archive = _archive(tmp_path)
    _add_session(archive, "s1", 2, "Session 1")
    _add_session(archive, "s2", 4, "Session 2")
    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))
    try:
        _click_row(page, "s1")
        _handle_confirm_dialog(confirm=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        assert archive.get_session("s1") is None
        assert current_toast() is not None

        # Focus search QLineEdit, type text, press Ctrl+Z -> edits text, s1 stays deleted.
        page.search.setFocus()
        QApplication.processEvents()
        QTest.keyClicks(page.search, "Session")
        QTest.keyClick(page.search, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert page.search.text() == ""
        assert archive.get_session("s1") is None

        # Pressing Ctrl+Z again in empty search QLineEdit still does NOT undo delete.
        QTest.keyClick(page.search, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert archive.get_session("s1") is None

        # Open s2 in SessionPage, focus find_box, press Ctrl+Z -> edits text, s1 stays deleted.
        assert page.open_session("s2")
        assert page.session is not None
        page.session.find_box.setFocus()
        QApplication.processEvents()
        QTest.keyClicks(page.session.find_box, "hola")
        QTest.keyClick(
            page.session.find_box, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier
        )
        _flush()
        assert page.session.find_box.text() == ""
        assert archive.get_session("s1") is None

        # Inline rename QLineEdit also keeps Ctrl+Z for editing text.
        page.session.close()
        _flush()
        page.rename_session("s2")
        editor = page.list.findChild(QLineEdit)
        assert editor is not None
        editor.setFocus()
        QApplication.processEvents()
        QTest.keyClick(editor, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert archive.get_session("s1") is None
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        _flush()

        # Once focus returns to the History list, Ctrl+Z DOES undo the delete.
        page.list.setFocus()
        QApplication.processEvents()
        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert archive.get_session("s1") is not None
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_live_session_is_never_deleted_alone_or_in_multi_select(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Case 6: A live session is never deleted; mixed selection excludes it and tells user."""
    archive = _archive(tmp_path)
    _add_session(archive, "live-1", 1, "Live call", live=True)
    _add_session(archive, "ended-1", 3, "Ended 1")
    _add_session(archive, "ended-2", 5, "Ended 2")
    page = _show(
        HistoryPage(
            archive,
            is_live=lambda sid: sid == "live-1",
            now=NOW,
            zone=UTC_ZONE,
        )
    )
    try:
        # Deleting ONLY the live session does not delete it and tells the user clearly.
        _click_row(page, "live-1")
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        assert archive.get_session("live-1") is not None
        assert "live" in toast_text().lower()
        hide_toast()

        # Multi-selecting live-1 + ended-1 + ended-2 excludes live-1, tells user, deletes 2.
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        captured: list[dict[str, object]] = []
        _handle_confirm_dialog(confirm=True, captured=captured)
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()

        _assert_confirm_dialog(captured, "Delete 2 sessions?", excluded_live=True)
        assert {h.id for h in archive.list_sessions()} == {"live-1"}
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_failed_delete_still_blocks_audio_playback(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Case 7: A failed audio delete stays blocked across multi-delete, Ctrl+Z undo & failure."""
    archive = _archive(tmp_path)
    for idx, sid in enumerate(("s1", "s2", "s3"), start=1):
        _add_session(archive, sid, idx * 2, f"Session {idx}")
    clip_store = ClipStore(tmp_path / "clips.sqlite")
    for sid in ("s1", "s2", "s3"):
        clip_store.append(
            Recording(sid, sid, 1.0, ClipMode.SESSION, "Video Player", 0),
            [(0, flac(PCM))],
        )
    # Simulate a prior failed audio deletion on s2 (durable pending_audio_deletions row).
    assert archive.request_audio_deletion("s2")

    page = _show(HistoryPage(archive, now=NOW, zone=UTC_ZONE))

    def playback_for(session_id: str) -> SessionPlayback | None:
        if archive.audio_deletion_pending(session_id):
            return None
        audio = clip_store.session_audio(session_id)
        return SessionPlayback(audio, None, lambda *_: None) if audio else None  # type: ignore[arg-type]

    page.playback_for = playback_for
    try:
        # Multi-select all 3, delete, then Ctrl+Z undo: s2's audio must STAY blocked.
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        _handle_confirm_dialog(confirm=True)
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        assert archive.list_sessions() == []

        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert {h.id for h in archive.list_sessions()} == {"s1", "s2", "s3"}
        assert archive.audio_deletion_pending("s2") is True
        assert archive.audio_deletion_pending("s1") is False
        assert archive.audio_deletion_pending("s3") is False
        assert page.open_session("s2")
        assert page.session is not None and page.session.playback is None
        page.session.close()
        _flush()

        # Also verify a failed DB delete on s3 does not clear s2's audio block.
        archive._db.execute(
            "CREATE TEMP TRIGGER block_s3 BEFORE DELETE ON sessions "
            "WHEN OLD.id = 's3' BEGIN SELECT RAISE(ABORT, 'blocked'); END"
        )
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        QApplication.processEvents()
        _handle_confirm_dialog(confirm=True)
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        assert {h.id for h in archive.list_sessions()} == {"s1", "s2", "s3"}
        assert archive.audio_deletion_pending("s2") is True
        assert page.open_session("s2")
        assert page.session is not None and page.session.playback is None
        page.session.close()
        _flush()

        # And a failed audio recording deletion after Undo expires stays blocked.
        archive._db.execute("DROP TRIGGER block_s3")
        with closing(sqlite3.connect(clip_store.path)) as db:
            db.execute(
                "CREATE TRIGGER deny_clip_delete BEFORE DELETE ON recordings "
                "BEGIN SELECT RAISE(ABORT, 'locked'); END"
            )
            db.commit()

        failed_audio: list[str] = []

        def finish_deleted(sid: str) -> None:
            try:
                clip_store.discard_session(sid)
                archive.complete_audio_deletion(sid)
            except sqlite3.Error:
                failed_audio.append(sid)

        page.finish_deleted_recording = finish_deleted
        _click_row(page, "s1")
        _handle_confirm_dialog(confirm=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        hide_toast()
        _flush()
        assert failed_audio == ["s1"]
        assert archive.audio_deletion_pending("s1") is True
        assert page.playback_for("s1") is None
    finally:
        hide_toast()
        page.close()
        archive.close()


def test_undo_toast_and_learner_tools_restore_batch_and_new_delete_finalizes_clips(
    qapp: QApplication, tmp_path: Path
) -> None:
    """Production `learner=LearningTools(...)` path + Undo toast + supersede cleanup."""
    archive = _archive(tmp_path)
    for idx, sid in enumerate(("s1", "s2", "s3", "s4"), start=1):
        _add_session(archive, sid, idx * 2, f"Session {idx}", line_text=f"word {idx}")
    learning_store = SqliteLearningStore(tmp_path / "learning.sqlite")
    vocab = Vocabulary(learning_store, lambda _entry, _scheme: None, "en", lambda: NOW)
    clip_store = ClipStore(tmp_path / "clips.sqlite")
    clips = ClipRecorder(clip_store)
    vocab.sentence_clips = clips
    learner = LearningTools(vocab, EnglishDictionary(english_sample()), pack="en")
    saved = {
        sid: vocab.save_sentence(
            [SentencePart(f"word {idx}", f"tr {idx}")],
            f"word {idx}",
            f"tr {idx}",
            session_id=sid,
            line_number=1,
        )
        for idx, sid in enumerate(("s1", "s2", "s3"), start=1)
    }
    for sid, sent in saved.items():
        clip_store.append(
            Recording(sent.id, sid, 1.0, ClipMode.SENTENCE, "Player", 0),
            [(0, flac(PCM))],
        )
    # Wired like main/__init__.py: learner=tools, without vocabulary=kwarg.
    page = _show(HistoryPage(archive, learner=learner, now=NOW, zone=UTC_ZONE))
    try:
        _click_row(page, "s1")
        _click_row(page, "s2", Qt.KeyboardModifier.ControlModifier)
        _click_row(page, "s3", Qt.KeyboardModifier.ControlModifier)
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        clips.drain()
        assert {h.id for h in archive.list_sessions()} == {"s4"}
        assert all(vocab.sentence(s.id) is None for s in saved.values())

        # Clicking the existing Undo toast restores the whole batch.
        toast = current_toast()
        assert toast is not None and "3" in toast.text()
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        _flush()
        clips.drain()
        assert {h.id for h in archive.list_sessions()} == {"s1", "s2", "s3", "s4"}
        assert all(vocab.sentence(s.id) is not None for s in saved.values())
        assert all(clip_store.has(s.id) for s in saved.values())

        # A subsequent delete finalizes the earlier pending Undo's sentence clips.
        _click_row(page, "s1")
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        _click_row(page, "s4")
        _handle_confirm_dialog(confirm=True, delete_saved=False)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        clips.drain()
        # Ctrl+Z now restores ONLY s4 (latest delete), never the superseded s1.
        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        clips.drain()
        assert archive.get_session("s4") is not None
        assert archive.get_session("s1") is None
        assert vocab.sentence(saved["s1"].id) is None
        assert not clip_store.has(saved["s1"].id)
    finally:
        hide_toast()
        page.close()
        clips.close()
        learning_store.close()
        archive.close()


def test_history_delete_undo_window_uses_five_second_undo_toast(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3213/3196 F3: History delete Undo uses UNDO_TOAST_SEC (5.0 s) and does not finalize at 1.6 s."""
    archive = _archive(tmp_path)
    _add_session(archive, "s1", 2, "Session 1", line_text="uno")
    learning_store = SqliteLearningStore(tmp_path / "learning.sqlite")
    vocab = Vocabulary(learning_store, lambda _entry, _scheme: None, "es", lambda: NOW)
    clip_store = ClipStore(tmp_path / "clips.sqlite")
    clips = ClipRecorder(clip_store)
    vocab.sentence_clips = clips
    saved = vocab.save_sentence(
        [SentencePart("uno", "one")], "uno", "one", session_id="s1", line_number=1
    )
    clip_store.append(
        Recording(saved.id, "s1", 1.0, ClipMode.SENTENCE, "Video Player", 0),
        [(0, flac(PCM))],
    )
    finished_audio: list[str] = []
    page = _show(HistoryPage(archive, vocabulary=vocab, now=NOW, zone=UTC_ZONE))
    page.finish_deleted_recording = finished_audio.append
    try:
        # Delete s1 via real Delete key and check toast duration + survival past 1.6 s.
        _click_row(page, "s1")
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        clips.drain()

        toast = current_toast()
        assert toast is not None and toast.isVisible()
        expected_holds = {
            round(UNDO_TOAST_SEC.value * 1000),
            round((UNDO_TOAST_SEC.value - toast._fade_sec) * 1000),
        }
        assert toast._hold.interval() in expected_holds

        QTest.qWait(1650)
        _flush()
        assert current_toast() is toast and toast.isVisible()
        assert finished_audio == []

        # Ctrl+Z after 1.65 s still restores session, saved sentence, and clip.
        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        clips.drain()
        assert archive.get_session("s1") is not None
        assert vocab.sentence(saved.id) is not None
        assert clip_store.has(saved.id)

        # Replaced toast: check_replaced_toast fallback also waits for UNDO_TOAST_SEC (not 1.5 s).
        _click_row(page, "s1")
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        show_toast("Other notice", page, duration=10.0)
        QTest.qWait(1650)
        _flush()
        assert finished_audio == []

        deadline = time.monotonic() + UNDO_TOAST_SEC.value + 2.0
        while not finished_audio and time.monotonic() < deadline:
            QTest.qWait(50)
        clips.drain()
        assert finished_audio == ["s1"]
        assert not clip_store.has(saved.id)
    finally:
        hide_toast()
        page.close()
        clips.close()
        learning_store.close()
        archive.close()


def test_never_delete_existing_finalizes_pending_undo_and_prevents_ctrl_z_resurrection(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3213/3196 F2: KeepFor.NEVER -> Delete them closes pending Undo so Ctrl+Z cannot resurrect."""
    archive = _archive(tmp_path)
    _add_session(archive, "s1", 2, "Unkept 1", keep=False, line_text="uno")
    _add_session(archive, "s2", 4, "Unkept 2", keep=False, line_text="dos")
    _add_session(archive, "kept", 6, "Kept", keep=True, line_text="tres")
    learning_store = SqliteLearningStore(tmp_path / "learning.sqlite")
    vocab = Vocabulary(learning_store, lambda _entry, _scheme: None, "es", lambda: NOW)
    clip_store = ClipStore(tmp_path / "clips.sqlite")
    clips = ClipRecorder(clip_store)
    vocab.sentence_clips = clips
    s1_saved = vocab.save_sentence(
        [SentencePart("uno", "one")], "uno", "one", session_id="s1", line_number=1
    )
    clip_store.append(
        Recording(s1_saved.id, "s1", 1.0, ClipMode.SENTENCE, "Video Player", 0),
        [(0, flac(PCM))],
    )
    finished_audio: list[str] = []
    page = _show(HistoryPage(archive, vocabulary=vocab, now=NOW, zone=UTC_ZONE))
    page.finish_deleted_recording = finished_audio.append
    try:
        # Delete unkept s1 with saved sentences ticked -> Undo is open.
        _click_row(page, "s1")
        _handle_confirm_dialog(confirm=True, delete_saved=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        clips.drain()
        assert archive.get_session("s1") is None
        toast = current_toast()
        assert toast is not None and toast.isVisible()
        assert finished_audio == []

        # Switch to KeepFor.NEVER and click "Delete them".
        page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
        _flush()
        assert page.keep_question.isVisibleTo(page)
        QTest.mouseClick(page.delete_existing, Qt.MouseButton.LeftButton)
        _flush()
        clips.drain()

        assert archive.rules.keep_for is KeepFor.NEVER
        assert {h.id for h in archive.list_sessions()} == {"kept"}
        assert current_toast() is None
        assert finished_audio == ["s1"]
        assert not clip_store.has(s1_saved.id)

        # Ctrl+Z must NOT resurrect s1 into a KeepFor.NEVER archive.
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert {h.id for h in archive.list_sessions()} == {"kept"}
        assert archive.get_session("s1") is None
        assert vocab.sentence(s1_saved.id) is None
        assert page.undo_delete() is False

        # Async prepare_delete_existing path also finalizes pending Undo immediately.
        page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.FOREVER))
        _flush()
        _add_session(archive, "s3", 8, "Unkept 3", keep=False)
        _add_session(archive, "s4", 10, "Unkept 4", keep=False)
        page.refresh()
        pending: Future[bool] = Future()
        page.prepare_delete_existing = lambda: pending

        _click_row(page, "s3")
        _handle_confirm_dialog(confirm=True)
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Delete)
        _flush()
        assert archive.get_session("s3") is None
        assert current_toast() is not None

        page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
        _flush()
        QTest.mouseClick(page.delete_existing, Qt.MouseButton.LeftButton)
        _flush()
        assert finished_audio == ["s1", "s3"]
        assert current_toast() is None
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert archive.get_session("s3") is None

        archive.delete_unkept_sessions()
        pending.set_result(True)
        _flush()
        assert {h.id for h in archive.list_sessions()} == {"kept"}
    finally:
        hide_toast()
        page.close()
        clips.close()
        learning_store.close()
        archive.close()


def test_delete_filtered_out_session_from_session_page_falls_back_to_archive_and_protects_live(
    qapp: QApplication, tmp_path: Path
) -> None:
    """3213/3196 F4: Deleting a filtered-out session resolves via archive + overlaps and protects live."""
    archive = _archive(tmp_path)
    _add_session(archive, "s1", 2, "Alpha visible", line_text="alpha")
    _add_session(archive, "s2", 4, "Beta hidden", line_text="beta")
    # Overlapping group (g1, g2) sharing the same [start, end) interval.
    _add_session(archive, "g1", 6, "Gamma one", line_text="gamma")
    _add_session(archive, "g2", 6, "Gamma two", line_text="gamma")
    _add_session(archive, "live-hidden", 1, "Delta live", live=True, line_text="delta")
    page = _show(
        HistoryPage(
            archive,
            is_live=lambda sid: sid == "live-hidden",
            now=NOW,
            zone=UTC_ZONE,
        )
    )
    try:
        # Filter History to "Alpha" so s2, g1, g2, live-hidden are absent from _members.
        page.search.setText("Alpha")
        _flush()
        assert set(page._members) == {"s1"}

        # Open filtered-out s2 and trigger SessionPage's real More -> Delete session action.
        assert page.open_session("s2")
        assert page.session is not None
        captured: list[dict[str, object]] = []
        _handle_confirm_dialog(confirm=True, captured=captured)
        menu = page.session.more_menu()
        delete_action = next(
            action for action in menu.actions() if "Delete session" in action.text()
        )
        delete_action.trigger()
        _flush()

        _assert_confirm_dialog(captured, "Delete this session?")
        assert archive.get_session("s2") is None
        assert page.session is None
        assert current_toast() is not None

        # Ctrl+Z restores s2 cleanly.
        page.list.setFocus()
        QTest.keyClick(page.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        _flush()
        assert archive.get_session("s2") is not None

        # Grouped overlapping sessions (g1, g2) resolve together when filtered out.
        captured.clear()
        _handle_confirm_dialog(confirm=True, captured=captured)
        page.delete_sessions(("g1",))
        _flush()
        _assert_confirm_dialog(captured, "Delete 2 sessions?")
        assert archive.get_session("g1") is None
        assert archive.get_session("g2") is None
        hide_toast()

        # Live filtered-out session remains protected.
        captured.clear()
        page.delete_sessions(("live-hidden",))
        _flush()
        assert captured == []
        assert archive.get_session("live-hidden") is not None
        assert "live" in toast_text().lower()
    finally:
        hide_toast()
        page.close()
        archive.close()
