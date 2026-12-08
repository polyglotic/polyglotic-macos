import re
import sqlite3
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest
from PySide6.QtCore import QByteArray, QLocale, Qt, QTime, QTimeZone
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFileDialog, QLabel, QLineEdit, QWidget

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.learning.saved_words import SavedWord
from polyglotic_desktop.core.learning.sentences import SavedSentence
from polyglotic_desktop.core.listening.timing import VAD_SAMPLE_RATE
from polyglotic_desktop.core.shared import EntryId
from polyglotic_desktop.platform.clip_recorder import ClipRecorder
from polyglotic_desktop.platform.clip_store import ClipStore, flac
from polyglotic_desktop.ports.clips import ClipMode, Recording
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.os_words import pc_or_mac
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.session_playback import SessionPlayback
from polyglotic_desktop.ui_next.toast import current_toast


def _archive(tmp_path):
    return SqliteHistory(
        tmp_path / "history.db",
        rules=Retention(KeepFor.FOREVER),
        now=datetime(2026, 11, 29, tzinfo=UTC),
    )


def _header(*, keep=True):
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    return SessionHeader(
        "one",
        start.isoformat(),
        (start + timedelta(minutes=4)).isoformat(),
        "video",
        "player",
        "es,en",
        "Lesson",
        "a useful note",
        keep,
        "greeting",
    )


def test_unedited_search_hit_is_not_labelled_as_heard(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola", "hello")]
    )
    page = HistoryPage(archive)
    page.search.setText("hola")
    assert not page.search_match.isVisibleTo(page)


