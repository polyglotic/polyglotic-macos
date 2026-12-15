"""End-of-session review on live saves, window close/Stop, and in History (2913)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import traceback
from collections.abc import Iterator
from concurrent.futures import Future
from contextlib import closing, contextmanager, nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from PySide6.QtCore import QLocale, QPoint, Qt, QTimeZone
from PySide6.QtGui import QAction
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton
from tests.ui.fakes import MemorySettingsStore, chinese_tools

from polyglotic_desktop.adapters.sqlite_history import (
    HistoryIntegrityError,
    SqliteHistory,
)
from polyglotic_desktop.app.listening.caption_feed import CaptionSessionRecord
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.history import CaptionHistory
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.core.shared import WordStatus
from polyglotic_desktop.main import Interface, show_history_session_end
from polyglotic_desktop.ports.history import SessionHeader, SessionLine, SessionMark
from polyglotic_desktop.ui import interface_language
from polyglotic_desktop.ui.app import ConnectionState
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.history_page import HistoryPage
from polyglotic_desktop.ui_next.home import HomePage
from polyglotic_desktop.ui_next.session_review import SessionReview
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.home import (
    HomeState,
    JustEndedSession,
    Picker,
    PickerView,
)
from polyglotic_desktop.ui_next.views.lookup import Lookup
from polyglotic_desktop.ui_next.views.placement import Rect

NOW = datetime(2026, 12, 11, 10, 0, tzinfo=UTC)
UTC_ZONE = QTimeZone(b"UTC")
VIDEO = SourceId("video")
ZH, EN = Language("zh"), Language("en")


class _NoCommands:
    def __getattr__(self, _name: str):
        return lambda *_args, **_kwargs: None


def _caption(key: str, text: str, translation: str = "") -> CaptionUpdate:
    return CaptionUpdate(
        CaptionId(key),
        VIDEO,
        CaptionKind.FINISHED,
        (Clause(text, {EN: translation} if translation else {}),),
        ZH,
        (ZH,),
    )


def _home_page() -> HomePage:
    picker = PickerView(Picker(), _NoCommands())
    home = HomePage(
        picker, QAction("Pause"), QAction("Lock"), QAction("Hide"), ["#669ce0"]
    )
    home.resize(760, 620)
    home.show_state(HomeState())
    return home


def _history_tile_texts(path: Path) -> list[str]:
    archive = SqliteHistory(path, rules=Retention(KeepFor.FOREVER), now=NOW)
    try:
        page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
        try:
            return [page.list.item(i).text() for i in range(page.list.count())]
        finally:
            page.close()
    finally:
        archive.close()


@contextmanager
def _hold_first_write() -> Iterator[Future[str]]:
    first: Future[str] = Future()
    release, expired = threading.Event(), threading.Event()
    write = SqliteHistory.add_lines

    def at_store(store, header, lines, heard=()):
        if not first.done():
            first.set_result(header.id)
            if not release.wait(5):  # Bound a click waiting on its own writer.
                expired.set()
        return write(store, header, lines, heard)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SqliteHistory, "add_lines", at_store)
        try:
            yield first
        finally:
            release.set()
            print("3071 writer released", flush=True)
    assert not expired.is_set(), "lookup blocked the first write until timeout"


def _digest_equal(archive: SqliteHistory, sid: str) -> bool | None:
    # None means absent. A present header must have the one synthetic line.
    rows = archive._db.execute(
        "SELECT s.digest, l.number, l.at, l.original, l.translation, l.edited "
        "FROM sessions s LEFT JOIN lines l ON l.session_id=s.id WHERE s.id=?",
        (sid,),
    ).fetchall()
    if not rows:
        return None
    (row,) = rows
    assert row[1] == 1 and row[3:5] == ("电脑游戏", "Computer games")
    empty = sha256(b"").hexdigest()
    return row[0] == sha256(f"{empty}{row[1:]!r}".encode()).hexdigest()


def _lookup_click(built: Interface, sid: str, phase: str) -> bool:
    from tests.ui_next.test_lookup_card import card, find

    archive = built.history_archive
    assert archive is not None
    (caption,) = built.windows.windows.values()
    caption.canvas.repaint()
    _, point = find(caption, "电脑")
    lookup = card(built.windows)
    assert not lookup.pinned
    equal = _digest_equal(archive, sid)
    print(f"3071 {phase} header={equal is not None} equal={equal}", flush=True)
    assert equal is {"committed": True, "mismatch": False}.get(phase)
    pending, open_at = archive.audio_deletion_pending, archive.open_at
    gates: list[bool] = []
    reads: list[str] = []
    uncaught: list[type[BaseException]] = []

    def deletion(session_id):
        flag = pending(session_id)
        gates.append(session_id == sid and flag == (phase == "deleted"))
        return flag

    def observe(session_id, line, *, limit=100):
        assert gates and (session_id, line, limit) == (sid, 1, 1)
        try:
            lines = open_at(session_id, line, limit=limit)
        except HistoryIntegrityError:
            reads.append("rejected")
            raise
        reads.append("returned")
        assert [(x.session_id, x.number, x.original) for x in lines] == [
            (sid, 1, "电脑游戏")
        ]
        return lines

    # Qt can report an exception after pinning the card, without raising to QTest.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sys, "excepthook", lambda kind, *_: uncaught.append(kind))
        left = Qt.MouseButton.LeftButton
        QTest.mousePress(caption, left, pos=point.toPoint())
        try:
            with pytest.MonkeyPatch.context() as release:
                release.setattr(archive, "audio_deletion_pending", deletion)
                release.setattr(archive, "open_at", observe)
                QTest.mouseRelease(caption, left, pos=point.toPoint())
        except HistoryIntegrityError:
            uncaught.append(HistoryIntegrityError)
        QApplication.processEvents()
        lookup.repaint()
    usable = (
        lookup.isVisible()
        and lookup.pinned
        and lookup.accessibleName() == "电脑"
        and any(hit == "save" for _, hit in lookup._hits)
    )
    print(
        f"3071 {phase} open_at={reads} clean={not uncaught} usable={usable}", flush=True
    )
    assert gates and all(gates), "unexpected deletion gate or session"
    if phase in {"mismatch", "missing"}:
        assert reads and set(reads) == {"rejected"}, "invalid archive read escaped"
        assert set(uncaught) <= {HistoryIntegrityError}
        return True
    if phase == "committed":
        assert reads and set(reads) == {"returned"}
    elif phase == "deleted":
        assert not reads
    else:
        assert "returned" not in reads
    return not uncaught and usable


def _save_one_word(built: Interface, work: Path, case: str) -> None:
    from tests.ui.test_pack_delivery import turns, until
    from tests.ui_next.test_lookup_card import card, click, find

    hub = built.hub
    desktop, home = hub.desktop, hub.home
    history, archive, page = built.history, built.history_archive, built.history_page
    assert history is not None and archive is not None and page is not None
    if case:
        assert archive.path.resolve() == (work / "data/history.db").resolve()
    tools = desktop.tools
    assert tools is not None
    left = Qt.MouseButton.LeftButton
    desktop.show_window()
    hub.window.resize(1100, 800)
    until(home.picker_card.start.isVisible, seconds=5)
    QTest.mouseClick(home.picker_card.start, left)
    until(lambda: desktop.connection is ConnectionState.LISTENING, seconds=5)
    (caption,) = built.windows.windows.values()
    caption.setGeometry(80, 160, 760, 420)
    update = _caption("two-words", "电脑游戏", "Computer games")
    pending_ok = True
    with _hold_first_write() if case == "pending" else nullcontext() as first:
        desktop.feed.worker_ingress(replace(update, source_id=caption.source))
        (row,) = home.picker_card.rows.values()
        live = row.live_meta
        assert live is not None
        until(lambda: live.isVisible() and "2 new words" in live.text(), seconds=5)
        assert "0 saved" in live.text()
        if first is not None:
            assert turns(first.done, seconds=5), "first caption never reached add_lines"
            print("3071 writer entered", flush=True)
            pending_ok = _lookup_click(built, first.result(), "pending")
            card(built.windows).close_card()

    if case:
        assert history.recorder.flush()
        headers = archive.list_sessions(limit=2)
        assert len(headers) == 1, "expected one committed session"
        (header,) = headers
        if first is not None:
            assert first.result() == header.id
        assert _lookup_click(built, header.id, "committed")
        if case in {"mismatch", "missing", "deleted"}:
            card(built.windows).close_card()
            if case == "mismatch":
                with archive._db:
                    archive._db.execute(
                        "UPDATE sessions SET digest=? WHERE id=?", ("0" * 64, header.id)
                    )
            else:
                archive.delete_session(header.id, discard_audio=case == "deleted")
            assert _lookup_click(built, header.id, case)
            return
    else:
        caption.canvas.repaint()
        _, point = find(caption, "电脑")
        click(caption, point)
    lookup = card(built.windows)
    QApplication.processEvents()
    lookup.repaint()
    assert lookup.pinned
    save = next(rect for rect, hit in lookup._hits if hit == "save")
    QTest.mouseClick(lookup, left, pos=save.center().toPoint())
    entry = tools.lookup("电脑")[0].entry_id
    until(lambda: tools.vocabulary.saved_word(entry) is not None, seconds=5)
    lookup.close_card()
    QTest.mouseClick(row.stop, left)
    # 3041: open_transcript_on_close defaults ON, so closing captions opens the ended session.
    until(
        lambda: built.hub.window.current == "history" and page.session is not None,
        seconds=5,
    )
    assert page.session is not None
    QTest.mouseClick(page.session.back, left)
    built.hub.window.go_to("home")
    until(lambda: home.just_ended.isVisible(), seconds=5)
    assert history.recorder.flush()
    until(home.recent_rows[0].isVisible, seconds=5)
    recent = home.recent_rows[0]
    sid = recent.session_id
    assert sid and [mark.kind for mark in archive.marks(sid)] == ["word"]
    if case:
        assert sid == header.id
        with closing(
            SqliteHistory(archive.path, rules=archive.rules, now=NOW, existing=True)
        ) as reopened:
            saved = reopened.get_session(sid)
            assert saved is not None and saved.ended_at is not None
            assert _digest_equal(reopened, sid)
            assert reopened.marks(sid) == [
                SessionMark(sid, 1, "word", str(entry), 0, 2)
            ]
    assert home.just_ended_summary.text() == "Just ended · 1 saved · 2 new words"
    meta = recent.meta_label.text()
    assert "1 saved word" in meta.split(" · "), meta
    assert "new word" not in meta and "2 saved" not in meta

    QTest.mouseClick(home.all_history, left)
    assert page.has_saved.isVisible()
    QTest.mouseClick(page.has_saved, left)
    assert page.has_saved.isChecked()
    # The index can still show its startup snapshot. Find this transcript
    # through the real archive search, with Has saved active.
    QTest.keyClicks(page.search, "computer")
    until(lambda: page.list.count() > 0, seconds=5)

    def matching_row():
        return next(
            item
            for i in range(page.list.count())
            if (item := page.list.item(i)).data(Qt.ItemDataRole.UserRole) == sid
        )

    item = matching_row()
    assert "1 saved word" in item.text().split(" · "), item.text()
    assert "new word" not in item.text() and "2 saved" not in item.text()
    QTest.mouseClick(
        page.list.viewport(), left, pos=page.list.visualItemRect(item).center()
    )
    if case:
        assert page.list.currentItem() is item
        # Check the pending result after the healthy retry, before keyboard activation.
        assert pending_ok, "lookup failed before the first History commit"
        return
    QTest.keyClick(page.list, Qt.Key.Key_Return)
    assert page.session is not None and page.session.header.id == sid
    QTest.mouseClick(page.session.back, left)
    assert page.list.currentItem() is matching_row()

    tools.vocabulary.unsave(entry)
    assert history.recorder.flush()
    assert not archive.marks(sid)
    page.refresh()
    assert not any(
        page.list.item(i).data(Qt.ItemDataRole.UserRole) == sid
        for i in range(page.list.count())
    )
    QTest.mouseClick(page.has_saved, left)
    after = matching_row().text()
    assert "saved word" not in after and "new word" not in after
    QTest.mouseClick(hub.window.nav_buttons["home"], left)
    built.refresh_recent_sessions()
    assert history.recorder.flush()
    until(lambda: "saved word" not in recent.meta_label.text(), seconds=5)
    assert recent.isVisible() and recent.session_id == sid
    assert "new word" not in recent.meta_label.text()


def _run_kept_word_route(work: Path, case: str = "") -> None:
    # Only shell startup wires Stop to the end-of-session handler. Use its
    # disposable profile, sample dictionaries and loopback server.
    from tests.shell import recorder

    seed = recorder.seed_data_folder
    install = recorder._install_main_wrappers
    errors: list[Exception] = []
    completed = False

    def seed_history(path, *, settings, **kwargs):
        seed(
            path,
            settings={
                **settings,
                "history_enabled": True,
                "kept_session_notice_shown": True,
            },
            **kwargs,
        )

    def drive(main_mod, log, state, *, on_exec, **kwargs):
        def journey(app):
            nonlocal completed
            try:
                _save_one_word(state["interface"], work, case)
                completed = True
            except Exception as error:  # noqa: BLE001 - re-raise outside the Qt callback
                errors.append(error)
            finally:
                on_exec(app)

        install(main_mod, log, state, on_exec=journey, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(recorder, "seed_data_folder", seed_history)
        patch.setattr(recorder, "_install_main_wrappers", drive)
        receipt = recorder.run_scenario("normal_tray_quit", work)
    if errors:
        traceback.print_exception(errors[0])
        raise errors[0]
    assert completed
    assert receipt["exit_code"] == 0


def _launch_shell(tmp_path: Path, case: str = "") -> None:
    result = subprocess.run(
        [sys.executable, "-m", __name__, str(tmp_path), case],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONUTF8="1"),
    )
    for line in result.stdout.splitlines():
        if line.startswith("3071 "):
            print(line)
    assert result.returncode == 0, result.stdout + result.stderr


def test_kept_word_is_named_on_the_route_home_and_in_history(tmp_path: Path) -> None:
    _launch_shell(tmp_path)


@pytest.mark.parametrize("case", ["committed", "pending", "missing", "deleted"])
def test_lookup_across_first_history_commit(tmp_path: Path, case: str) -> None:
    _launch_shell(tmp_path, case)


def test_lookup_rejects_committed_history_mismatch(tmp_path: Path) -> None:
    _launch_shell(tmp_path, "mismatch")


@pytest.mark.parametrize(
    ("language", "one", "two"),
    [
        ("en", "1 saved word", "2 saved words"),
        ("de", "1 gespeichertes Wort", "2 gespeicherte Wörter"),
    ],
)
def test_saved_words_count_each_member_in_a_word_only_group(
    qapp: QApplication, tmp_path: Path, language: str, one: str, two: str
) -> None:
    previous_locale = QLocale()
    translators = interface_language.install(qapp, language)
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )
    home = _home_page()
    try:
        for i, source in enumerate(("Browser", "Player")):
            header = SessionHeader(
                source,
                (NOW + timedelta(seconds=i)).isoformat(),
                (NOW + timedelta(minutes=1)).isoformat(),
                "video",
                source,
                "zh",
                "",
                "",
                True,
            )
            archive.add_lines(
                header, [SessionLine(source, 1, header.started_at, "电脑", "")]
            )
            archive.add_mark(SessionMark(source, 1, "word", "same-word", 0, 2))
            home.show_recent_sessions(
                archive.list_sessions(limit=3), now=NOW, zone=UTC_ZONE
            )
            assert one in home.recent_rows[0].meta_label.text().split(" · ")
            page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
            try:
                page.has_saved.click()
                assert page.list.count() == 2  # date and one tile
                text = page.list.item(1).text()
                assert (one if i == 0 else two) in text.split(" · ")
                if i:
                    assert "Browser" in text and "Player" in text
            finally:
                page.close()
    finally:
        home.close()
        archive.close()
        for translator in reversed(translators):
            qapp.removeTranslator(translator)
        QLocale.setDefault(previous_locale)


def test_live_saves_write_history_marks_on_worker_and_unsaving_removes_them(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    rules = Retention(KeepFor.FOREVER)
    mark_threads: list[str] = []

    class _TrackedHistory(SqliteHistory):
        def add_mark(self, mark: SessionMark) -> None:
            mark_threads.append(threading.current_thread().name)
            super().add_mark(mark)

        def remove_mark(self, kind: str, saved_id: str) -> bool:
            mark_threads.append(threading.current_thread().name)
            return super().remove_mark(kind, saved_id)

    clock = [NOW]
    history = caption_archive(
        lambda: _TrackedHistory(path, rules=rules, now=clock[0]),
        rules=rules,
        now=lambda: clock[0],
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.VIDEO, ("Video Player",))
    )
    learner = chinese_tools()
    learner.vocabulary.session_marks = history.session_marks

    store = MemorySettingsStore({"apps": ["Video Player"], "targets": ["en"]})
    windows = CaptionWindows(
        store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=learner
    )
    windows.line_for = history.line_for
    windows.set_captioned([("Video Player", VIDEO)])
    window = windows.windows["Video Player"]

    try:
        updates = [
            _caption("cap-1", "电脑游戏很有意思", "Computer games are interesting"),
            _caption("cap-2", "我喜欢玩游戏", "I like playing games"),
            _caption("cap-3", "电脑很好用", "Computers are useful"),
        ]
        for update in updates:
            clock[0] += timedelta(seconds=10)
            history(update)
            windows.apply(update)
        qapp.processEvents()

        # Learner saves two lines through the caption window and one word via LookupView.
        lines = list(window.view.lines)
        assert len(lines) == 3
        assert window.save_line(lines[0].key, at=QPoint(20, 20))
        assert window.save_line(lines[1].key, at=QPoint(20, 20))

        lookup = Lookup(learner)
        lookup.show(
            "电脑",
            LookupContext("电脑很好用", "Computers are useful"),
            pinned=True,
            language="zh",
        )
        saved_entry = lookup.save()
        assert saved_entry is not None

        clock[0] += timedelta(minutes=2)
        finished = history.finish_session()
        assert len(finished.session_ids) == 1
        session_id = finished.session_ids[0]
        assert history.recorder.flush()

        # All mark writes ran on History's worker thread, never the caption/UI thread.
        assert mark_threads
        assert set(mark_threads) == {"history-store"}

        # Reopen fresh archive: 2 sentence marks + 1 word mark persisted.
        reopened = SqliteHistory(path, rules=rules, now=clock[0])
        try:
            marks = reopened.marks(session_id)
            assert len(marks) == 3
            assert sum(m.kind == "sentence" for m in marks) == 2
            assert sum(m.kind == "word" for m in marks) == 1
            header = reopened.get_session(session_id)
            assert header is not None
            assert header.saved_count == 2
            assert header.new_word_count == 1
        finally:
            reopened.close()

        tiles = _history_tile_texts(path)
        assert any("2 saved" in text and "1 saved word" in text for text in tiles)

        home = _home_page()
        try:
            reopened = SqliteHistory(path, rules=rules, now=clock[0])
            try:
                home.show_recent_sessions(
                    reopened.list_sessions(limit=3), now=clock[0], zone=UTC_ZONE
                )
            finally:
                reopened.close()
            assert "2 saved" in home.recent_rows[0].meta_label.text()
            assert "1 saved word" in home.recent_rows[0].meta_label.text()
        finally:
            home.close()

        # Removing the word leaves the two sentence marks.
        learner.vocabulary.unsave(saved_entry.entry_id)
        assert history.recorder.flush()
        assert set(mark_threads) == {"history-store"}

        tiles_after_word_remove = _history_tile_texts(path)
        assert any(
            "2 saved" in text and "new word" not in text and "saved word" not in text
            for text in tiles_after_word_remove
        )

        # Removing one saved line removes its mark; tile now reads "1 saved".
        assert window.save_line(lines[0].key, at=QPoint(20, 20))
        assert history.recorder.flush()
        tiles_after_line_remove = _history_tile_texts(path)
        assert any("1 saved" in text for text in tiles_after_line_remove)
    finally:
        windows.close()
        history.close()


def test_closed_caption_window_shows_just_ended_summary_on_home_recent_and_review_opens_history_at_first_saved_line(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    rules = Retention(KeepFor.FOREVER)
    history = caption_archive(
        lambda: SqliteHistory(path, rules=rules, now=NOW),
        rules=rules,
        now=lambda: NOW,
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.VIDEO, ("Video Player",))
    )
    learner = chinese_tools()
    learner.vocabulary.session_marks = history.session_marks

    store = MemorySettingsStore({"apps": ["Video Player"], "targets": ["en"]})
    windows = CaptionWindows(
        store, MIC, lambda: [Rect(0, 0, 1920, 1040)], learner=learner
    )
    windows.line_for = history.line_for
    record = CaptionSessionRecord(CaptionHistory(your_sources=(MIC,)), learner)
    transcripts = Transcripts(windows, store, learner=learner)
    windows.session_review = SessionReview(record, transcripts, learner)
    windows.set_captioned([("Video Player", VIDEO)])

    home = _home_page()
    archive = SqliteHistory(path, rules=rules, now=NOW)
    history_page = HistoryPage(
        archive,
        now=NOW,
        zone=UTC_ZONE,
        saved_sentences=learner.vocabulary.sentences_saved_in,
        learner=learner,
    )

    def on_closed(session_id: str, saved: int, new_words: int) -> None:
        home.show_just_ended(JustEndedSession(session_id, saved, new_words))
        home.show_recent_sessions(
            archive.list_sessions(limit=3), now=NOW, zone=UTC_ZONE
        )

    windows.on_closed_session_end = on_closed
    home.review_just_ended.connect(
        lambda sid: history_page.open_session(sid, open_saved=True)
    )

    try:
        for update in (
            _caption("cap-1", "研究", "Research"),
            _caption("cap-2", "电脑游戏", "Computer game"),
            _caption("cap-3", "游戏很好", "The game is good"),
        ):
            history(update)
            record.apply(update)

        ref_two = history.line_for("cap-2")
        assert ref_two is not None
        learner.vocabulary.save_sentence(
            (),
            "电脑游戏",
            "Computer game",
            session_id=ref_two.session_id,
            line_number=ref_two.line_number,
            spoken_language="zh",
        )

        # Simulate pressing x on the caption window or Stop on Home before listening_ended.
        windows.set_captioned([])
        assert not windows.windows

        show_history_session_end(history, windows)
        assert history.recorder.flush()
        qapp.processEvents()

        home.show()
        qapp.processEvents()
        assert not windows._end_cards
        assert home.recent_sessions.isVisible()
        assert home.just_ended.isVisible()
        assert home.just_ended_summary.text() == "Just ended · 1 saved · 3 new words"
        assert home.just_ended_review.isVisible()
        assert home.just_ended_review.text() == "Review"

        # Pressing Review opens the session in History at its first saved line, with Saved rail open.
        QTest.mouseClick(home.just_ended_review, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        session = history_page.session
        assert session is not None and session.isVisible()
        current = session.transcript.currentItem()
        assert current is not None
        assert current.data(Qt.ItemDataRole.UserRole) == ref_two.line_number
        assert session._saved_rail.isVisible()
        assert session.saved_tab.isChecked()
    finally:
        history_page.close()
        archive.close()
        home.close()
        transcripts.close()
        windows.close()
        history.close()


def test_open_caption_window_keeps_end_card_and_closing_preserves_review_unless_discarded(
    qapp: QApplication, tmp_path: Path
) -> None:
    path = tmp_path / "history.db"
    rules = Retention(KeepFor.FOREVER)
    history = caption_archive(
        lambda: SqliteHistory(path, rules=rules, now=NOW),
        rules=rules,
        now=lambda: NOW,
        enabled=True,
    )
    assert history is not None
    history.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.VIDEO, ("Video Player",))
    )
    store = MemorySettingsStore({"apps": ["Video Player"], "targets": ["en"]})
    windows = CaptionWindows(store, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    closed_events: list[tuple[str, int, int]] = []
    windows.on_closed_session_end = lambda sid, saved, nw: closed_events.append(
        (sid, saved, nw)
    )

    try:
        # 1. Window stays open -> end card shows as built; closing later surfaces Review.
        windows.set_captioned([("Video Player", VIDEO)])
        history(_caption("cap-1", "电脑游戏", "Computer game"))
        show_history_session_end(history, windows)
        assert history.recorder.flush()
        qapp.processEvents()
        assert len(windows._end_cards) == 1
        assert closed_events == []

        windows.set_captioned([])
        qapp.processEvents()
        assert len(closed_events) == 1

        # 2. If Don't keep was pressed before closing, Review is NOT surfaced.
        closed_events.clear()
        windows.set_captioned([("Video Player", VIDEO)])
        history(_caption("cap-2", "电脑游戏", "Computer game"))
        show_history_session_end(history, windows)
        assert history.recorder.flush()
        qapp.processEvents()
        assert len(windows._end_cards) == 1
        next(iter(windows._end_cards.values())).dont_keep()
        windows.set_captioned([])
        qapp.processEvents()
        assert closed_events == []
    finally:
        windows.close()
        history.close()


def test_history_session_review_opens_saved_rail_and_ranks_unfamiliar_words_with_save_and_known_without_disk_writes(
    qapp: QApplication, tmp_path: Path
) -> None:
    db_path = tmp_path / "history.db"
    archive = SqliteHistory(db_path, rules=Retention(KeepFor.FOREVER), now=NOW)
    learner = chinese_tools()
    # Mark "研究" as already known so it must not appear in New words.
    known_entry = learner.lookup("研究", "zh")[0]
    learner.vocabulary.set_status(known_entry.entry_id, WordStatus.KNOWN)

    header = SessionHeader(
        "session-review-1",
        NOW.isoformat(),
        (NOW + timedelta(minutes=5)).isoformat(),
        "video",
        "Video Player",
        "zh",
        "Chinese practice",
        "",
        True,
    )
    lines = [
        SessionLine(
            header.id,
            1,
            NOW.isoformat(),
            "研究游戏",
            "Research games",
            spoken_language="zh",
        ),
        SessionLine(
            header.id,
            2,
            NOW.isoformat(),
            "电脑游戏",
            "Computer games",
            spoken_language="zh",
        ),
        SessionLine(
            header.id,
            3,
            NOW.isoformat(),
            "电脑和游戏",
            "Computer and games",
            spoken_language="zh",
        ),
    ]
    archive.add_session(header)
    archive.add_lines(header, lines)
    saved_sentence = learner.vocabulary.save_sentence(
        (),
        lines[1].original,
        lines[1].translation,
        session_id=header.id,
        line_number=2,
        spoken_language="zh",
    )
    archive.add_mark(
        SessionMark(
            header.id, 2, "sentence", saved_sentence.id, 0, len(lines[1].original)
        )
    )

    schema_before = archive._db.execute(
        "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
    ).fetchall()
    files_before = sorted(p.name for p in tmp_path.iterdir())

    page = HistoryPage(
        archive,
        now=NOW,
        zone=UTC_ZONE,
        saved_sentences=learner.vocabulary.sentences_saved_in,
        learner=learner,
    )
    try:
        assert page.open_session(header.id)
        session = page.session
        assert session is not None and session.isVisible()

        # Saved rail starts open because the session has saved lines.
        assert session._saved_rail.isVisible()
        assert session.saved_tab.isChecked()

        # No Anki export button in History (2912 owns Anki export).
        assert not any(
            "anki" in button.text().casefold()
            for button in session.findChildren(QPushButton)
        )

        # New words shows unfamiliar words ranked by times heard: 游戏 (3) before 电脑 (2), no 研究 (Known).
        assert session.new_words.isVisible()
        rows = session._new_word_rows
        headwords = [row.word.headword for row in rows]
        assert "研究" not in headwords
        assert headwords.index("游戏") < headwords.index("电脑")
        game_row = next(row for row in rows if row.word.headword == "游戏")
        pc_row = next(row for row in rows if row.word.headword == "电脑")
        assert game_row.word.count == 3
        assert pc_row.word.count == 2
        assert "3" in game_row.word_label.text()
        assert game_row.save_button.accessibleName() == "Save"
        assert pc_row.known_button.accessibleName() == "Known"

        # Save action saves the word into Vocabulary and updates the button.
        QTest.mouseClick(game_row.save_button, Qt.MouseButton.LeftButton)
        assert learner.vocabulary.saved_word(game_row.word.entry_id) is not None
        assert game_row.save_button.accessibleName() == "Saved"

        # Known action marks the word Known so reopening omits it from New words.
        QTest.mouseClick(pc_row.known_button, Qt.MouseButton.LeftButton)
        knowledge = learner.knowledge_of("zh")
        assert knowledge is not None and knowledge.known(pc_row.word.facts).known

        # Nothing new stored on disk (RULES #28): same schema and same files.
        schema_after = archive._db.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        files_after = sorted(p.name for p in tmp_path.iterdir())
        assert schema_after == schema_before
        assert files_after == files_before

        # Reopen confirms "电脑" is now excluded from New words (Review tab opens cleanly).
        assert page.open_session(header.id)
        reopened_session = page.session
        assert reopened_session is not None
        if not reopened_session._saved_rail.isVisible():
            QTest.mouseClick(
                reopened_session.narrow_review_tab, Qt.MouseButton.LeftButton
            )
        qapp.processEvents()
        assert reopened_session._saved_rail.isVisible()
        reopened_words = [row.word.headword for row in reopened_session._new_word_rows]
        assert "电脑" not in reopened_words
        assert "游戏" in reopened_words
    finally:
        page.close()
        archive.close()


def test_history_session_without_saved_lines_starts_with_saved_rail_closed(
    qapp: QApplication, tmp_path: Path
) -> None:
    archive = SqliteHistory(
        tmp_path / "history.db", rules=Retention(KeepFor.FOREVER), now=NOW
    )
    header = SessionHeader(
        "session-empty-saved",
        NOW.isoformat(),
        (NOW + timedelta(minutes=2)).isoformat(),
        "video",
        "Video Player",
        "zh",
        "Unsaved practice",
        "",
        True,
    )
    archive.add_session(header)
    archive.add_lines(
        header,
        [
            SessionLine(
                header.id,
                1,
                NOW.isoformat(),
                "电脑游戏",
                "Computer game",
                spoken_language="zh",
            )
        ],
    )
    page = HistoryPage(archive, now=NOW, zone=UTC_ZONE)
    try:
        assert page.open_session(header.id)
        session = page.session
        assert session is not None
        session.resize(820, 640)
        qapp.processEvents()
        assert not session._saved_rail.isVisible()
    finally:
        page.close()
        archive.close()


if __name__ == "__main__":
    _run_kept_word_route(Path(sys.argv[1]), *sys.argv[2:])
