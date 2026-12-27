from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import threading
from collections.abc import Iterable, Iterator
from contextlib import closing, nullcontext
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType, SimpleNamespace

import numpy as np
import pytest
from tests.sqlite_files import MemoryDatabase
from tests.test_exchange import Heard
from tests.ui_next import test_history_rows

from polyglotic_desktop.adapters.sqlite_history import (
    _SCHEMA,
    HistoryIntegrityError,
    SqliteHistory,
    _digest,
    forget_heard_if_exists,
    history_path,
    legacy_windows_history_path,
)
from polyglotic_desktop.adapters.sqlite_outbox import SqliteOutbox
from polyglotic_desktop.app.sessions import (
    CaptionArchiveSubscription,
    SessionRecorder,
    caption_archive,
    history_enabled,
)
from polyglotic_desktop.connection import listening
from polyglotic_desktop.connection.app import AppInfo
from polyglotic_desktop.connection.exchange import DataExchange
from polyglotic_desktop.core.history import (
    AppCategory,
    AppFacts,
    KeepFor,
    Retention,
    SourceFacts,
)
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
    SpeechTimes,
    WordLink,
    WordTime,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.summary import ListeningSessionEnded
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.main import submit_report_dialog
from polyglotic_desktop.main.history_startup import (
    archive_for_open,
    release_archive_path,
    resolve_default_archive_path,
)
from polyglotic_desktop.platform.audio_buffer import AudioBuffer
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ports.history import (
    LineRef,
    SessionHeader,
    SessionLine,
    SessionMark,
)

shared_history = test_history_rows.shared_history

NOW = datetime(2026, 11, 28, tzinfo=UTC)


def header(
    category: str = "video", *, keep: bool = False, started: datetime = NOW
) -> SessionHeader:
    return SessionHeader(
        "session-1",
        started.isoformat(),
        None,
        category,
        "local-source",
        "ja,en",
        "Made-up lesson",
        "",
        keep,
    )


def line(text: str = "架空の文") -> SessionLine:
    return SessionLine("session-1", 1, NOW.isoformat(), text, "An invented sentence")


def store(path: Path | str, *, keep_for: KeepFor = KeepFor.FOREVER) -> SqliteHistory:
    return SqliteHistory(path, rules=Retention(keep_for))


@pytest.fixture
def archive() -> Iterator[SqliteHistory]:
    """Use real SQLite for single-connection queries and edits. Tests of
    reopening, WAL, file size and secure erasure use their own files."""
    with closing(store(Path(":memory:"))) as history:
        yield history


def test_memory_history_never_probes_or_creates_paths() -> None:
    path = Path(":memory:")
    operations: list[object] = []

    # Observe actual filesystem calls on this thread, including failed mkdir(".").
    def observe(frame: object, event: str, arg: object) -> None:
        if event == "c_call" and arg in (os.stat, os.mkdir):
            operations.append(arg)

    previous = sys.getprofile()
    sys.setprofile(observe)
    try:
        with closing(store(path)) as first, closing(store(path)) as second:
            assert not first.opened_existing and not second.opened_existing
            first.add_session(header())
            assert first.list_sessions() == [header()]
            assert second.list_sessions() == []
            forget_heard_if_exists(path, first.rules, ["word"])
            with pytest.raises(sqlite3.OperationalError):
                SqliteHistory(path, rules=first.rules, existing=True)
    finally:
        sys.setprofile(previous)
    assert operations == []


@pytest.mark.real_fs(
    reason="verifies parent directory creation and existing=True file reopen"
)
def test_history_creates_parents_only_for_a_new_archive(tmp_path: Path) -> None:
    # A separate open must see committed data and must never recreate a missing file.
    path = tmp_path / "profile #1" / "history.db"
    rules = Retention(KeepFor.FOREVER)
    with pytest.raises(sqlite3.OperationalError):
        SqliteHistory(path, rules=rules, existing=True)
    assert not path.parent.exists()
    with closing(store(path)) as created:
        assert not created.opened_existing
        created.add_session(header())
    with pytest.raises(sqlite3.OperationalError):
        SqliteHistory(path.with_name("missing.db"), rules=rules, existing=True)
    with closing(SqliteHistory(path, rules=rules, existing=True)) as reopened:
        assert reopened.opened_existing
        assert reopened.list_sessions() == [header()]


def test_fixture_round_trips_byte_for_byte_and_schema_is_v4(
    memory_database: MemoryDatabase,
) -> None:
    fixture = Path(__file__).parent / "fixtures" / "history_v4.sql"
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(fixture.read_text(encoding="utf-8"))
        assert db.execute("PRAGMA user_version").fetchone() == (4,)
        memory_database.seed(db.serialize())

    archive = store(memory_database.uri)
    assert archive.open_at("session-1", 1) == [line()]
    assert archive._db.execute("PRAGMA user_version").fetchone() == (5,)
    archive.close()