def test_not_kept_session_has_no_transcript(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header(keep=False)
    archive.add_session(header)
    page = SessionPage(archive, header)
    assert page.transcript.count() == 0
    assert page.status.text() == "This session wasn't kept"


def test_history_gate_controls_sidebar_and_page(qapp, tmp_path):
    archive = _archive(tmp_path)
    off = MainWindow(QAction("Quit"))
    off.add_history_page(HistoryPage(archive), history_kept=False)
    assert "history" not in off.pages and "history" not in off.nav_buttons
    on = MainWindow(QAction("Quit"))
    on.add_history_page(HistoryPage(archive), history_kept=True)
    assert "history" in on.pages and "history" in on.nav_buttons


@pytest.mark.parametrize("aligned", [False, True], ids=["legacy", "late-start"])
def test_reopened_session_plays_and_seeks_across_a_gap(
    qapp, tmp_path, monkeypatch, aligned
):
    from collections.abc import Callable

    from polyglotic_desktop.ports.speaker import Ended, LocalPlayback, Sounding, Voice

    class Speaker:
        load: LocalPlayback
        ended: Ended

        def play_clip(
            self,
            load: LocalPlayback,
            sounding: Sounding,
            ended: Ended,
            fallback: tuple[str, Voice] | None = None,
        ) -> None:
            self.load, self.ended = load, ended

    rate = VAD_SAMPLE_RATE
    path = tmp_path / "audio-clips.sqlite"
    store = ClipStore(path)
    recorder = ClipRecorder(store, clock=lambda: 100)
    recorder.start(
        "app",
        "Video",
        ClipMode.SESSION,
        session_id="one",
        session_origin=98 if aligned else None,
    )
    recorder.frame("app", 100, np.full(rate, 0.25, dtype=np.float32))
    recorder.frame("app", 110, np.full(rate, -0.25, dtype=np.float32))
    recorder.close()
    store.append(
        Recording("saved", "text", 1, ClipMode.SENTENCE, "Video", 0),
        [(100 * rate, flac(np.ones(rate, dtype=np.int16)))],
    )

    archive = _archive(tmp_path)
    header = _header()
    text_only = replace(header, id="text", title="Text only")
    archive.add_lines(
        header,
        [
            SessionLine(
                "one", 1, header.started_at, "hola", "hello", start_ms=2000, end_ms=3000
            ),
            SessionLine(
                "one",
                2,
                header.started_at,
                "sin audio",
                "no audio",
                start_ms=5000,
                end_ms=6000,
            ),
            SessionLine(
                "one",
                3,
                header.started_at,
                "adiós",
                "goodbye",
                start_ms=12000,
                end_ms=13000,
            ),
        ],
    )
    archive.add_lines(
        text_only, [SessionLine("text", 1, header.started_at, "hola", "hello")]
    )
    archive.close()

    archive = _archive(tmp_path)
    store = ClipStore(path)
    speaker = Speaker()
    page = HistoryPage(archive)
    hush: Callable[[float, float], None] = lambda start, duration: None

    def playback_for(session_id: str) -> SessionPlayback | None:
        audio = store.session_audio(session_id)
        return SessionPlayback(audio, speaker, hush) if audio else None

    page.playback_for = playback_for
    # Put the second recorded line beyond the first viewport without a large fixture.
    monkeypatch.setattr(SessionPage, "WINDOW_LINES", 2)
    offset = 2000 if aligned else 0
    playing_role = Qt.ItemDataRole.UserRole + 2
    try:
        assert page.open_session("one")
        session = page.session
        assert session is not None
        player = session.playback
        assert player is not None
        assert player.timeline.maximum() == 11_000 + offset
        assert [label.text() for label in player.findChildren(QLabel)] == [
            "0:00",
            "0:13" if aligned else "0:11",
            "Gaps not recorded",
        ]
        player.play.click()
        first = speaker.load()
        old_ended = speaker.ended
        pcm, sample_rate = next(first)
        assert sample_rate == rate
        assert np.all(np.frombuffer(pcm, dtype="<i2") == 8192)
        assert bool(session.transcript.item(0).data(playing_role)) == aligned

        player.timeline.setValue(5000 + offset)
        old_ended(False)
        assert player.play.text() == "Pause"
        assert next(first, None) is None
        second = speaker.load()
        pcm, _ = next(second)
        assert player.timeline.value() == 10_000 + offset
        assert np.all(np.frombuffer(pcm, dtype="<i2") == -8192)
        if aligned:
            last = session.transcript.item(session.transcript.count() - 1)
            assert last.data(Qt.ItemDataRole.UserRole)[2] == 3
            assert last.data(playing_role)
            assert [player.speed.itemText(i) for i in range(player.speed.count())] == [
                "0.5×",
                "0.75×",
                "1×",
                "1.25×",
                "1.5×",
                "2×",
            ]
            player.speed.setCurrentIndex(player.speed.findData(2.0))
            faster = speaker.load()
            assert next(second, None) is None
            assert sum(len(pcm) for pcm, _ in faster) == rate
            assert player.timeline.value() == 13000
            player.play.click()
            assert not last.data(playing_role)
            session.transcript.setCurrentItem(last)
            session.edit_line.click()
            session.editor_original.setText("hasta luego")
            session.save_edit.click()
            player.timeline.setValue(2000)
            for number, expected, button in (
                (2, 2000, "Play"),
                (1, 2000, "Pause"),
                (3, 12000, "Pause"),
            ):
                assert session.open_at_line(number)
                item = session.transcript.currentItem()
                QTest.mouseClick(
                    session.transcript.viewport(),
                    Qt.MouseButton.LeftButton,
                    pos=session.transcript.visualItemRect(item).center(),
                )
                assert player.timeline.value() == expected
                assert player.play.text() == button

        assert page.open_session("text")
        assert next(second, None) is None
        assert page.session is not None and page.session.playback is None
        assert store.has("saved")
    finally:
        page.close()
        archive.close()


@pytest.mark.parametrize(("window_lines", "jump_to"), [(12, 12), (1_000, 850)])
def test_playback_follow_keeps_the_playing_row_at_a_page_edge(
    qapp, tmp_path, monkeypatch, window_lines, jump_to
):
    monkeypatch.setattr(SessionPage, "WINDOW_LINES", window_lines)
    archive = _archive(tmp_path)
    header = _header()
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                number,
                header.started_at,
                f"caption {number}",
                "translation",
                start_ms=(number - 1) * 1000,
                end_ms=number * 1000,
            )
            for number in range(1, window_lines + 14)
        ],
    )
    page = SessionPage(archive, header)
    page.resize(480, 420)
    page.show()
    qapp.processEvents()
    try:
        assert page.transcript.verticalScrollBar().maximum() > 0
        for number in (jump_to, window_lines + 1):
            page._follow_playback(number * 1000 - 500)
            qapp.processEvents()
            playing = [
                item
                for row in range(page.transcript.count())
                if (item := page.transcript.item(row)).data(
                    Qt.ItemDataRole.UserRole + 2
                )
            ]
            assert [item.data(Qt.ItemDataRole.UserRole)[2] for item in playing] == [
                number
            ]
            assert (
                page.transcript.viewport()
                .rect()
                .intersects(page.transcript.visualItemRect(playing[0]))
            )
    finally:
        page.close()
        archive.close()


def test_a_narrow_transcript_wraps_both_languages(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_lines(
        header,
        [
            SessionLine(header.id, 1, header.started_at, "Hola.", "Hello."),
            SessionLine(
                header.id,
                2,
                header.started_at,
                "Cada país tiene leyes diferentes. " * 5,
                "Every country has different laws. " * 5,
            ),
        ],
    )
    page = SessionPage(archive, header)
    page.resize(480, 420)
    page.show()
    qapp.processEvents()
    try:
        lines = page.transcript
        short, long = (lines.visualItemRect(lines.item(row)) for row in range(2))
        assert long.height() > short.height() * 2
        assert lines.horizontalScrollBar().maximum() == 0
        page.resize(950, 420)
        qapp.processEvents()
        assert lines.visualItemRect(lines.item(1)).height() < long.height()
    finally:
        page.close()
        archive.close()


def test_save_as_exports_the_whole_kept_transcript_with_edits(
    qapp, tmp_path, monkeypatch
):
    monkeypatch.setattr(SessionPage, "WINDOW_LINES", 2)
    archive = _archive(tmp_path)
    header = _header()
    archive.add_lines(
        header,
        [
            SessionLine(header.id, number, header.started_at, original, translated)
            for number, (original, translated) in enumerate(
                (("hola", "hello"), ("uno", "one"), ("adiós", "bye"))
            )
        ],
    )
    archive.edit_line(header.id, 2, "hasta luego", "see you", header.started_at)
    target = tmp_path / "transcript.txt"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName", lambda *args: (str(target), "*.txt")
    )
    page = HistoryPage(archive)
    try:
        assert page.open_session(header.id)
        session = page.session
        assert session is not None and session.transcript.count() == 2
        session.save_button.click()
        exported = target.read_text(encoding="utf-8")
        assert "hola\nhello" in exported and "uno\none" in exported
        assert "hasta luego\nsee you" in exported
        assert "adiós" not in exported
    finally:
        page.close()
        archive.close()


@pytest.mark.parametrize("kept", [False, True])
def test_row_has_all_details_and_file_backed_rename_delete_undo(qapp, tmp_path, kept):
    archive = _archive(tmp_path)
    header = replace(_header(keep=kept), clock_origin_at=_header().started_at)
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                "one",
                1,
                header.started_at,
                "hola",
                "hello",
                spoken_language="es",
                by_you=True,
                source_id="speaker",
                start_ms=120,
                end_ms=640,
                words_json='["hola"]',
                links_json='["word-hola"]',
            ),
            SessionLine("one", 2, header.started_at, "adios", "goodbye", "inline fix"),
        ],
    )
    archive.edit_line("one", 1, "buenas", "hi", header.started_at)
    archive.mark_heard("word-hola", "one", 1, header.started_at)
    page = HistoryPage(archive, zone=QTimeZone.utc())
    row = page.list.item(1)
    assert row.text().split(" · ") == [
        QLocale().toString(QTime(12, 0), QLocale.FormatType.ShortFormat),
        "Lesson",
        "player",
        "4 min",
        "Spanish, English",
    ]
    assert "0 saved" not in row.text()
    assert "0 new words" not in row.text()

    page.list.setCurrentItem(row)
    page.rename_current()
    editor = page.list.findChild(QLineEdit)
    assert editor is not None
    assert row.sizeHint().height() >= editor.sizeHint().height()
    row.setText("Renamed lesson")
    assert archive.list_sessions()[0].title == "Renamed lesson"
    archive.add_mark(SessionMark("one", 1, "word", "saved-hola", 0, 4))

    page.list.setCurrentRow(1)
    page.delete.click()
    assert archive.list_sessions() == []
    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    assert archive.list_sessions()[0].title == "Renamed lesson"
    assert archive.open_at("one", 0)[0].original == "hola"
    archive.close()
    archive = _archive(tmp_path)
    restored = archive.open_at("one", 0)
    assert [(line.number, line.edited, line.edited_original) for line in restored] == [
        (1, None, "buenas"),
        (2, "inline fix", None),
    ]
    assert archive.search_lines("buenas")[0].number == 1
    assert archive.marks("one") == [SessionMark("one", 1, "word", "saved-hola", 0, 4)]
    assert archive.heard_in("word-hola")[0].line.number == 1
    assert (
        restored[0].spoken_language,
        restored[0].by_you,
        restored[0].source_id,
        restored[0].start_ms,
        restored[0].end_ms,
        restored[0].words_json,
        restored[0].links_json,
    ) == ("es", True, "speaker", 120, 640, '["hola"]', '["word-hola"]')
    reopened = archive.get_session("one")
    assert reopened is not None and reopened.clock_origin_at == header.clock_origin_at
    assert reopened.keep is kept
    archive.close()


def test_delete_undo_restores_the_tail_beyond_one_hundred_thousand_lines(
    qapp, tmp_path
):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                "one",
                number,
                header.started_at,
                f"original {number}",
                f"meaning {number}",
            )
            for number in range(1, 100_002)
        ],
    )
    archive.close()

    archive = _archive(tmp_path)
    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    page.delete.click()
    assert archive.list_sessions() == []
    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    archive.close()

    archive = _archive(tmp_path)
    restored = archive.open_at("one", 0, limit=-1)
    assert len(restored) == 100_001
    assert restored[-1] == SessionLine(
        "one", 100_001, header.started_at, "original 100001", "meaning 100001"
    )
    archive.close()