def test_fixture_round_trips_byte_for_byte_and_schema_is_v5(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    archive.add_lines(header(), [line()])
    assert archive.open_at("session-1", 1) == [line()]
    assert archive._db.execute("PRAGMA user_version").fetchone() == (5,)


def test_catalogue_reads_share_complete_header_metadata(archive: SqliteHistory) -> None:
    expected = replace(
        header(keep=True),
        ended_at=(NOW + timedelta(minutes=7)).isoformat(),
        title="Invented catalogue title",
        notes="Invented learner note",
        key_words="invented keyword",
        saved_count=1,
        new_word_count=1,
        duration_minutes=7,
    )
    archive.add_session(expected)
    archive.add_mark(SessionMark(expected.id, 1, "word", "word-1", 0, 3))
    archive.add_mark(SessionMark(expected.id, 1, "bookmark", "bookmark-1", 0, 0))

    assert archive.list_sessions() == [expected]
    assert archive.search_sessions("keyword") == [expected]
    assert archive.get_session(expected.id) == expected


def test_failed_archive_delete_rolls_back_for_retry(archive: SqliteHistory) -> None:
    archive.add_session(header())
    archive._db.execute(
        "CREATE TRIGGER fail_delete AFTER DELETE ON sessions "
        "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
    )
    archive._db.commit()

    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        archive.delete_unkept_sessions()

    assert not archive._db.in_transaction
    archive._db.execute("DROP TRIGGER fail_delete")
    archive._db.commit()
    archive.delete_unkept_sessions()
    assert archive.list_sessions() == []


@pytest.mark.real_fs(
    reason="verifies WAL journal lock contention between two threads opening a new file"
)
def test_two_threads_opening_a_new_archive_at_once_both_open_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The worker and UI both saw version zero and tried to create sessions
    (Linux run 46432575601, attempt 2). WAL activation also needs an exclusive
    lock on the new file while switching journal modes."""
    from polyglotic_desktop.adapters import sqlite_history

    path = tmp_path / "history.db"
    opening = sqlite_history._OPENING
    peer_at_lock = threading.Event()
    openers = threading.Barrier(2, timeout=10)
    failures: list[BaseException] = []

    def connect(database: Path) -> sqlite3.Connection:
        openers.wait()  # Both constructors must see a missing archive.
        db = sqlite3.connect(database)
        try:
            if threading.current_thread() is reader:
                # An unconsumed row pins a shared read lock. Switching to WAL
                # before reaching the archive lock now hits SQLITE_BUSY.
                with closing(db.execute("PRAGMA user_version")) as version:
                    openers.wait()
                    if not peer_at_lock.wait(10):
                        raise TimeoutError("Peer never reached the archive lock")
                    assert version.fetchone() == (0,)
            else:
                openers.wait()
            return db
        except BaseException:
            db.close()
            raise

    class ContendedOpen:
        def __enter__(self) -> None:
            peer_at_lock.set()
            # If the version read escapes the lock, both have seen zero by
            # this point, before either can create a single table.
            openers.wait()
            if not opening.acquire(timeout=10):
                raise TimeoutError("Peer never released the archive lock")

        def __exit__(self, *exc: object) -> None:
            opening.release()

    adapter_sqlite = SimpleNamespace(**vars(sqlite3))
    adapter_sqlite.connect = connect
    monkeypatch.setattr(sqlite_history, "sqlite3", adapter_sqlite)
    monkeypatch.setattr(sqlite_history, "_OPENING", ContendedOpen())

    def open_it() -> None:
        try:
            with closing(store(path)) as archive:
                # Neither can checkpoint and remove the WAL before both
                # connections have opened it and read the shared schema.
                assert not archive.opened_existing
                assert archive._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
                assert archive.list_sessions() == []
                openers.wait()
        except BaseException as error:  # noqa: BLE001 - reported below
            failures.append(error)
            peer_at_lock.set()
            openers.abort()

    # A worker stuck outside our waits must not keep pytest alive after a timeout.
    reader = threading.Thread(target=open_it, daemon=True)
    peer = threading.Thread(target=open_it, daemon=True)
    try:
        reader.start()
        peer.start()
        for thread in (reader, peer):
            thread.join(timeout=15)
            assert not thread.is_alive(), "History opener timed out"
    finally:
        # Also release the reader if its peer could not start. Give each
        # live worker a bounded chance to close its own SQLite connection.
        peer_at_lock.set()
        openers.abort()
        for thread in (reader, peer):
            if thread.is_alive():
                thread.join(timeout=1)
    assert failures == []
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5


def test_a_new_archive_s_tables_are_one_transaction(
    memory_database: MemoryDatabase,
) -> None:
    """Stopped part-way, a new store keeps no table, and the next start makes
    them all: before, each table was committed alone, so a stop left some at
    version 0 and every later start failed on the first."""
    stopped = _SCHEMA.replace(
        "PRAGMA user_version=5;", "PRAGMA user_version=5;\nSELECT * FROM no_such_table;"
    )
    db = memory_database.connect()
    with pytest.raises(sqlite3.OperationalError):
        db.executescript(stopped)
    db.close()  # never committed
    db = memory_database.connect()
    assert db.execute("SELECT name FROM sqlite_master").fetchall() == []
    db.close()
    SqliteHistory(memory_database.uri, rules=Retention(KeepFor.FOREVER)).close()


@pytest.fixture
def durable_history_file(tmp_path: Path, _history_schema: bytes) -> Path:
    """Keep recovery, deletion and durability checks on ordinary storage."""
    path = tmp_path / "history.db"
    path.write_bytes(_history_schema)
    return path


@pytest.mark.real_fs(
    reason="verifies digest failure on a partially rewritten on-disk History file"
)
def test_partial_write_fails_digest(durable_history_file: Path) -> None:
    path = durable_history_file
    archive = store(path)
    archive.add_session(header())
    archive.add_lines(header(), [line()])
    archive.close()
    db = sqlite3.connect(path)
    db.execute("UPDATE lines SET original=?", (b"partial",))
    db.commit()
    db.close()
    with closing(store(path)) as archive:
        with pytest.raises(HistoryIntegrityError):
            archive.check("session-1")
        with pytest.raises(HistoryIntegrityError):
            archive.open_at("session-1", 0)


def test_legacy_header_without_lines_remains_empty(archive: SqliteHistory) -> None:
    old = header("call")
    archive.add_session(old)
    assert len(archive.list_sessions()) == 1
    assert archive.open_at("session-1", 1) == []


def test_start_sweeps_expired_but_not_kept_session(
    memory_database: MemoryDatabase,
) -> None:
    old = NOW - timedelta(days=31)
    archive = store(memory_database.uri)
    archive.add_session(header(started=old))
    kept = SessionHeader(
        "kept", old.isoformat(), None, "video", "source", "en", "Kept", "", True
    )
    archive.add_session(kept)
    archive.close()
    archive = store(memory_database.uri, keep_for=KeepFor.NEVER)
    assert [(item.id, item.keep) for item in archive.list_sessions()] == [
        ("session-1", False),
        ("kept", True),
    ]
    archive.close()


@pytest.mark.parametrize("legacy", [KeepFor.DAYS_7, KeepFor.DAYS_30])
def test_legacy_finite_choice_preserves_archive_and_pauses_new_capture(
    memory_database: MemoryDatabase, legacy: KeepFor
) -> None:
    old = header(started=NOW - timedelta(days=60))
    seeded = store(memory_database.uri)
    seeded.add_session(old)
    seeded.add_lines(old, [line("preserved before the former cutoff")])
    seeded.close()

    pending = store(memory_database.uri, keep_for=legacy)
    assert [row.id for row in pending.list_sessions()] == [old.id]
    new = replace(header(started=NOW), id="new-session")
    pending.add_session(new)
    pending.add_lines(
        new,
        [replace(line("must wait for consent"), session_id=new.id)],
    )
    assert [row.id for row in pending.list_sessions()] == [old.id]
    pending.close()


@pytest.mark.real_fs(
    reason="verifies delete_all scrubs sentence bytes from on-disk History file"
)
def test_delete_all_scrubs_sentence_bytes(durable_history_file: Path) -> None:
    path = durable_history_file
    archive = store(path)
    archive.add_session(header())
    archive.add_lines(header(), [line("PLANTED UNIQUE SENTENCE")])
    archive.delete_all()
    archive.close()
    assert b"PLANTED UNIQUE SENTENCE" not in path.read_bytes()


def test_recorder_writes_off_calling_thread_and_switch_defaults_off() -> None:
    calling = threading.get_ident()
    written_on: list[int] = []
    done = threading.Event()

    def write(_header: SessionHeader, _lines: list[SessionLine]) -> None:
        written_on.append(threading.get_ident())
        done.set()

    recorder = SessionRecorder(write)
    recorder.finished(header(), line())
    assert not done.wait(0.05)
    recorder.enabled = True
    recorder.finished(header(), line())
    assert done.wait(1)
    recorder.close()
    assert written_on[0] != calling
    assert history_enabled({}) is False
    assert history_enabled({"history_enabled": True}) is True


def test_recorder_snapshots_caption_text_before_the_worker_reads_it() -> None:
    worker_entered = threading.Event()
    release_worker = threading.Event()
    written: list[SessionLine] = []

    def write(_header: SessionHeader, lines: list[SessionLine]) -> None:
        worker_entered.set()
        assert release_worker.wait(1)
        written.extend(lines)

    recorder = SessionRecorder(write, enabled=True)
    archive = CaptionArchiveSubscription(recorder, lambda: NOW, Retention())
    language = Language("en")
    translations = {language: "first translation"}
    links = {language: (WordLink((0, 5), (0, 5), True, 0.75),)}

    def update(caption: str, source: str, original: str) -> CaptionUpdate:
        return CaptionUpdate(
            CaptionId(caption),
            SourceId(source),
            CaptionKind.FINISHED,
            (Clause(original, translations, links),),
            language,
            (language,),
        )

    archive(update("one", "source-one", "first original"))
    assert worker_entered.wait(1)
    archive(update("two", "source-two", "second original"))
    first_ref = archive.line_for("one")
    second_ref = archive.line_for("two")
    assert first_ref is not None and second_ref is not None
    translations[language] = "changed after submission"
    links.clear()
    release_worker.set()
    assert recorder.flush()
    recorder.close()

    saved = {(item.session_id, item.number): item for item in written}
    assert (
        saved[(first_ref.session_id, first_ref.line_number)].original
        == "first original"
    )
    assert saved[(first_ref.session_id, first_ref.line_number)].translation == (
        "first translation"
    )
    assert saved[(second_ref.session_id, second_ref.line_number)].original == (
        "second original"
    )
    assert saved[(second_ref.session_id, second_ref.line_number)].translation == (
        "first translation"
    )
    assert json.loads(
        saved[(second_ref.session_id, second_ref.line_number)].links_json
    ) == [{"original": [0, 5], "translation": [0, 5], "key": True, "confidence": 0.75}]


def test_a_finished_caption_saves_its_word_times_and_links_with_the_line() -> None:
    written: list[SessionLine] = []
    recorder = SessionRecorder(
        lambda _header, lines: written.extend(lines), enabled=True
    )
    archive = CaptionArchiveSubscription(
        recorder, lambda: NOW, Retention(), perf_clock=lambda: 100.0
    )
    archive.describe = lambda _source: SourceFacts(
        AppFacts(AppCategory.MICROPHONE), mine=True
    )
    en = Language("en")
    archive(
        CaptionUpdate(
            CaptionId("timed"),
            SourceId("learner-mic"),
            CaptionKind.FINISHED,
            (
                Clause(
                    "hello",
                    {en: "hola"},
                    MappingProxyType({en: (WordLink((0, 5), (0, 4), True, 0.75),)}),
                    words=(WordTime((0, 5), 101.25, 101.75),),
                ),
            ),
            en,
            (en,),
            times=SpeechTimes(101.0, 102.0, 102.1, 102.2),
        )
    )
    assert recorder.flush()
    recorder.close()
    saved = written[0]
    assert (saved.spoken_language, saved.by_you, saved.source_id) == (
        "en",
        True,
        "learner-mic",
    )
    assert (saved.start_ms, saved.end_ms) == (1000, 2000)
    assert json.loads(saved.words_json) == [
        {"original": [0, 5], "start_ms": 1250, "end_ms": 1750}
    ]
    assert json.loads(saved.links_json) == [
        {
            "original": [0, 5],
            "translation": [0, 4],
            "key": True,
            "confidence": 0.75,
        }
    ]


def test_line_times_are_session_relative_and_the_origin_is_in_the_header() -> None:
    writes: list[tuple[SessionHeader, list[SessionLine]]] = []
    recorder = SessionRecorder(lambda h, lines: writes.append((h, lines)), enabled=True)
    archive = CaptionArchiveSubscription(
        recorder, lambda: NOW, Retention(), perf_clock=lambda: 40.0
    )
    archive(
        CaptionUpdate(
            CaptionId("one"),
            SourceId("source"),
            CaptionKind.FINISHED,
            (Clause("invented"),),
            Language("en"),
            times=SpeechTimes(42.0, 43.5, 44.0, 44.1),
        )
    )
    assert recorder.flush()
    recorder.close()
    saved_header, saved_lines = writes[0]
    assert saved_header.clock_origin_at == NOW.isoformat()
    assert (saved_lines[0].start_ms, saved_lines[0].end_ms) == (2000, 3500)


@pytest.fixture(scope="module")
def _v1_schema() -> bytes:
    fixture = Path(__file__).parent / "fixtures" / "history_v1.sql"
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(fixture.read_text(encoding="utf-8"))
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        return db.serialize()


@pytest.fixture
def v1_archive(_v1_schema: bytes) -> Iterator[sqlite3.Connection]:
    # Only migration needs a file. Build each pre-migration archive privately.
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(_v1_schema)
        yield db


def test_a_session_saved_before_the_migration_opens_with_empty_timings(
    memory_database: MemoryDatabase,
    v1_archive: sqlite3.Connection,
) -> None:
    old = SessionLine("old-session", 1, NOW.isoformat(), "legacy words", "")
    v1_archive.execute(
        "INSERT INTO sessions VALUES (?, ?, NULL, ?, ?, ?, ?, ?, 0, ?)",
        (
            old.session_id,
            NOW.isoformat(),
            "video",
            "old-source",
            "en",
            "Old session",
            "",
            _digest([(old.number, old.at, old.original, old.translation, None)]),
        ),
    )
    v1_archive.execute(
        "INSERT INTO lines VALUES (?, ?, ?, ?, ?, NULL)",
        (old.session_id, old.number, old.at, old.original, old.translation),
    )
    v1_archive.commit()
    memory_database.seed(v1_archive.serialize())
    archive = store(memory_database.uri)
    opened = archive.open_at("old-session", 1)[0]
    assert (opened.start_ms, opened.end_ms, opened.words_json, opened.links_json) == (
        None,
        None,
        "[]",
        "[]",
    )
    archive.close()


def test_editing_a_line_keeps_its_timings_and_marks_them_stale(
    archive: SqliteHistory,
) -> None:
    timed = replace(
        line("heard words"),
        start_ms=25,
        end_ms=500,
        words_json='[{"original":[0,5],"start_ms":25,"end_ms":200}]',
    )
    archive.add_lines(header(), [timed])
    archive.edit_line("session-1", 1, "corrected words", "invented", NOW.isoformat())
    edited = archive.open_at("session-1", 1)[0]
    assert (edited.start_ms, edited.end_ms, edited.words_json) == (
        timed.start_ms,
        timed.end_ms,
        timed.words_json,
    )
    assert edited.timings_stale


def test_recorder_batch_wait_has_one_deadline_from_its_first_line() -> None:
    let_worker_read_clock = threading.Event()
    # The first following line is available 4 ms into the window; handling it
    # advances the controlled clock past the original 5 ms deadline.
    clock_values = iter((0.0, 0.004, 0.008, 0.008, 0.008))

    def clock() -> float:
        assert let_worker_read_clock.wait(1)
        return next(clock_values)

    batches: list[list[SessionLine]] = []
    recorder = SessionRecorder(
        lambda _header, lines: batches.append(lines),
        enabled=True,
        batch_clock=clock,
    )
    recorder.finished(header(), line("first"))
    recorder.finished(header(), line("second"))
    recorder.finished(header(), line("third"))
    let_worker_read_clock.set()
    assert recorder.flush()
    recorder.close()

    assert [[item.original for item in batch] for batch in batches] == [
        ["first", "second"],
        ["third"],
    ]


def test_kept_text_never_enters_usage_logs_or_built_reports(
    memory_database: MemoryDatabase, caplog: pytest.LogCaptureFixture
) -> None:
    """History content stays in its archive when the neighbouring outputs build."""
    planted = "The invented lighthouse lesson ends beside a violet bridge."
    recorder = SessionRecorder(
        lambda _header, _lines: None,
        enabled=True,
        store_factory=lambda: store(memory_database.uri),
    )
    with caplog.at_level(logging.DEBUG):
        recorder.finished(header(), line(planted))
        assert recorder.flush()
    recorder.close()

    outbox = SqliteOutbox(":memory:")
    exchange = DataExchange(outbox, outbox, Heard(), "cedict")
    exchange.choose_consent(usage=True, crashes=False, exposures=False)
    summary = ListeningSessionEnded(
        speech_minutes=1,
        captions=1,
        source_category=SourceCategory.VIDEO,
        caption_mode="steady",
        delay_p50_ms=100,
        delay_p95_ms=200,
        rewrite_ratio=0,
        erasure_ratio=0,
        dropped=0,
        reconnects=0,
        live_interval_seconds=None,
    )
    assert exchange.usage(
        listening.SESSION_ENDED, listening.session_ended(summary), NOW
    )
    usage = "\n".join(item.body for item in outbox.waiting())

    built_feedback: list[object] = []
    built_problems: list[object] = []

    class Waiting:
        def add(self, report: object) -> None:
            built_feedback.append(report)

    app = AppInfo("0.1.16", "windows-11", "win-x64-alpha")
    submit_report_dialog(
        "problem",
        "A made-up problem",
        frozenset(),
        app,
        "session-1",
        tester=False,
        waiting_reports=Waiting(),  # type: ignore[arg-type]
        send_feedback=lambda: None,
        send_problem=built_problems.append,
    )
    submit_report_dialog(
        "problem",
        "A made-up problem",
        frozenset(),
        app,
        "session-1",
        tester=True,
        waiting_reports=Waiting(),  # type: ignore[arg-type]
        send_feedback=lambda: None,
        send_problem=built_problems.append,
    )

    archive = store(memory_database.uri)
    assert archive.open_at("session-1", 1)[0].original == planted
    for output in (usage, caplog.text, repr(built_feedback), repr(built_problems)):
        assert planted not in output
    # The committed server-plan snapshot remains the authority for this event.
    plan = (Path(__file__).parent / "tracking_plan" / "tracking-plan.yaml").read_text()
    assert listening.SESSION_ENDED in plan
    archive.close()
    outbox.close()


@pytest.mark.real_fs(
    reason="verifies AudioBuffer writes only History DB files into the profile directory"
)
def test_running_audio_buffer_writes_only_history_database_files(
    tmp_path: Path,
) -> None:
    profile = tmp_path / "profile"
    history = profile / "history"
    history.mkdir(parents=True)
    before = {p: p.stat().st_size for p in profile.rglob("*") if p.is_file()}

    audio = AudioBuffer(window=120.0)
    for second in range(120):
        audio.append(float(second), np.full(16_000, 0.125, dtype=np.float32))

    path = history / "history.db"
    recorder = SessionRecorder(
        lambda _header, _lines: None, enabled=True, store_factory=lambda: store(path)
    )
    recorder.finished(header(), line("An invented audio-buffer lesson."))
    assert recorder.flush()
    recorder.close()

    after = {p: p.stat().st_size for p in profile.rglob("*") if p.is_file()}
    changed = {p for p, size in after.items() if p not in before or before[p] != size}
    allowed = {"history.db", "history.db-wal", "history.db-shm", "history.db-journal"}
    assert {p.name for p in changed} <= allowed
    audio_extensions = {".wav", ".pcm", ".opus", ".ogg", ".flac", ".raw"}
    assert not [p for p in profile.rglob("*") if p.suffix.lower() in audio_extensions]


def test_edited_and_heard_text_round_trip_and_are_searchable(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    edited = SessionLine(
        "session-1", 1, NOW.isoformat(), "heard words", "invented", "fixed words"
    )
    archive.add_lines(header(), [edited])
    assert archive.open_at("session-1", 1) == [edited]
    assert archive.search_lines("heard") == [edited]
    assert archive.search_lines("fixed") == [edited]


def test_line_edit_round_trips_beside_as_heard_and_restore_deletes_it(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    heard = line("made-up words as heard")
    archive.add_lines(header(), [heard])
    archive.edit_line(
        "session-1",
        1,
        "learner's corrected words",
        "learner's corrected translation",
        "2026-11-28T00:01:00+00:00",
    )

    edited = archive.open_at("session-1", 1)[0]
    assert (edited.original, edited.translation) == (
        heard.original,
        heard.translation,
    )
    assert (
        edited.edited_original,
        edited.edited_translation,
        edited.edited_at,
    ) == (
        "learner's corrected words",
        "learner's corrected translation",
        "2026-11-28T00:01:00+00:00",
    )

    archive.restore_line("session-1", 1)
    assert archive.open_at("session-1", 1) == [heard]
    assert archive._db.execute("SELECT count(*) FROM line_edits").fetchone() == (0,)


def test_edit_and_restore_have_no_code_path_that_rewrites_lines(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    archive.add_lines(header(), [line()])

    def refuse_line_rewrite(
        action: int,
        _one: str | None,
        _two: str | None,
        _db: str | None,
        _trigger: str | None,
    ) -> int:
        if action == sqlite3.SQLITE_UPDATE and _one == "lines":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    archive._db.set_authorizer(refuse_line_rewrite)
    archive.add_lines(header(), [line("a duplicate cannot replace as heard")])
    archive.edit_line("session-1", 1, "corrected", "translated", NOW.isoformat())
    archive.restore_line("session-1", 1)
    assert archive.open_at("session-1", 1) == [line()]


def test_search_finds_as_heard_and_edited_text_and_says_which_matched(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    archive.add_lines(header(), [line("original planted phrase")])
    archive.edit_line(
        "session-1", 1, "corrected planted phrase", "new meaning", NOW.isoformat()
    )
    assert archive.search_lines("original planted")[0].matched == "original"
    assert archive.search_lines("corrected planted")[0].matched == "edited_original"
    assert archive.search_lines("new meaning")[0].matched == "edited_translation"


@pytest.mark.real_fs(
    reason="verifies delete_session scrubs correction bytes from on-disk History file"
)
def test_deleting_session_securely_removes_its_line_edits(
    durable_history_file: Path,
) -> None:
    path = durable_history_file
    archive = store(path, keep_for=KeepFor.FOREVER)
    archive.add_session(header())
    archive.add_lines(header(), [line()])
    archive.edit_line(
        "session-1", 1, "PLANTED UNIQUE CORRECTION", "made up", NOW.isoformat()
    )
    archive.delete_session("session-1")
    assert archive._db.execute("SELECT count(*) FROM line_edits").fetchone() == (0,)
    archive.close()
    assert b"PLANTED UNIQUE CORRECTION" not in path.read_bytes()


def test_search_index_matches_the_old_scan_in_every_history_language(
    archive: SqliteHistory,
) -> None:
    samples = [
        ("English invented CLOUD sentence", "cloud"),
        ("架空の日本語教材です", "日本語"),
        ("这是虚构的中文教材", "虚构"),
        ("هذا درس عربي خيالي", "عربي"),
        ("呢個係虛構嘅廣東話教材", "廣東話"),
        ("a literal 100% result", "100%"),
        ("a literal under_score result", "under_score"),
    ]
    expected: dict[str, list[SessionLine]] = {}
    for number, (text, query) in enumerate(samples, 1):
        item = SessionLine(
            "session-1",
            number,
            (NOW + timedelta(seconds=number)).isoformat(),
            text,
            "invented translation",
        )
        archive.add_session(header())
        archive.add_lines(header(), [item])
        expected[query] = [item]
    for query, wanted in expected.items():
        assert archive.search_lines(query.upper()) == wanted


def test_new_line_is_found_in_tail_then_after_idle_indexing(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    new = line("newly invented searchable line")
    archive.add_lines(header(), [new])
    assert archive._search_watermark() == 0
    assert archive.search_lines("searchable") == [new]
    assert archive.index_search_chunk() is False
    assert archive._search_watermark() > 0
    assert archive.search_lines("searchable") == [new]


def test_search_index_follows_an_edit_and_session_delete(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    before = line("invented text before rewrite")
    archive.add_lines(header(), [before])
    archive.index_search_chunk()
    archive.edit_line(
        before.session_id,
        before.number,
        "invented text after edit",
        before.translation,
        NOW.isoformat(),
    )
    after = archive.open_at("session-1", 1)[0]
    assert archive.search_lines("before")[0].matched == "original"
    assert archive.search_lines("after")[0].matched == "edited_original"
    assert after.original == before.original
    archive.delete_session("session-1")
    assert archive.search_lines("after") == []


def test_undo_snapshot_finds_a_no_content_session_beyond_the_visible_list(
    archive: SqliteHistory,
) -> None:
    target = replace(
        header(keep=True, started=NOW - timedelta(days=2)),
        id="durable-target",
        ended_at=(NOW - timedelta(days=2) + timedelta(minutes=7)).isoformat(),
        source_id="invented-player",
        title="Old invented lesson",
        notes="learner note",
        key_words="invented, old",
        duration_minutes=7,
    )
    archive.add_session(target)
    for number in range(1_001):
        archive.add_session(
            replace(
                header(keep=True, started=NOW + timedelta(seconds=number)),
                id=f"newer-{number}",
            )
        )

    assert target.id not in {item.id for item in archive.list_sessions(limit=1_000)}

    deleted = archive.delete_session_for_undo(target.id)
    assert deleted is not None
    assert deleted.header == target
    assert deleted.lines == ()
    archive.restore_session(deleted)
    assert archive.get_session(target.id) == target


@pytest.mark.real_fs(
    reason="verifies index_search_chunk yields to a separate connection's BEGIN IMMEDIATE lock"
)
def test_idle_search_index_yields_to_a_writer_and_retries(history_file: Path) -> None:
    archive = store(history_file, keep_for=KeepFor.FOREVER)
    session = header(keep=True)
    archive.add_lines(
        session,
        [SessionLine(session.id, 1, session.started_at, "invented backlog", "")],
    )
    archive._db.execute("PRAGMA busy_timeout=121")
    writer = sqlite3.connect(history_file)
    try:
        writer.execute("BEGIN IMMEDIATE")
        assert archive.index_search_chunk()
        assert archive._search_watermark() == 0
        assert not archive._db.in_transaction
        assert archive._db.execute("PRAGMA busy_timeout").fetchone() == (121,)
    finally:
        writer.close()
    assert not archive.index_search_chunk()
    assert archive._search_watermark() > 0
    assert archive.search_lines("invented backlog")[0].number == 1
    archive.close()


def check_search_index(archive: SqliteHistory) -> None:
    # Rank 1 also compares FTS5 postings with their external content tables.
    for table in ("lines_search", "line_edits_search"):
        archive._db.execute(
            f"INSERT INTO {table}({table}, rank) VALUES ('integrity-check', 1)"
        )


def test_a_line_reusing_an_indexed_rowid_is_still_found(archive: SqliteHistory) -> None:
    """SQLite gives a new row the highest rowid + 1, so a line written after
    the newest indexed one is deleted reuses its rowid: the watermark comes
    down with the delete, so the new line is in the scanned tail, then
    indexed, and never lost below the watermark."""
    archive.add_session(header())
    archive.add_lines(header(), [line("invented line deleted later")])
    archive.index_search_chunk()
    indexed_rowid = archive._search_watermark()
    archive.delete_session("session-1")
    assert archive._search_watermark() == 0
    archive.add_session(header())
    reused = line("invented line written again")
    archive.add_lines(header(), [reused])
    assert archive._db.execute("SELECT MAX(rowid) FROM lines").fetchone()[0] == (
        indexed_rowid
    )
    assert archive.search_lines("written again") == [reused]
    archive.index_search_chunk()
    assert archive.search_lines("written again") == [reused]
    check_search_index(archive)


def test_default_is_forever_and_four_thousand_lines_are_complete() -> None:
    from polyglotic_desktop.core.history.retention import DEFAULT_KEEP_FOR

    assert DEFAULT_KEEP_FOR is KeepFor.FOREVER
    scripts = (
        "A made-up Latin line",
        "架空の日本語字幕",
        "这是虚构的中文字幕",
        "هذا سطر عربي مختلق",
        "x" * 500,
    )
    lines = [
        SessionLine(
            "session-1",
            n,
            NOW.isoformat(),
            f"{scripts[n % len(scripts)]} {n}",
            f"invented {n} {scripts[-(n % len(scripts)) - 1]}",
        )
        for n in range(4000)
    ]
    with closing(store(Path(":memory:"), keep_for=DEFAULT_KEEP_FOR)) as history:
        history.add_session(header())
        history.add_lines(header(), lines)
        assert history.open_at("session-1", 0, limit=5000) == lines


def test_schema_text_only(archive: SqliteHistory) -> None:
    application_tables = (
        "sessions",
        "lines",
        "marks",
        "heard_in",
        "line_edits",
        "state",
        "session_key_words",
    )
    columns = [
        (name, column[1].upper(), column[2].upper())
        for name in application_tables
        for column in archive._db.execute(f"PRAGMA table_info({name})")
    ]
    assert all(kind != "BLOB" for _, _, kind in columns)
    assert all("AUDIO" not in name for _, name, _ in columns)
    assert ("lines", "ORIGINAL", "TEXT") in columns


@pytest.mark.real_fs(reason="verifies space_used tracks on-disk SQLite page allocation")
def test_space_used_follows_the_fixture_archive(history_file: Path) -> None:
    # Measure real file allocation as rows are added to the initialized schema.
    with closing(store(history_file)) as archive:
        empty = archive.space_used()
        archive.add_session(header())
        archive.add_lines(
            header(),
            [
                SessionLine("session-1", n, NOW.isoformat(), "x" * 500, "y" * 500)
                for n in range(100)
            ],
        )

        assert archive.space_used() > empty
        page_size = archive._db.execute("PRAGMA page_size").fetchone()[0]
        assert archive.space_used() % page_size == 0


def test_local_history_paths() -> None:
    assert history_path(platform="win32", environ={"LOCALAPPDATA": "C:/Local"}) == Path(
        "C:/Local/Polyglotic Data/history.db"
    )
    assert legacy_windows_history_path(
        platform="win32", environ={"LOCALAPPDATA": "C:/Local"}
    ) == Path("C:/Local/Polyglotic/history.db")
    assert legacy_windows_history_path(platform="win32", environ={}) is None
    assert legacy_windows_history_path(platform="darwin", environ={}) is None
    assert legacy_windows_history_path(platform="linux", environ={}) is None
    assert history_path(platform="darwin", home=Path("/Users/me")) == Path(
        "/Users/me/Library/Application Support/Polyglotic/history.db"
    )
    assert history_path(platform="linux", environ={}, home=Path("/home/me")) == Path(
        "/home/me/.local/share/polyglotic/history.db"
    )


@pytest.mark.real_fs(
    reason="verifies legacy Windows History DB and WAL/SHM sidecar relocation on disk"
)
def test_legacy_windows_history_relocates_with_sidecars_and_keeps_app_files(
    tmp_path: Path,
    _history_schema: bytes,
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = tmp_path / "Polyglotic" / "history.db"
    target = history_path(platform="win32", environ=env)
    app_exe = legacy.parent / "Polyglotic.exe"
    app_dll = legacy.parent / "current" / "app.dll"

    _seed_uncheckpointed_wal_archive(
        tmp_path / "staging" / "history.db",
        legacy,
        _history_schema,
        session=header(),
        committed="committed line",
        wal_only="wal-only line",
    )

    app_exe.write_bytes(b"velopack-stub")
    app_dll.parent.mkdir(parents=True)
    app_dll.write_bytes(b"app-binary")

    assert resolve_default_archive_path(platform="win32", environ=env) == target
    assert target.is_file()
    assert target.with_name("history.db-wal").is_file()
    assert target.with_name("history.db-shm").is_file()
    assert not legacy.exists()
    assert not legacy.with_name("history.db-wal").exists()
    assert not legacy.with_name("history.db-shm").exists()
    assert app_exe.read_bytes() == b"velopack-stub"
    assert app_dll.read_bytes() == b"app-binary"

    reopened = store(target, keep_for=KeepFor.FOREVER)
    try:
        assert [row.original for row in reopened.open_at("session-1", 1)] == [
            "committed line",
            "wal-only line",
        ]
    finally:
        reopened.close()

    before = target.read_bytes()
    assert resolve_default_archive_path(platform="win32", environ=env) == target
    assert target.read_bytes() == before


def _seed_closed_archive(
    path: Path, schema: bytes, session_id: str, text: str, *, keep: bool = False
) -> None:
    """Populate a fresh copy at the exact path the Windows launcher inspects."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(schema)
    with closing(store(path)) as archive:
        archive.add_lines(
            replace(header(keep=keep), id=session_id),
            [SessionLine(session_id, 1, NOW.isoformat(), text, "")],
        )


@pytest.mark.real_fs(
    reason="verifies legacy Windows relocation never overwrites an existing target file"
)
def test_legacy_windows_history_never_overwrites_existing_target(
    tmp_path: Path,
    _history_schema: bytes,
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    target = history_path(platform="win32", environ=env)
    legacy = tmp_path / "Polyglotic" / "history.db"

    _seed_closed_archive(target, _history_schema, "current", "current archive line")
    _seed_closed_archive(legacy, _history_schema, "stale", "stale legacy line")
    legacy.with_name("history.db-wal").write_bytes(b"stale-wal")
    legacy.with_name("history.db-shm").write_bytes(b"stale-shm")

    assert resolve_default_archive_path(platform="win32", environ=env) == target
    assert legacy.is_file()
    assert legacy.with_name("history.db-wal").read_bytes() == b"stale-wal"
    assert not target.with_name("history.db-wal").exists()

    reopened = store(target, keep_for=KeepFor.FOREVER)
    try:
        assert [row.original for row in reopened.open_at("current", 1)] == [
            "current archive line"
        ]
        assert reopened.get_session("stale") is None
    finally:
        reopened.close()


@pytest.mark.real_fs(
    reason="verifies failed legacy Windows rename preserves sidecars on disk"
)
def test_legacy_windows_history_os_error_rolls_back_sidecars_and_does_not_fail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    target = history_path(platform="win32", environ=env)
    legacy = tmp_path / "Polyglotic" / "history.db"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"db-bytes")
    legacy.with_name("history.db-wal").write_bytes(b"wal-bytes")
    legacy.with_name("history.db-shm").write_bytes(b"shm-bytes")

    real_rename = Path.rename

    def blocked_db_rename(self: Path, dest: Path) -> Path:
        if self == legacy:
            raise PermissionError("locked by another process")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", blocked_db_rename)

    assert resolve_default_archive_path(platform="win32", environ=env) == legacy
    assert not target.exists()
    assert not target.with_name("history.db-wal").exists()
    assert not target.with_name("history.db-shm").exists()
    assert legacy.read_bytes() == b"db-bytes"
    assert legacy.with_name("history.db-wal").read_bytes() == b"wal-bytes"
    assert legacy.with_name("history.db-shm").read_bytes() == b"shm-bytes"


@pytest.mark.real_fs(
    reason="verifies prepare_history detects legacy on-disk archive and persists hold flag"
)
def test_prepare_history_and_prior_data_detect_legacy_windows_archive(
    tmp_path: Path,
) -> None:
    from polyglotic_desktop.adapters.json_settings import JsonSettingsStore
    from polyglotic_desktop.app.history_rollout import HISTORY_UPGRADE_HOLD, HistoryHold
    from polyglotic_desktop.main.history_startup import _prior_data, prepare_history
    from polyglotic_desktop.ports.settings import SettingsFileState, SettingsRead

    env = {"LOCALAPPDATA": str(tmp_path)}
    data = tmp_path / "Polyglotic Data"
    data.mkdir(parents=True)
    target = history_path(platform="win32", environ=env)
    legacy = tmp_path / "Polyglotic" / "history.db"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"legacy-archive")

    assert _prior_data(data, target, platform="win32", environ=env) is True

    # Real paths distinguish legacy data from a new profile. No later launch
    # consumes this choice, so keep the upgrade hold in the settings store.
    with closing(
        JsonSettingsStore(tmp_path / "Roaming" / "settings.json")
    ) as settings_store:
        settings_store.preserve_file()
        decision = prepare_history(
            settings_store,
            SettingsRead(SettingsFileState.MISSING, None),
            data,
            target,
            platform="win32",
            environ=env,
        )
        assert decision is HistoryHold.NEEDS_CHOICE
        assert settings_store.load()[HISTORY_UPGRADE_HOLD] is True

    private_data = tmp_path / "private-profile"
    private_data.mkdir()
    assert (
        _prior_data(
            private_data,
            private_data / "history.db",
            platform="win32",
            environ=env,
        )
        is False
    )