def test_delete_undo_rolls_back_on_dependent_insert_failure(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola", "hello")]
    )
    archive.add_mark(SessionMark("one", 1, "word", "saved-hola", 0, 4))
    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    archive._db.execute("PRAGMA busy_timeout = 0")
    writer = sqlite3.connect(tmp_path / "history.db")
    try:
        writer.execute("BEGIN IMMEDIATE")
        page.delete.click()
        assert archive.get_session("one") is not None
        assert archive.open_at("one", 0)[0].original == "hola"
        assert page.delete.isEnabled()
    finally:
        writer.close()
    page.delete.click()
    assert archive.get_session("one") is None
    writer = sqlite3.connect(tmp_path / "history.db")
    try:
        writer.execute("BEGIN IMMEDIATE")
        toast = current_toast()
        assert toast is not None
        QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
        assert archive.list_sessions() == []
        assert current_toast() is not None
    finally:
        writer.close()

    archive._db.execute(
        "CREATE TEMP TRIGGER fail_restored_mark BEFORE INSERT ON marks "
        "BEGIN SELECT RAISE(FAIL, 'synthetic mark failure'); END"
    )

    toast = current_toast()
    assert toast is not None
    QTest.mouseClick(toast, Qt.MouseButton.LeftButton)
    reader = sqlite3.connect(tmp_path / "history.db")
    assert reader.execute("SELECT * FROM sessions").fetchall() == []
    assert reader.execute("SELECT * FROM lines").fetchall() == []
    assert reader.execute("SELECT * FROM marks").fetchall() == []
    reader.close()
    retry = current_toast()
    assert retry is not None

    archive._db.execute("DROP TRIGGER fail_restored_mark")
    QTest.mouseClick(retry, Qt.MouseButton.LeftButton)
    page.close()
    page.deleteLater()
    qapp.processEvents()
    archive.close()
    archive = _archive(tmp_path)
    assert archive.open_at("one", 0)[0].original == "hola"
    assert archive.marks("one") == [SessionMark("one", 1, "word", "saved-hola", 0, 4)]

    # A reused durable ID is never overwritten, and the failed payload can
    # still be retried after the conflict is removed.
    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    page.delete.click()
    surviving = replace(header, title="Surviving conflict", notes="do not replace")
    archive.add_session(surviving)
    conflict_retry = current_toast()
    assert conflict_retry is not None
    QTest.mouseClick(conflict_retry, Qt.MouseButton.LeftButton)
    assert archive.list_sessions()[0].title == "Surviving conflict"
    archive.delete_session("one")
    final_retry = current_toast()
    assert final_retry is not None
    QTest.mouseClick(final_retry, Qt.MouseButton.LeftButton)
    assert archive.open_at("one", 0)[0].original == "hola"
    assert current_toast() is None
    page.close()
    page.deleteLater()
    qapp.processEvents()
    archive.close()


def test_delete_is_final_when_toast_expires_and_keep_follows_setting(qapp, tmp_path):
    archive = _archive(tmp_path)
    archive.add_session(_header(keep=False))
    page = HistoryPage(archive)
    page.list.setCurrentRow(1)
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    assert not page.keep.isVisibleTo(page)
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.FOREVER))
    assert not page.keep.isVisibleTo(page)
    page.keep_current()
    assert archive.list_sessions()[0].keep
    page.list.setCurrentRow(1)
    page.delete_current()
    toast = current_toast()
    assert toast is not None
    toast.dismiss()
    assert archive.list_sessions() == []


def test_dont_keep_can_delete_unkept_sessions_but_preserves_marked_keep(qapp, tmp_path):
    archive = _archive(tmp_path)
    ordinary = _header(keep=False)
    marked = SessionHeader(
        "marked",
        ordinary.started_at,
        ordinary.ended_at,
        ordinary.app_category,
        ordinary.source_id,
        ordinary.languages,
        "Marked",
        "",
        True,
    )
    archive.add_session(ordinary)
    for number in range(1_001):
        archive.add_session(replace(ordinary, id=f"ordinary-{number}"))
    archive.add_session(marked)
    page = HistoryPage(archive)

    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    assert page.keep_question.isVisibleTo(page)
    page.delete_existing.click()

    assert [item.id for item in archive.list_sessions()] == ["marked"]
    assert archive.rules.keep_for is KeepFor.NEVER


def test_dont_keep_can_leave_existing_sessions_and_empty_archive_asks_nothing(
    qapp, tmp_path
):
    archive = _archive(tmp_path)
    archive.add_session(_header(keep=False))
    page = HistoryPage(archive)
    page.keep_for.setCurrentIndex(page.keep_for.findData(KeepFor.NEVER))
    page.keep_existing.click()
    assert [item.id for item in archive.list_sessions()] == ["one"]
    assert archive.rules.keep_for is KeepFor.NEVER

    (tmp_path / "empty").mkdir()
    empty = _archive(tmp_path / "empty")
    empty_page = HistoryPage(empty)
    empty_page.keep_for.setCurrentIndex(empty_page.keep_for.findData(KeepFor.NEVER))
    assert not empty_page.keep_question.isVisibleTo(empty_page)
    assert empty.rules.keep_for is KeepFor.NEVER


@pytest.mark.parametrize("is_mac", [False, True], ids=["pc", "mac"])
def test_history_space_line_refreshes_after_sessions_are_added_and_deleted(
    qapp, tmp_path, monkeypatch, is_mac
):
    monkeypatch.setattr("polyglotic_desktop.os_words.on_a_mac", lambda: is_mac)
    archive = _archive(tmp_path)
    page = HistoryPage(archive)
    assert page.space.text() == (
        pc_or_mac(
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this PC",
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this Mac",
        )
    )
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("one", number, header.started_at, "x" * 500, "made up")
            for number in range(1, 80)
        ],
    )
    page.refresh()
    assert page.space.text() == (
        pc_or_mac(
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this PC",
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this Mac",
        )
    )
    archive.delete_session("one")
    page.refresh()
    assert page.space.text() == (
        pc_or_mac(
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this PC",
            f"The transcript database uses {page._formatted_size(archive.space_used())} on this Mac",
        )
    )
    assert page.keep_for.itemText(0) == "Until you delete them"


def test_session_saved_list_suggestion_notes_and_key_words_persist(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola amiga", "hello")]
    )
    archive.add_mark(SessionMark("one", 1, "word", "hola", 0, 4))
    page = SessionPage(archive, header)
    assert page.saved.item(0).text() == "hola"
    assert page.new_words.isHidden()
    page.notes.setPlainText("remember this")
    page.keep_suggested.click()
    kept = archive.list_sessions()[0]
    assert kept.notes == "remember this"
    assert kept.key_words == "greeting, hola"


def test_session_lists_learning_sentences_and_words(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola amiga", "hello")]
    )
    at = datetime.fromisoformat(header.started_at)
    sentences = [
        SavedSentence("first", "hola", "hello", (), "saved", at),
        SavedSentence("second", "amiga", "friend", (), "saved", at),
    ]
    words = [SavedWord(EntryId("hola"), "hola", "", "", "hello", "saved", "", "", at)]

    page = SessionPage(archive, header, saved_sentences=sentences, new_words=words)

    assert [page.saved.item(n).text() for n in range(page.saved.count())] == [
        "hola\nhello",
        "amiga\nfriend",
    ]
    assert page.new_words.item(0).text() == "hola"
    assert not page.new_words.isHidden()
    assert page.new_words.maximumHeight() <= page.height() // 3


def test_saved_marks_refresh_from_learning_lines_after_save_and_unsave(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [SessionLine("one", n, header.started_at, f"line {n}", "") for n in range(3)],
    )
    saved = [1]
    page = SessionPage(archive, header, saved_lines=lambda _session: saved)
    assert page._marked_lines == (1,)
    assert page.transcript.item(1).data(Qt.ItemDataRole.UserRole + 1)
    saved[:] = [2]
    page.refresh_saved_marks()
    assert page._marked_lines == (2,)
    assert not page.transcript.item(1).data(Qt.ItemDataRole.UserRole + 1)
    assert page.transcript.item(2).data(Qt.ItemDataRole.UserRole + 1)


def test_archived_transcript_reaches_past_old_cap_with_a_bounded_window(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive._db.execute(
        "WITH RECURSIVE numbers(n) AS (VALUES(0) UNION ALL SELECT n+1 FROM numbers"
        " WHERE n<100002) INSERT INTO lines(session_id, number, at, original,"
        " translation, edited) SELECT 'one', n, ?, CASE WHEN n=1 THEN 'École'"
        " WHEN n=2 THEN 'Straße' WHEN n<=1002 THEN 'repeated hit ' || n"
        " WHEN n=100002 THEN 'repeated hit distinct last marker'"
        " ELSE 'ordinary line ' || n END, 'meaning', NULL FROM numbers"
        " WHERE n NOT IN (49999, 50000)",
        (header.started_at,),
    )
    archive._db.commit()
    # Re-presenting the first durable row makes the adapter verify and seal the
    # synthetic prewritten archive exactly as a reopened production archive.
    archive.add_lines(
        header,
        [SessionLine("one", 0, header.started_at, "ordinary line 0", "meaning")],
    )

    page = HistoryPage(archive)
    materialized: list[int] = []
    original_after = archive.lines_after
    original_before = archive.lines_before

    def counted_after(*args, **kwargs):
        rows = original_after(*args, **kwargs)
        materialized.append(len(rows))
        return rows

    def counted_before(*args, **kwargs):
        rows = original_before(*args, **kwargs)
        materialized.append(len(rows))
        return rows

    archive.lines_after = counted_after
    archive.lines_before = counted_before
    assert page.open_session("one")
    session = page.session
    assert session is not None
    page.resize(900, 700)
    page.show()
    qapp.processEvents()
    assert session.transcript.count() == session.WINDOW_LINES
    first_page_last = session._lines[-1].number
    bar = session.transcript.verticalScrollBar()
    bar.setValue(bar.maximum())
    assert session._lines[0].number > first_page_last
    assert session.open_at_line(0)
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)[2] == 0
    # Reopen from History to walk complete pages into the one-row tail.
    assert page.open_session("one")
    session = page.session
    assert session is not None
    bar = session.transcript.verticalScrollBar()
    qapp.processEvents()
    for _ in range(100_001 // session.WINDOW_LINES + 1):
        last = session._lines[-1].number
        if last == 100002:
            break
        bar.setValue(bar.maximum())
        assert session._lines[-1].number > last
    assert session._lines[-1].number == 100002
    assert session.transcript.count() == 1
    qapp.processEvents()
    assert bar.minimum() == bar.maximum()
    short_page_first = session._lines[0].number
    QTest.keyClick(session.transcript, Qt.Key.Key_PageUp)
    assert session._lines[-1].number < short_page_first
    session.find_box.setText("distinct last marker")
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)[2] == 100002
    assert session.transcript.count() <= session.WINDOW_LINES
    session.find_box.setText("repeated hit")
    assert session.count.text() == "1002 lines"
    assert session._found_key == 0
    session._find_next()
    assert session._found_key == 3
    session.find_box.setText("école")
    assert session._found_key == 1
    session.find_box.setText("STRASSE")
    assert session._found_key == 2
    assert session.open_at_line(50001)
    selected = session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)[2]
    assert not session.open_at_line(50000)
    assert (
        session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)[2] == selected
    )
    assert max(materialized) <= session.WINDOW_LINES