@pytest.mark.real_fs(
    reason="verifies release_archive_path relocates only on non-private Windows launches"
)
def test_release_archive_path_relocates_only_on_windows_release_launches(
    tmp_path: Path,
    _history_schema: bytes,
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = tmp_path / "Polyglotic" / "history.db"
    _seed_closed_archive(legacy, _history_schema, "legacy", "moved on release launch")

    # Private --data or non-release profiles never touch the legacy release archive.
    private_data = tmp_path / "preview-or-data"
    assert (
        release_archive_path(
            private_data, private_profile=True, platform="win32", environ=env
        )
        == private_data / "history.db"
    )
    assert legacy.is_file()

    # Release launch relocates legacy archive into Polyglotic Data/history.db.
    resolved = release_archive_path(
        tmp_path / "Polyglotic Data",
        private_profile=False,
        platform="win32",
        environ=env,
    )
    assert resolved == tmp_path / "Polyglotic Data" / "history.db"
    assert resolved is not None
    assert resolved.is_file()
    assert not legacy.exists()
    reopened = store(resolved, keep_for=KeepFor.FOREVER)
    try:
        assert [row.original for row in reopened.open_at("legacy", 1)] == [
            "moved on release launch"
        ]
    finally:
        reopened.close()


@pytest.mark.real_fs(
    reason="verifies unavailable relocation lock preserves all files on disk"
)
def test_unavailable_relocation_lock_preserves_every_file_and_defers_history(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = tmp_path / "Polyglotic" / "history.db"
    target = tmp_path / "Polyglotic Data" / "history.db"
    target.parent.mkdir()
    legacy.parent.mkdir()
    files = {
        legacy: b"archive",
        legacy.with_name("history.db-wal"): b"kept lines",
        target.with_name("history.db-wal"): b"untouched wal",
        target.with_name("history.db-shm"): b"untouched shm",
    }
    for path, content in files.items():
        path.write_bytes(content)

    def unavailable(destination: Path) -> nullcontext[bool]:
        assert destination == target
        return nullcontext(False)

    monkeypatch.setattr(
        "polyglotic_desktop.main.history_startup.history_relocation_lock", unavailable
    )
    assert (
        release_archive_path(
            target.parent, private_profile=False, platform="win32", environ=env
        )
        is None
    )
    for path in (legacy, target):
        with archive_for_open(path, platform="win32", environ=env) as resolved:
            assert resolved is None
    assert {p: p.read_bytes() for p in tmp_path.glob("*/*")} == files


def _seed_uncheckpointed_wal_archive(
    staging: Path,
    dest: Path,
    schema: bytes,
    *,
    session: SessionHeader,
    committed: str,
    wal_only: str,
) -> None:
    """Create a real SQLite archive with an uncheckpointed WAL frame and SHM sidecar."""
    staging.parent.mkdir()
    staging.write_bytes(schema)
    writer = store(staging, keep_for=KeepFor.FOREVER)
    writer.add_lines(
        session,
        [SessionLine(session.id, 1, NOW.isoformat(), committed, "")],
    )
    reader = store(staging, keep_for=KeepFor.FOREVER)
    reader._db.execute("BEGIN")
    reader._db.execute("SELECT COUNT(*) FROM sessions").fetchone()
    writer._db.execute("PRAGMA wal_autocheckpoint = 0")
    writer.add_lines(
        session,
        [SessionLine(session.id, 2, NOW.isoformat(), wal_only, "")],
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        src = staging.with_name(f"{staging.name}{suffix}")
        assert src.is_file()
        dest.with_name(f"{dest.name}{suffix}").write_bytes(src.read_bytes())
    reader._db.execute("ROLLBACK")
    reader.close()
    writer.close()


@pytest.mark.real_fs(
    reason="verifies relocation PermissionError fallback and retry on disk"
)
def test_release_archive_path_falls_back_to_legacy_on_permission_error_and_retries(
    tmp_path: Path, _history_schema: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = tmp_path / "Polyglotic" / "history.db"
    target = history_path(platform="win32", environ=env)
    _seed_closed_archive(
        legacy, _history_schema, "kept-pre-020", "kept before 0.2.0", keep=True
    )

    real_rename = Path.rename
    block_rename = True

    def transient_permission_error(self: Path, dest: Path) -> Path:
        if block_rename and self == legacy:
            raise PermissionError("transient lock on legacy archive")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", transient_permission_error)

    # Launch 1: transient PermissionError falls back to legacy; never creates empty target.
    launch1_path = release_archive_path(
        target.parent, private_profile=False, platform="win32", environ=env
    )
    assert launch1_path == legacy
    assert launch1_path is not None
    assert not target.exists()
    assert not target.with_name(".relocating-history").exists()
    launch1 = store(launch1_path, keep_for=KeepFor.FOREVER)
    try:
        rows = launch1.list_sessions()
        assert [(row.id, row.keep) for row in rows] == [("kept-pre-020", True)]
        assert [row.original for row in launch1.open_at("kept-pre-020", 1)] == [
            "kept before 0.2.0"
        ]
    finally:
        launch1.close()
    assert not target.exists()

    # Launch 2: normal rename relocates kept-pre-020 cleanly into Polyglotic Data\history.db.
    block_rename = False
    launch2_path = release_archive_path(
        target.parent, private_profile=False, platform="win32", environ=env
    )
    assert launch2_path == target
    assert launch2_path is not None
    assert target.is_file()
    assert not legacy.exists()
    assert not target.with_name(".relocating-history").exists()
    launch2 = store(launch2_path, keep_for=KeepFor.FOREVER)
    try:
        rows = launch2.list_sessions()
        assert [(row.id, row.keep) for row in rows] == [("kept-pre-020", True)]
        assert [row.original for row in launch2.open_at("kept-pre-020", 1)] == [
            "kept before 0.2.0"
        ]
    finally:
        launch2.close()


@pytest.mark.real_fs(reason="verifies relocation removes stale target WAL/SHM on disk")
def test_relocate_removes_stale_target_wal_when_clean_legacy_has_no_wal(
    tmp_path: Path,
    _history_schema: bytes,
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = tmp_path / "Polyglotic" / "history.db"
    target = history_path(platform="win32", environ=env)
    _seed_closed_archive(
        legacy, _history_schema, "clean-legacy", "clean closed line", keep=True
    )
    assert not legacy.with_name("history.db-wal").is_file()
    assert not legacy.with_name("history.db-shm").is_file()

    target.parent.mkdir(parents=True)
    target_wal = target.with_name("history.db-wal")
    target_shm = target.with_name("history.db-shm")
    target_wal.write_bytes(b"stale-orphan-wal")
    target_shm.write_bytes(b"stale-orphan-shm")

    assert resolve_default_archive_path(platform="win32", environ=env) == target
    assert target.is_file()
    assert not legacy.exists()
    assert not target_wal.exists()
    assert not target_shm.exists()
    assert not target.with_name(".relocating-history").exists()

    reopened = store(target, keep_for=KeepFor.FOREVER)
    try:
        assert [row.original for row in reopened.open_at("clean-legacy", 1)] == [
            "clean closed line"
        ]
    finally:
        reopened.close()


@pytest.mark.real_fs(
    reason="verifies relocation moves legacy WAL/SHM and cleans stale target sidecars"
)
def test_relocate_removes_stale_target_sidecars_and_moves_legacy_wal_and_shm(
    tmp_path: Path,
    _history_schema: bytes,
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = tmp_path / "Polyglotic" / "history.db"
    target = history_path(platform="win32", environ=env)
    _seed_uncheckpointed_wal_archive(
        tmp_path / "staging" / "history.db",
        legacy,
        _history_schema,
        session=replace(header(keep=True), id="wal-legacy"),
        committed="committed line",
        wal_only="wal-only line",
    )

    target.parent.mkdir(parents=True)
    target_wal = target.with_name("history.db-wal")
    target_shm = target.with_name("history.db-shm")
    target_wal.write_bytes(b"stale-target-wal")
    target_shm.write_bytes(b"stale-target-shm")

    assert resolve_default_archive_path(platform="win32", environ=env) == target
    assert target.is_file()
    assert target_wal.is_file()
    assert target_shm.is_file()
    assert not legacy.exists()
    assert not legacy.with_name("history.db-wal").exists()
    assert not legacy.with_name("history.db-shm").exists()
    assert not target.with_name(".relocating-history").exists()

    reopened = store(target, keep_for=KeepFor.FOREVER)
    try:
        assert [row.original for row in reopened.open_at("wal-legacy", 1)] == [
            "committed line",
            "wal-only line",
        ]
    finally:
        reopened.close()


@pytest.mark.real_fs(
    reason="verifies interrupted relocation marker preserves target WAL across retry"
)
def test_relocate_preserves_target_wal_when_relocating_marker_is_present(
    tmp_path: Path, _history_schema: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = tmp_path / "Polyglotic" / "history.db"
    target = history_path(platform="win32", environ=env)
    _seed_uncheckpointed_wal_archive(
        tmp_path / "staging" / "history.db",
        legacy,
        _history_schema,
        session=replace(header(keep=True), id="interrupted-move"),
        committed="committed before crash",
        wal_only="wal moved before crash",
    )

    # Simulate power loss after moving legacy -wal (and leaving a stale target -shm
    # alongside legacy -shm) while marker is still present and target DB is absent.
    target.parent.mkdir(parents=True)
    marker = target.with_name(".relocating-history")
    marker.write_bytes(b"")
    target_wal = target.with_name("history.db-wal")
    target_shm = target.with_name("history.db-shm")
    legacy.with_name("history.db-wal").rename(target_wal)
    target_shm.write_bytes(legacy.with_name("history.db-shm").read_bytes())
    assert not target.exists()
    assert legacy.with_name("history.db-shm").is_file()

    # A compound error on the resumed attempt (both DB move and WAL rollback blocked)
    # must keep both marker and target_wal for the next retry.
    real_rename = Path.rename
    fail_once = True

    def fail_resumed_rename(self: Path, dest: Path) -> Path:
        if fail_once and self in (legacy, target_wal):
            raise PermissionError("still locked on first retry")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", fail_resumed_rename)
    assert resolve_default_archive_path(platform="win32", environ=env) is None
    assert marker.is_file()
    assert target_wal.is_file()
    assert legacy.is_file()
    assert not target.exists()

    # Once unlocked, resumed relocation preserves target_wal and leaves no orphan legacy_shm.
    fail_once = False
    assert resolve_default_archive_path(platform="win32", environ=env) == target
    assert target.is_file()
    assert target_wal.is_file()
    assert not legacy.exists()
    assert not legacy.with_name("history.db-shm").exists()
    assert not marker.exists()

    reopened = store(target, keep_for=KeepFor.FOREVER)
    try:
        assert [row.original for row in reopened.open_at("interrupted-move", 1)] == [
            "committed before crash",
            "wal moved before crash",
        ]
    finally:
        reopened.close()


@pytest.fixture(scope="module")
def _two_session_wal_archive(
    tmp_path_factory: pytest.TempPathFactory,
    _history_schema: bytes,
) -> tuple[tuple[str, bytes], ...]:
    """Capture s1-ckpt in the database and s1-wal only in the live WAL."""
    staging = tmp_path_factory.mktemp("wal") / "history.db"
    staging.write_bytes(_history_schema)
    writer = store(staging, keep_for=KeepFor.FOREVER)
    writer.add_lines(
        replace(header(keep=True), id="s1-ckpt"),
        [SessionLine("s1-ckpt", 1, NOW.isoformat(), "checkpointed session", "")],
    )
    writer._db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    reader = store(staging, keep_for=KeepFor.FOREVER)
    reader._db.execute("BEGIN")
    reader._db.execute("SELECT COUNT(*) FROM sessions").fetchone()
    writer._db.execute("PRAGMA wal_autocheckpoint = 0")
    writer.add_lines(
        replace(header(keep=True), id="s1-wal"),
        [SessionLine("s1-wal", 1, NOW.isoformat(), "wal-only session", "")],
    )
    try:
        # Closing the last connection would checkpoint the second session.
        files = []
        for suffix in ("", "-wal", "-shm"):
            src = Path(f"{staging}{suffix}")
            assert src.is_file()
            files.append((suffix, src.read_bytes()))
        return tuple(files)
    finally:
        reader._db.execute("ROLLBACK")
        reader.close()
        writer.close()


@pytest.fixture
def legacy_wal_archive(
    tmp_path: Path, _two_session_wal_archive: tuple[tuple[str, bytes], ...]
) -> Path:
    legacy = tmp_path / "Polyglotic" / "history.db"
    legacy.parent.mkdir()
    for suffix, data in _two_session_wal_archive:
        Path(f"{legacy}{suffix}").write_bytes(data)
    return legacy


@pytest.mark.real_fs(
    reason="verifies resumed relocation failure rolls WAL/SHM back to legacy on disk"
)
def test_resumed_relocation_failure_reunites_wal_for_fallback_and_recovers(
    tmp_path: Path, legacy_wal_archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = legacy_wal_archive
    target = history_path(platform="win32", environ=env)

    # Simulate an interrupted move: sidecars moved to target with marker present, DB still at legacy.
    target.parent.mkdir(parents=True)
    marker = target.with_name(".relocating-history")
    marker.write_bytes(b"")
    legacy_wal = legacy.with_name("history.db-wal")
    legacy_shm = legacy.with_name("history.db-shm")
    target_wal = target.with_name("history.db-wal")
    target_shm = target.with_name("history.db-shm")
    legacy_shm.rename(target_shm)
    legacy_wal.rename(target_wal)
    assert not target.exists()
    assert not legacy_wal.exists()
    assert not legacy_shm.exists()

    real_rename = Path.rename
    block_legacy = True

    def blocked_legacy_rename(self: Path, dest: Path) -> Path:
        if block_legacy and self == legacy:
            raise PermissionError("transient lock on legacy archive")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", blocked_legacy_rename)

    # Launch 2: resumed relocation fails -> rolls target_wal/shm back to legacy and clears marker.
    launch2_path = release_archive_path(
        target.parent, private_profile=False, platform="win32", environ=env
    )
    assert launch2_path == legacy
    assert launch2_path is not None
    assert not target.exists()
    assert not target_wal.exists()
    assert not target_shm.exists()
    assert not marker.exists()
    assert legacy_wal.is_file()
    assert legacy_shm.is_file()

    # Fallback opens reunited legacy with both s1-ckpt and s1-wal visible, and saves s2-kept.
    launch2 = store(launch2_path, keep_for=KeepFor.FOREVER)
    try:
        assert {row.id for row in launch2.list_sessions()} == {"s1-ckpt", "s1-wal"}
        launch2.add_lines(
            replace(header(keep=True), id="s2-kept"),
            [SessionLine("s2-kept", 1, NOW.isoformat(), "kept during fallback", "")],
        )
    finally:
        launch2.close()
    assert not target.exists()

    # Launch 3: lock cleared -> relocates all three sessions intact into Polyglotic Data\history.db.
    block_legacy = False
    launch3_path = release_archive_path(
        target.parent, private_profile=False, platform="win32", environ=env
    )
    assert launch3_path == target
    assert launch3_path is not None
    assert target.is_file()
    assert not legacy.exists()
    assert not marker.exists()

    launch3 = store(launch3_path, keep_for=KeepFor.FOREVER)
    try:
        rows = launch3.list_sessions()
        assert {(row.id, row.keep) for row in rows} == {
            ("s1-ckpt", True),
            ("s1-wal", True),
            ("s2-kept", True),
        }
        assert [row.original for row in launch3.open_at("s1-ckpt", 1)] == [
            "checkpointed session"
        ]
        assert [row.original for row in launch3.open_at("s1-wal", 1)] == [
            "wal-only session"
        ]
        assert [row.original for row in launch3.open_at("s2-kept", 1)] == [
            "kept during fallback"
        ]
    finally:
        launch3.close()


@pytest.mark.real_fs(
    reason="verifies split-WAL compound failure fails closed leaving files untouched"
)
def test_split_wal_relocation_fails_closed_without_opening_legacy_or_target(
    tmp_path: Path, legacy_wal_archive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    legacy = legacy_wal_archive
    target = history_path(platform="win32", environ=env)

    target.parent.mkdir(parents=True)
    marker = target.with_name(".relocating-history")
    marker.write_bytes(b"")
    legacy_wal = legacy.with_name("history.db-wal")
    legacy_shm = legacy.with_name("history.db-shm")
    target_wal = target.with_name("history.db-wal")
    target_shm = target.with_name("history.db-shm")
    legacy_shm.rename(target_shm)
    legacy_wal.rename(target_wal)
    legacy_before = legacy.read_bytes()
    wal_before = target_wal.read_bytes()

    real_rename = Path.rename
    block_both = True

    def compound_permission_error(self: Path, dest: Path) -> Path:
        if block_both and self in (legacy, target_wal):
            raise PermissionError("locked during resumed relocation and rollback")
        return real_rename(self, dest)

    monkeypatch.setattr(Path, "rename", compound_permission_error)

    # Launch 2: both forward move and rollback fail -> fail closed (None), leave files untouched.
    launch2_path = release_archive_path(
        target.parent, private_profile=False, platform="win32", environ=env
    )
    assert launch2_path is None
    for path in (target, legacy):
        with archive_for_open(path, platform="win32", environ=env) as resolved:
            assert resolved is None
    private = tmp_path / "private" / "history.db"
    with archive_for_open(private, platform="win32", environ=env) as resolved:
        assert resolved == private
    assert not target.exists()
    assert marker.is_file()
    assert legacy.read_bytes() == legacy_before
    assert target_wal.read_bytes() == wal_before

    # Launch 3: locks cleared -> relocation finishes and recovers both s1-ckpt and s1-wal.
    block_both = False
    launch3_path = release_archive_path(
        target.parent, private_profile=False, platform="win32", environ=env
    )
    assert launch3_path == target
    assert launch3_path is not None
    assert target.is_file()
    assert not legacy.exists()
    assert not marker.exists()

    with archive_for_open(launch3_path, platform="win32", environ=env) as resolved:
        assert resolved == target
        launch3 = store(resolved, keep_for=KeepFor.FOREVER)
    try:
        assert {(row.id, row.keep) for row in launch3.list_sessions()} == {
            ("s1-ckpt", True),
            ("s1-wal", True),
        }
        assert [row.original for row in launch3.open_at("s1-ckpt", 1)] == [
            "checkpointed session"
        ]
        assert [row.original for row in launch3.open_at("s1-wal", 1)] == [
            "wal-only session"
        ]
    finally:
        launch3.close()


@pytest.mark.real_fs(reason="verifies orphan relocation marker cleanup on disk")
def test_relocate_unlinks_orphan_marker_when_legacy_and_target_wal_are_absent(
    tmp_path: Path,
) -> None:
    env = {"LOCALAPPDATA": str(tmp_path)}
    target = history_path(platform="win32", environ=env)
    target.parent.mkdir(parents=True)
    marker = target.with_name(".relocating-history")
    marker.write_bytes(b"")

    assert resolve_default_archive_path(platform="win32", environ=env) == target
    assert not marker.exists()

    # Preserve marker if target_wal still exists without target or legacy.
    target_wal = target.with_name("history.db-wal")
    target_wal.write_bytes(b"orphan-wal")
    marker.write_bytes(b"")
    assert resolve_default_archive_path(platform="win32", environ=env) is None
    assert marker.is_file()
    assert target_wal.read_bytes() == b"orphan-wal"


def test_real_recorder_constructs_and_writes_store_on_worker(
    memory_database: MemoryDatabase,
) -> None:
    from polyglotic_desktop.app.sessions import sqlite_recorder

    recorder = sqlite_recorder(
        lambda: store(memory_database.uri, keep_for=KeepFor.FOREVER), enabled=True
    )
    recorder.finished(header(), line())
    recorder.close()
    archive = store(memory_database.uri, keep_for=KeepFor.FOREVER)
    assert archive.open_at("session-1", 1) == [line()]
    archive.close()


def test_recent_read_failure_does_not_stop_the_history_worker(
    memory_database: MemoryDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the session query should consume the one-shot interrupt, never
    # a search index update while the test thread is scheduling the read.
    from polyglotic_desktop.app import session_recorder, sessions

    monkeypatch.setattr(session_recorder, "SEARCH_INDEX_IDLE_SECONDS", None)
    armed = threading.Event()

    def interrupt() -> int:
        if armed.is_set():
            armed.clear()
            return 1
        return 0

    def open_store() -> SqliteHistory:
        archive = store(memory_database.uri)
        archive._db.set_progress_handler(interrupt, 1)
        return archive

    second = replace(line(), number=2, original="After interruption")
    with closing(sessions.sqlite_recorder(open_store, enabled=True)) as recorder:
        recorder.finished(header(), line())
        assert recorder.flush()
        armed.set()
        assert recorder.recent_sessions(limit=3).result(timeout=5) == ()
        assert not armed.is_set()

        recorder.finished(header(), second)
        assert recorder.flush()
        (saved,) = recorder.recent_sessions(limit=3).result(timeout=5)
        assert saved.id == header().id

    with closing(store(memory_database.uri)) as reader:
        assert reader.lines_after(saved.id, None, limit=3) == [line(), second]


def test_session_list_error_does_not_report_an_empty_archive(
    archive: SqliteHistory,
) -> None:
    # The retention confirmation asks for one row before discarding History.
    archive.add_lines(header(), [line()])
    archive._db.set_progress_handler(lambda: 1, 1)
    try:
        with pytest.raises(OSError):
            archive.list_sessions(limit=1)
    finally:
        archive._db.set_progress_handler(None, 0)
    assert [item.id for item in archive.list_sessions(limit=1)] == [header().id]


def test_disabled_real_recorder_never_creates_file(tmp_path: Path) -> None:
    from polyglotic_desktop.app.sessions import caption_archive, sqlite_recorder

    path = tmp_path / "history.db"
    recorder = sqlite_recorder(lambda: store(path), enabled=False)
    recorder.finished(header(), line())
    assert recorder.recent_sessions(limit=3).result(timeout=5) == ()
    recorder.close()
    assert not path.exists()
    assert (
        caption_archive(
            lambda: store(path), rules=Retention(), now=lambda: NOW, enabled=False
        )
        is None
    )
    assert not path.exists()


def test_an_old_call_marked_session_reads_as_an_ordinary_session(
    archive: SqliteHistory,
) -> None:
    old = header("call")
    archive.add_session(old)
    archive.add_lines(old, [line()])
    assert archive.open_at("session-1", 1) == [line()]
    assert archive.list_sessions()[0].app_category == "call"


def test_lines_added_after_the_last_extend_the_digest_and_a_duplicate_is_ignored(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    made_up = [
        SessionLine("session-1", n, NOW.isoformat(), f"made up {n}", "invented")
        for n in range(1, 7)
    ]
    archive.add_lines(header(), made_up[:3])
    archive.add_lines(header(), made_up[3:])
    archive.check("session-1")
    duplicate = SessionLine(
        "session-1", 2, NOW.isoformat(), "rewritten", "changed", "fixed"
    )
    archive.add_lines(header(), [duplicate])
    archive.check("session-1")
    assert archive.open_at("session-1", 2, limit=1) == [made_up[1]]


def test_v1_ladder_opens_a_preexisting_database(
    memory_database: MemoryDatabase, _v1_schema: bytes
) -> None:
    memory_database.seed(_v1_schema)
    archive = store(memory_database.uri)
    assert archive._db.execute("PRAGMA user_version").fetchone() == (5,)
    assert archive.list_sessions() == []
    archive.close()


def test_session_name_notes_and_key_words_survive_reopening(
    memory_database: MemoryDatabase,
) -> None:
    archive = store(memory_database.uri)
    archive.add_session(header())
    archive.update_session(
        "session-1", title="Renamed", notes="Remember this", key_words="alpha beta"
    )
    archive.close()

    reopened = store(memory_database.uri)
    assert reopened.list_sessions() == [
        replace(
            header(), title="Renamed", notes="Remember this", key_words="alpha beta"
        )
    ]
    reopened.close()


def test_v1_migration_searches_backlog_and_accepts_write_before_indexing(
    memory_database: MemoryDatabase,
    v1_archive: sqlite3.Connection,
) -> None:
    v1_archive.execute(
        "INSERT INTO sessions VALUES (?, ?, NULL, ?, ?, ?, ?, ?, 0, ?)",
        (
            "old",
            NOW.isoformat(),
            "video",
            "made-up",
            "en",
            "Invented",
            "",
            "not checked in this test",
        ),
    )
    old = SessionLine("old", 1, NOW.isoformat(), "legacy invented phrase", "")
    v1_archive.execute(
        "INSERT INTO lines VALUES (?, ?, ?, ?, ?, NULL)",
        (old.session_id, old.number, old.at, old.original, old.translation),
    )
    v1_archive.commit()
    memory_database.seed(v1_archive.serialize())
    archive = store(memory_database.uri)
    assert archive._search_watermark() == 0
    assert archive.search_lines("legacy") == [old]
    new_header = SessionHeader(
        "new", NOW.isoformat(), None, "video", "made-up", "en", "New", "", False
    )
    new = SessionLine("new", 1, NOW.isoformat(), "fresh invented phrase", "")
    archive.add_session(new_header)
    archive.add_lines(new_header, [new])
    assert archive.search_lines("fresh") == [new]
    while archive.index_search_chunk():
        pass
    assert archive.search_lines("legacy") == [old]
    archive.close()


def test_a_planted_skipped_index_chunk_is_caught_by_integrity_check(
    archive: SqliteHistory,
) -> None:
    archive.add_session(header())
    archive.add_lines(header(), [line("planted index fault")])
    rowid = archive._db.execute("SELECT max(rowid) FROM lines").fetchone()[0]
    archive._db.execute(
        "UPDATE state SET value=? WHERE key='search_indexed_through'", (rowid,)
    )
    archive._db.commit()
    with pytest.raises(sqlite3.DatabaseError) as error:
        check_search_index(archive)
    assert error.value.sqlite_errorcode == sqlite3.SQLITE_CORRUPT_VTAB


@pytest.mark.parametrize("choice", list(KeepFor))
def test_every_keep_duration_has_an_expiry_rule(
    choice: KeepFor, memory_database: MemoryDatabase
) -> None:
    # Each choice opens an independent connection to an already populated
    # archive. Startup and legacy-choice tests also reopen real files.
    with closing(store(memory_database.uri)) as seed:
        old = header(started=NOW - timedelta(days=400))
        seed.add_lines(old, [line("Existing caption")])
    with closing(store(memory_database.uri, keep_for=choice)) as archive:
        assert archive.open_at(header().id, 0)[0].original == "Existing caption"
        new = replace(header(), id="new")
        archive.add_lines(new, [replace(line(), session_id=new.id)])
        assert (archive.get_session(new.id) is not None) == (
            choice in {KeepFor.FOREVER, KeepFor.ASK}
        )


def test_never_keep_microphone_and_interface_thread_guard() -> None:
    archive = store(Path(":memory:"), keep_for=KeepFor.NEVER)
    ordinary = header()
    archive.add_session(ordinary)
    archive.add_lines(ordinary, [line()])
    assert archive.list_sessions() == []
    mic = header("microphone", keep=True)
    archive.add_session(mic)
    archive.add_lines(mic, [line()])
    assert archive.open_at("session-1", 0) == [line()]

    errors: list[BaseException] = []
    worker = threading.Thread(
        target=lambda: _capture_error(
            lambda: archive.add_lines(ordinary, [line()]), errors
        )
    )
    worker.start()
    worker.join()
    assert isinstance(errors[0], RuntimeError)
    archive.close()

    excluded = SqliteHistory(
        Path(":memory:"), rules=Retention(KeepFor.FOREVER, frozenset({"local-source"}))
    )
    excluded.add_session(header(keep=True))
    assert excluded.list_sessions() == []
    excluded.close()


def _capture_error(call: object, errors: list[BaseException]) -> None:
    try:
        assert callable(call)
        call()
    except RuntimeError as error:  # test helper records the worker's exception
        errors.append(error)


def test_the_worker_idles_slowly_once_nothing_waits_to_be_indexed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The worker stops polling when the search index is caught up."""
    import time

    from polyglotic_desktop.app import session_recorder, sessions

    monkeypatch.setattr(session_recorder, "SEARCH_INDEX_IDLE_SECONDS", 0.01)
    turns: list[bool] = []

    class Indexed:
        def index_search_chunk(self) -> bool:
            turns.append(False)
            return False

        def close(self) -> None:
            pass

    recorder = sessions.SessionRecorder(
        lambda _header, _lines: None,
        enabled=True,
        store_factory=lambda: Indexed(),  # type: ignore[arg-type, return-value]
    )
    time.sleep(0.3)
    recorder.close()
    assert len(turns) == 1


def test_retention_changes_affect_only_future_capture() -> None:
    from polyglotic_desktop.app.sessions import sqlite_recorder

    history_db = MemoryDatabase()
    learning_db = MemoryDatabase()
    with closing(history_db.connect()), closing(learning_db.connect()):
        recorder = sqlite_recorder(
            lambda: store(history_db.uri, keep_for=KeepFor.DAYS_30),
            enabled=True,
        )
        old = header(started=NOW - timedelta(days=8))
        recorder.finished(old, line())
        recorder.set_retention(Retention(KeepFor.DAYS_7))
        archive = store(history_db.uri, keep_for=KeepFor.FOREVER)
        assert archive.list_sessions() == []
        archive.close()

        from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore
        from polyglotic_desktop.ports.learning import (
            StoredSentence,
            StoredSentencePart,
        )

        learning = SqliteLearningStore(learning_db.uri)
        saved = StoredSentence(
            "saved-1",
            "learner's made-up saved copy",
            "invented translation",
            (
                StoredSentencePart(
                    "learner's made-up saved copy", "invented translation", (), ""
                ),
            ),
            "en",
            NOW,
        )
        learning.save_sentence(saved)
        recorder.set_retention(Retention())
        recorder.finished(header(), line())
        assert recorder.flush()
        before_never = store(history_db.uri)
        assert before_never.get_session(header().id) is not None
        before_never.close()
        recorder.set_retention(Retention(KeepFor.NEVER))
        recorder.finished(
            replace(header(), id="later"), replace(line(), session_id="later")
        )
        assert recorder.flush()
        recorder.close()
        reopened = store(history_db.uri, keep_for=KeepFor.NEVER)
        assert reopened.get_session(header().id) is not None
        assert reopened.get_session("later") is None
        reopened.close()
        learning.close()
        learning = SqliteLearningStore(learning_db.uri)
        assert learning.saved_sentences() == [saved]
        learning.close()


def test_timed_out_keep_leaves_existing_rows_unmarked(
    memory_database: MemoryDatabase,
) -> None:
    """A deadline cancels only a Keep request the worker has not claimed."""
    entered = threading.Event()
    release = threading.Event()

    class GatedStore:
        def __init__(self) -> None:
            self.archive = store(memory_database.uri, keep_for=KeepFor.FOREVER)

        def add_lines(
            self,
            item: SessionHeader,
            lines: Iterable[SessionLine],
            heard: Iterable[tuple[str, int]] = (),
        ) -> bool:
            entered.set()
            assert release.wait(5)
            return self.archive.add_lines(item, lines, heard)

        def __getattr__(self, name: str) -> object:
            return getattr(self.archive, name)

    recorder = SessionRecorder(
        lambda _header, _lines: None,
        enabled=True,
        store_factory=GatedStore,  # type: ignore[arg-type]
    )
    recorder.finished(header(), line())
    assert entered.wait(5)
    timed_out = (
        recorder.keep_existing(),
        recorder.delete_existing(),
        recorder.delete_all((), lambda _ids: pytest.fail("Cancelled audio cleanup")),
    )
    assert all(command.cancel() for command in timed_out)
    release.set()
    assert recorder.flush()

    archive = store(memory_database.uri, keep_for=KeepFor.FOREVER)
    assert [row.keep for row in archive.list_sessions()] == [False]
    archive.close()

    retry = recorder.keep_existing()
    assert retry.result(5)
    recorder.close()
    archive = store(memory_database.uri, keep_for=KeepFor.FOREVER)
    assert [row.keep for row in archive.list_sessions()] == [True]
    archive.close()


@pytest.mark.real_fs(
    reason="verifies durable cross-connection delete_all and pending_audio_deletions on disk"
)
@pytest.mark.parametrize("cleanup_succeeds", [True, False], ids=["committed", "retry"])
def test_bulk_worker_acknowledges_delete_all_after_durable_audio_cleanup(
    durable_history_file: Path, cleanup_succeeds: bool
) -> None:
    path = durable_history_file
    entered = threading.Event()
    release = threading.Event()
    requested: list[tuple[str, ...]] = []
    first = header()
    unmarked = replace(first, id="unmarked")
    next_session = replace(first, id="later")

    def discard_audio(ids: tuple[str, ...]) -> None:
        requested.append(ids)
        entered.set()
        assert release.wait(5)
        if not cleanup_succeeds:
            raise OSError("synthetic audio cleanup failure")

    recorder = SessionRecorder(
        lambda _header, _lines: None, enabled=True, store_factory=lambda: store(path)
    )
    try:
        recorder.finished(first, line())
        assert recorder.keep_existing().result(5)
        recorder.finished(unmarked, replace(line(), session_id=unmarked.id))
        assert recorder.delete_existing().result(5)

        with closing(store(path)) as archive:
            (kept,) = archive.list_sessions()
            assert kept.id == first.id and kept.keep
        ids = (first.id, "audio-only")
        finished = recorder.delete_all(("audio-only",), discard_audio)
        assert entered.wait(5)
        assert not finished.done()
        assert not finished.cancel()

        # A second connection sees the archive deletion and journal before
        # the worker can acknowledge cleanup or handle the next caption.
        with closing(store(path)) as archive:
            assert archive.list_sessions() == []
            assert archive.pending_audio_deletions() == ids
        recorder.finished(next_session, replace(line(), session_id=next_session.id))
        release.set()

        if cleanup_succeeds:
            assert finished.result(5)
        else:
            with pytest.raises(OSError, match="synthetic audio cleanup failure"):
                finished.result(5)
        assert recorder.flush()
    finally:
        release.set()
        recorder.close()

    assert requested == [ids]
    with closing(store(path)) as archive:
        assert [row.id for row in archive.list_sessions()] == [next_session.id]
        assert archive.pending_audio_deletions() == (() if cleanup_succeeds else ids)


@pytest.mark.real_fs(
    reason="verifies delete_all scrubs sentence bytes from DB, WAL, and journal files"
)
def test_delete_all_scrubs_database_wal_and_journal(durable_history_file: Path) -> None:
    path = durable_history_file
    archive = store(path)
    archive._db.execute("PRAGMA journal_mode=WAL")
    archive.add_session(header())
    archive.add_lines(header(), [line("PLANTED WAL SENTENCE")])
    archive.delete_all()
    archive.close()
    for candidate in (path, Path(f"{path}-wal"), Path(f"{path}-journal")):
        if candidate.exists():
            assert b"PLANTED WAL SENTENCE" not in candidate.read_bytes()


def test_marks_heard_cap_and_discard_cascade(archive: SqliteHistory) -> None:
    archive.add_lines(
        header(),
        [
            SessionLine(
                "session-1",
                n,
                (NOW + timedelta(minutes=n)).isoformat(),
                f"line {n}",
                "",
            )
            for n in range(12)
        ],
    )
    mark = SessionMark("session-1", 1, "sentence", "saved-1", 0, 4)
    archive.add_mark(mark)
    assert archive.marks("session-1") == [mark]
    archive.add_heard("session-1", (("word", n) for n in range(12)))
    assert archive._db.execute(
        "SELECT count(*) FROM heard_in WHERE word_id='word'"
    ).fetchone() == (10,)
    heard = archive.heard_in("word")
    assert [item.line.number for item in heard] == list(range(11, 1, -1))
    assert heard[0].heard_at == "2026-11-28T00:11:00+00:00"
    archive.delete_session("session-1")
    assert archive._db.execute("SELECT count(*) FROM marks").fetchone() == (0,)
    assert archive._db.execute("SELECT count(*) FROM heard_in").fetchone() == (0,)


def test_delete_unkept_sessions_queues_pending_audio_deletions_atomically(
    archive: SqliteHistory,
) -> None:
    unkept = replace(header(), id="unkept", keep=False)
    kept = replace(header(), id="kept", keep=True)
    archive.add_session(unkept)
    archive.add_session(kept)
    archive._db.execute(
        "CREATE TRIGGER fail_unkept_delete AFTER DELETE ON sessions "
        "BEGIN SELECT RAISE(ABORT, 'synthetic failure'); END"
    )
    archive._db.commit()

    with pytest.raises(sqlite3.IntegrityError, match="synthetic failure"):
        archive.delete_unkept_sessions()

    assert not archive._db.in_transaction
    assert archive.pending_audio_deletions() == ()
    assert {row.id for row in archive.list_sessions()} == {"unkept", "kept"}

    archive._db.execute("DROP TRIGGER fail_unkept_delete")
    archive._db.commit()
    deleted = archive.delete_unkept_sessions()
    assert deleted == ("unkept",)
    assert archive.pending_audio_deletions() == ("unkept",)
    assert [row.id for row in archive.list_sessions()] == ["kept"]


def test_close_orphaned_sessions_uses_last_line_or_start_and_respects_rules(
    memory_database: MemoryDatabase,
) -> None:
    first = NOW - timedelta(hours=2)
    last_line_at = first + timedelta(minutes=3, seconds=42)
    ended_at = first + timedelta(minutes=10)
    archive = SqliteHistory(memory_database.uri, rules=Retention(KeepFor.FOREVER))
    try:
        with_lines = replace(header(started=first), id="with-lines")
        archive.add_lines(
            with_lines,
            [
                SessionLine("with-lines", 1, first.isoformat(), "first", ""),
                SessionLine("with-lines", 2, last_line_at.isoformat(), "last", ""),
            ],
        )
        empty = replace(header(started=first), id="empty")
        archive.add_session(empty)
        owned = replace(header(started=NOW), id="owned")
        archive.add_session(owned)
        already = replace(
            header(started=first), id="already-ended", ended_at=ended_at.isoformat()
        )
        archive.add_session(already)
        excluded_unkept = replace(
            header(started=first, keep=False),
            id="excluded-unkept",
            source_id="Private.exe",
        )
        archive.add_lines(
            excluded_unkept,
            [SessionLine("excluded-unkept", 1, first.isoformat(), "secret", "")],
        )
        excluded_kept = replace(
            header(started=first, keep=True),
            id="excluded-kept",
            source_id="Private.exe",
        )
        archive.add_session(excluded_kept)
    finally:
        archive.close()

    reopened = SqliteHistory(
        memory_database.uri,
        rules=Retention(KeepFor.FOREVER, frozenset({"Private.exe"})),
    )
    try:
        closed = reopened.close_orphaned_sessions(exclude=("owned",))
        assert set(closed) == {"with-lines", "empty", "excluded-kept"}
        assert reopened.get_session("with-lines").ended_at == last_line_at.isoformat()  # type: ignore[union-attr]
        assert reopened.get_session("empty").ended_at == first.isoformat()  # type: ignore[union-attr]
        assert reopened.get_session("owned").ended_at is None  # type: ignore[union-attr]
        assert reopened.get_session("already-ended").ended_at == ended_at.isoformat()  # type: ignore[union-attr]
        assert reopened.get_session("excluded-unkept") is None
        assert "excluded-unkept" in reopened.pending_audio_deletions()
        assert reopened.get_session("excluded-kept").ended_at == first.isoformat()  # type: ignore[union-attr]
        reopened.check("with-lines")
        reopened.check("empty")
    finally:
        reopened.close()


def test_lines_for_refs_dense_range_preserves_order_edits_and_missing_refs(
    archive: SqliteHistory,
) -> None:
    first = replace(header(), id="session-a", source_id="app-a")
    second = replace(header(), id="session-b", source_id="app-b")
    archive.add_lines(
        first,
        [
            SessionLine(
                first.id,
                n,
                (NOW + timedelta(seconds=n * 2)).isoformat(),
                f"a-{n}",
                f"ta-{n}",
            )
            for n in range(40)
        ],
    )
    archive.add_lines(
        second,
        [
            SessionLine(
                second.id,
                n,
                (NOW + timedelta(seconds=n * 2 + 1)).isoformat(),
                f"b-{n}",
                f"tb-{n}",
            )
            for n in range(40)
        ],
    )
    archive.edit_line(
        first.id,
        5,
        "a-5-fixed",
        "ta-5-fixed",
        (NOW + timedelta(minutes=1)).isoformat(),
    )
    refs = [
        ref for n in range(40) for ref in (LineRef(first.id, n), LineRef(second.id, n))
    ]
    refs.append(LineRef(first.id, 999))
    loaded = archive.lines_for_refs(refs)
    assert len(loaded) == 80
    assert [(row.session_id, row.number) for row in loaded] == [
        (ref.session_id, ref.line_number) for ref in refs[:-1]
    ]
    assert loaded[10].edited_original == "a-5-fixed"
    assert loaded[10].edited_translation == "ta-5-fixed"
    assert archive.lines_for_refs([]) == []


def test_recorder_batches_finished_captions_and_wakes_immediately_on_flush(
    memory_database: MemoryDatabase,
) -> None:
    subscription = caption_archive(
        lambda: SqliteHistory(memory_database.uri, rules=Retention(KeepFor.FOREVER)),
        rules=Retention(KeepFor.FOREVER),
        now=lambda: NOW,
        enabled=True,
    )
    assert subscription is not None
    try:
        for n in range(1, 6):
            subscription(
                CaptionUpdate(
                    CaptionId(f"c-{n}"),
                    SourceId("app"),
                    CaptionKind.FINISHED,
                    (Clause(f"Line {n}", {Language("es"): f"Linea {n}"}),),
                    Language("en"),
                    (Language("en"),),
                )
            )
        assert subscription.recorder.flush(5)
        (latest,) = subscription.recorder.recent_sessions(limit=1).result(timeout=5)
    finally:
        subscription.close()
    reader = SqliteHistory(memory_database.uri, rules=Retention(KeepFor.FOREVER))
    try:
        loaded = reader.lines_after(latest.id, None, limit=10)
        assert [row.original for row in loaded] == [f"Line {n}" for n in range(1, 6)]
    finally:
        reader.close()


@pytest.mark.real_fs(
    reason="verifies file-backed History configures WAL/NORMAL sync and scrubs WAL bytes"
)
def test_history_uses_wal_normal_sync_and_scrubs_wal_on_discard(
    tmp_path: Path,
) -> None:
    path = tmp_path / "history.db"
    files = (path, Path(f"{path}-wal"), Path(f"{path}-journal"))
    with closing(store(path)) as archive:
        assert archive._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert archive._db.execute("PRAGMA synchronous").fetchone() == (1,)
        for key in ("first", "second"):
            session = replace(
                header(),
                id=key,
                ended_at=NOW.isoformat(),
                notes="notes",
                key_words="key words",
            )
            assert archive.add_lines(
                session, [replace(line(f"PLANTED {key}"), session_id=key)]
            )

        for key, audio in (("first", False), ("second", True)):
            marker = f"PLANTED {key}".encode()
            assert any(marker in file.read_bytes() for file in files if file.exists())
            saved = archive.get_session(key)
            assert saved is not None and saved.key_words == "key words"
            assert archive.discard_session(key, discard_audio=audio)
            assert archive.audio_deletion_pending(key) is audio
            assert archive.get_session(key) is None
            assert archive.line_count(key) == 0
            assert (
                archive._db.execute(
                    "SELECT 1 FROM session_key_words WHERE session_id=?", (key,)
                ).fetchone()
                is None
            )
            for file in files:
                if file.exists():
                    assert marker not in file.read_bytes()


@pytest.mark.real_fs(
    reason="verifies existing=True opens without write lock against a live BEGIN IMMEDIATE connection"
)
def test_existing_history_reopens_without_write_lock(history_file: Path) -> None:
    """Reopening an up-to-date WAL archive with existing=True must not acquire
    a write lock while another connection holds BEGIN IMMEDIATE."""
    with closing(store(history_file)) as initial:
        initial.add_lines(header(), [line("stored before reopen")])
    writer = sqlite3.connect(history_file)
    try:
        writer.execute("BEGIN IMMEDIATE")
        with closing(
            SqliteHistory(history_file, rules=Retention(KeepFor.FOREVER), existing=True)
        ) as reopened:
            assert [row.original for row in reopened.open_at("session-1", 1)] == [
                "stored before reopen"
            ]
    finally:
        writer.close()


def test_existing_history_repairs_missing_aux_table_at_current_schema(
    memory_database: MemoryDatabase,
) -> None:
    """If an auxiliary table is missing at SCHEMA_VERSION, existing=True
    recreates it on reopen."""
    store(memory_database.uri).close()
    db = memory_database.connect()
    try:
        db.execute("DROP TABLE pending_live_discards")
        db.commit()
    finally:
        db.close()
    with closing(
        SqliteHistory(
            memory_database.uri, rules=Retention(KeepFor.FOREVER), existing=True
        )
    ) as reopened:
        row = reopened._db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='pending_live_discards'"
        ).fetchone()
        assert row == ("pending_live_discards",)