@pytest.mark.parametrize("line", [None, 3])
@pytest.mark.parametrize("protected", [False, True], ids=["ordinary", "protected"])
def test_app_window_opens_session_inside_history_and_keeps_history_selected(
    qapp, tmp_path, line, protected
):
    archive = _archive(tmp_path)
    header = _header(keep=protected)
    zone = QTimeZone.fromSecondsAheadOfUtc(10 * 60 * 60)
    fixed_at = datetime(2026, 11, 29, 11, 7, tzinfo=UTC)
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                "one",
                n,
                (fixed_at + timedelta(minutes=n)).isoformat(),
                f"line {n}",
                f"meaning {n}",
            )
            for n in range(4)
        ],
    )
    history = HistoryPage(archive, zone=zone)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", QWidget())
    window.add_history_page(history, history_kept=True)
    window.go_to("history")
    window.resize(1000, 740)
    window.show()
    qapp.processEvents()

    if line is None:
        row = next(
            history.list.item(i)
            for i in range(history.list.count())
            if history.list.item(i).data(Qt.ItemDataRole.UserRole) == "one"
        )
        history.list.setCurrentItem(row)
        QTest.keyClick(history.list, Qt.Key.Key_Return)
    else:
        assert history.open_session("one", line)
    assert window.current == "history"
    assert window.nav_buttons["history"].isChecked()
    session = history.session
    assert session is not None and session.isWindow() and session.isVisible()
    assert session.transcript.count() == 4
    if line is not None:
        assert history.session.transcript.currentRow() == line
        item = history.session.transcript.item(line)
        expected_clock = QLocale().toString(
            QTime(21, 7 + line), QLocale.FormatType.ShortFormat
        )
        assert item.text().startswith(f"{expected_clock}    line {line}\n")
        assert item.data(Qt.ItemDataRole.UserRole) == (f"line {line}", "", line)
        assert history.session.transcript.visualItemRect(item).intersects(
            history.session.transcript.viewport().rect()
        )

    assert session.find_box.isVisible()
    QTest.keyClick(session, Qt.Key.Key_F, Qt.KeyboardModifier.ControlModifier)
    QTest.keyClicks(session.find_box, "line 1")
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)[2] == 1
    session.find_box.clear()
    QTest.keyClicks(session.find_box, "meaning 2")
    assert session.transcript.currentItem().data(Qt.ItemDataRole.UserRole)[2] == 2
    session.close()
    assert history.session is None and history.list.isVisible()
    assert window.current == "history"


def test_back_from_an_external_saved_list_uses_its_restore_callback(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(header, [SessionLine("one", 1, header.started_at, "line", "")])
    restored = []
    page = HistoryPage(archive)
    assert page.open_session("one", 1, return_to=lambda: restored.append(True))
    assert page.session is not None
    page.session.back.click()
    assert restored == [True]


def test_edit_restore_and_edited_copy_leave_lines_rows_byte_for_byte(qapp, tmp_path):
    path = tmp_path / "history.db"
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [SessionLine("one", 1, header.started_at, "bytes as heard", "meaning")],
    )
    archive.add_mark(SessionMark("one", 1, "sentence", "saved-1", 0, 5))
    before = archive._db.execute("SELECT * FROM lines ORDER BY rowid").fetchall()

    page = SessionPage(archive, header)
    page.transcript.setCurrentRow(0)
    page.edit_line.click()
    page.editor_original.setText("first fix")
    page.save_edit.click()
    archive.restore_line("one", 1)
    page.close()

    restored = SessionPage(archive, header)
    restored.transcript.setCurrentRow(0)
    restored.edit_line.click()
    restored.editor_original.setText("edited saved copy")
    restored.fix_transcript.setChecked(False)
    restored.save_edit.click()
    restored.close()
    archive.close()

    reopened = sqlite3.connect(path)
    try:
        assert (
            reopened.execute("SELECT * FROM lines ORDER BY rowid").fetchall() == before
        )
        assert reopened.execute("SELECT * FROM line_edits").fetchall() == []
    finally:
        reopened.close()


def test_find_reports_as_heard_even_while_fix_is_shown(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("one", 1, header.started_at, "Straße", "plain"),
            SessionLine("one", 2, header.started_at, "plain", "Straße translation"),
            SessionLine("one", 3, header.started_at, "plain", "plain", "Straße legacy"),
            SessionLine("one", 4, header.started_at, "plain", "plain"),
            SessionLine("one", 5, header.started_at, "plain", "plain", "Straße legacy"),
            SessionLine("one", 6, header.started_at, "plain", "plain", "Straße legacy"),
        ],
    )
    archive.edit_line("one", 1, "fixed", "plain", header.started_at)
    archive.edit_line("one", 3, "Straße corrected", "plain", header.started_at)
    archive.edit_line(
        "one", 4, "plain", "Straße corrected translation", header.started_at
    )
    archive.edit_line("one", 5, "modern supersedes legacy", "plain", header.started_at)
    archive.edit_line("one", 6, "", "translation only correction", header.started_at)
    page = SessionPage(archive, header)
    page.find_box.setText("STRASSE")
    assert page.transcript.currentRow() == 0
    assert page.count.text() == "5 lines · in the line as heard"
    for number in (1, 2, 3, 4, 6, 1):
        item = page.transcript.currentItem()
        assert item.data(Qt.ItemDataRole.UserRole)[2] == number
        QTest.keyClick(page.find_box, Qt.Key.Key_Return)


def test_unedited_find_hit_is_not_labelled_as_heard(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    archive.add_lines(
        header, [SessionLine("one", 1, header.started_at, "hola", "hello")]
    )
    page = SessionPage(archive, header)
    page.find_box.setText("hola")
    assert page.count.text() == "1 lines"


@pytest.mark.row(95)
def test_overlapping_sessions_are_bracketed_but_apart_sessions_are_not(qapp, tmp_path):
    archive = _archive(tmp_path)
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for identity, begins, ends in (
        ("older", start, start + timedelta(minutes=10)),
        ("newer", start + timedelta(minutes=5), start + timedelta(minutes=15)),
    ):
        archive.add_session(
            SessionHeader(
                identity,
                begins.isoformat(),
                ends.isoformat(),
                "video",
                identity,
                "es,en",
                identity,
                "",
                True,
            )
        )
    page = HistoryPage(archive)
    assert [page.list.item(i).text() for i in range(page.list.count())].count(
        "At the same time"
    ) == 1
    archive.end_session("older", (start + timedelta(minutes=4)).isoformat())
    page.refresh()
    assert "At the same time" not in [
        page.list.item(i).text() for i in range(page.list.count())
    ]


@pytest.mark.row(95)
def test_four_overlapping_sessions_have_one_group_label(qapp, tmp_path):
    archive = _archive(tmp_path)
    start = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for number in range(4):
        begins = start + timedelta(minutes=number)
        archive.add_session(
            replace(
                _header(),
                id=str(number),
                started_at=begins.isoformat(),
                ended_at=(begins + timedelta(minutes=10)).isoformat(),
            )
        )
    page = HistoryPage(archive)
    texts = [page.list.item(row).text() for row in range(page.list.count())]
    assert texts.count("At the same time") == 1


def test_fixed_clock_and_zone_ignore_the_process_clock_and_zone(
    qapp, tmp_path, monkeypatch
):
    archive = _archive(tmp_path)
    archive.add_session(_header())
    fixed = datetime(2026, 11, 30, 12, tzinfo=UTC)
    zone = QTimeZone(QByteArray(b"America/New_York"))

    def shown(process_zone):
        monkeypatch.setenv("TZ", process_zone)
        page = HistoryPage(archive, now=fixed, zone=zone)
        assert page.open_session("one")
        assert page.session is not None
        return (
            [page.list.item(row).text() for row in range(page.list.count())],
            page.session.status.text(),
        )

    assert shown("UTC") == shown("Pacific/Auckland")


def test_fixed_clock_refreshes_at_midnight_and_named_zone_observes_dst(qapp, tmp_path):
    archive = _archive(tmp_path)
    winter = replace(
        _header(),
        started_at="2026-01-15T12:00:00+00:00",
        ended_at="2026-01-15T12:04:00+00:00",
    )
    archive.add_session(winter)
    archive.add_lines(
        winter,
        [
            SessionLine("one", 0, winter.started_at, "winter line", "meaning"),
            SessionLine(
                "one", 1, "2026-07-15T12:00:00+00:00", "summer line", "meaning"
            ),
        ],
    )
    now = [datetime(2026, 1, 15, 23, 59, tzinfo=UTC)]
    zone = QTimeZone(QByteArray(b"America/New_York"))
    page = HistoryPage(archive, now=lambda: now[0], zone=zone)
    assert "Today" in [page.list.item(row).text() for row in range(page.list.count())]
    now[0] += timedelta(days=1)
    page._day_timer.timeout.emit()
    assert "Yesterday" in [
        page.list.item(row).text() for row in range(page.list.count())
    ]

    assert page.open_session("one") and page.session is not None
    assert (
        page.session.transcript.item(0)
        .text()
        .replace("\u202f", " ")
        .startswith("7:00 AM")
    )
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("8:00 AM")
    )
    page.session._paint_line(page.session.transcript.item(1), 1)
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("8:00 AM")
    )


def test_transcript_uses_exact_offset_across_adelaide_mid_hour_change(qapp, tmp_path):
    archive = _archive(tmp_path)
    header = replace(
        _header(),
        started_at="2026-10-03T16:20:00+00:00",
        ended_at="2026-10-03T16:40:00+00:00",
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine("one", 0, header.started_at, "before", "meaning"),
            SessionLine("one", 1, header.ended_at, "after", "meaning"),
        ],
    )
    zone = QTimeZone(QByteArray(b"Australia/Adelaide"))
    page = HistoryPage(
        archive, now=datetime.fromisoformat(header.started_at), zone=zone
    )
    assert page.open_session("one") and page.session is not None
    assert (
        page.session.transcript.item(0)
        .text()
        .replace("\u202f", " ")
        .startswith("1:50 AM")
    )
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("3:10 AM")
    )
    page.session._paint_line(page.session.transcript.item(1), 1)
    assert (
        page.session.transcript.item(1)
        .text()
        .replace("\u202f", " ")
        .startswith("3:10 AM")
    )


def test_nested_and_separate_overlap_groups_have_visible_boundaries(qapp, tmp_path):
    archive = _archive(tmp_path)
    base = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for identity, start, end in (
        ("outer", 30, 50),
        ("nested", 35, 40),
        ("bridge", 25, 36),
        ("apart-a", 5, 15),
        ("apart-b", 0, 10),
    ):
        archive.add_session(
            replace(
                _header(),
                id=identity,
                started_at=(base + timedelta(minutes=start)).isoformat(),
                ended_at=(base + timedelta(minutes=end)).isoformat(),
            )
        )
    page = HistoryPage(archive)
    texts = [page.list.item(row).text() for row in range(page.list.count())]
    assert texts.count("At the same time") == 2
    assert sum(text.startswith("    ") for text in texts) == 5


def test_an_older_wide_interval_brackets_the_three_nested_members_once(qapp, tmp_path):
    archive = _archive(tmp_path)
    base = datetime(2026, 11, 29, 12, tzinfo=UTC)
    for identity, start, end in (
        ("newer", 40, 45),
        ("middle", 20, 25),
        ("wide", 0, 60),
        ("touching", 60, 70),
        ("zero", 20, 20),
        ("apart", -20, -10),
    ):
        archive.add_session(
            replace(
                _header(),
                id=identity,
                started_at=(base + timedelta(minutes=start)).isoformat(),
                ended_at=(base + timedelta(minutes=end)).isoformat(),
            )
        )
    page = HistoryPage(archive)
    texts = [page.list.item(row).text() for row in range(page.list.count())]
    assert texts.count("At the same time") == 1
    assert sum(text.startswith("    ") for text in texts) == 3
    indented_ids = {
        page.list.item(row).data(Qt.ItemDataRole.UserRole)
        for row, text in enumerate(texts)
        if text.startswith("    ")
    }
    assert indented_ids == {"newer", "middle", "wide"}


def test_session_uses_local_minute_margin_translation_and_readable_saved_items(
    qapp, tmp_path
):
    archive = _archive(tmp_path)
    header = _header()
    archive.add_session(header)
    start = datetime.fromisoformat(header.started_at)
    archive.add_lines(
        header,
        [
            SessionLine("one", 1, start.isoformat(), "hola", "hello"),
            SessionLine(
                "one",
                2,
                (start + timedelta(seconds=20)).isoformat(),
                "amiga",
                "friend",
            ),
        ],
    )
    archive.add_mark(SessionMark("one", 2, "sentence", "internal-id", 0, 5))
    page = SessionPage(archive, header)
    first = page.transcript.item(0).text()
    second = page.transcript.item(1).text()
    assert "hola\n        hello" in first
    assert first.index("hola") == second.index("amiga")
    assert second.endswith("amiga\n        friend")
    assert page.saved.item(0).text() == "amiga\nfriend"
    learner_text = " ".join(
        [page.status.text(), first, second, page.saved.item(0).text()]
    )
    assert re.search(r"\d{4}-\d{2}-\d{2}T", learner_text) is None
    assert "word:" not in learner_text and "sentence:" not in learner_text


def test_empty_history_explains_itself_and_starts_captioning(qapp, tmp_path):
    started = []
    page = HistoryPage(
        _archive(tmp_path), start_captioning=lambda: started.append(True)
    )
    assert page.empty.isVisibleTo(page)
    assert "captioned sessions" in page.empty.findChild(QLabel).text()
    page.start_captioning.click()
    assert started == [True]
