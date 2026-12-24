"""The caption archive starts its writer on demand and drains it on close."""

import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest
from tests.test_history_calls import START, update

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

RULES = Retention(KeepFor.FOREVER)
AT = START.isoformat()
HEADER = SessionHeader("prior", AT, None, "video", "app", "en", "", "", False)


def test_unused_archive_does_not_launch_a_writer() -> None:
    opened = threading.Event()

    def store() -> SqliteHistory:
        opened.set()
        return SqliteHistory(Path(":memory:"), rules=RULES)

    before = set(threading.enumerate())
    archive = caption_archive(store, rules=RULES, now=lambda: START, enabled=True)
    assert archive is not None
    with closing(archive):
        started = set(threading.enumerate()) - before
        assert not any(thread.name == "history-store" for thread in started)
    assert not opened.is_set()


def test_first_caption_and_immediate_close_drain_once(history_file: Path) -> None:
    # Reopen after shutdown to check the durable line and session end together.
    saved: list[str] = []
    archive = caption_archive(
        lambda: SqliteHistory(history_file, rules=RULES),
        rules=RULES,
        now=lambda: START,
        enabled=True,
        saved=saved.append,
    )
    assert archive is not None
    with closing(archive):
        ref = archive(update("video", "First line"))
    assert ref is not None
    with closing(SqliteHistory(history_file, rules=RULES)) as reopened:
        rows = reopened.lines_after(ref.session_id, None, limit=2)
        assert [(row.number, row.original) for row in rows] == [(1, "First line")]
        header = reopened.get_session(ref.session_id)
        assert header is not None and header.ended_at == AT
    assert saved == [ref.session_id, ref.session_id]  # Commit, then confirmed end.


def test_concurrent_first_writes_share_one_worker() -> None:
    workers: list[threading.Thread] = []

    def store() -> SqliteHistory:
        workers.append(threading.current_thread())
        return SqliteHistory(Path(":memory:"), rules=RULES)

    archive = caption_archive(store, rules=RULES, now=lambda: START, enabled=True)
    assert archive is not None
    recorder = archive.recorder
    together = threading.Barrier(2, timeout=5)

    def submit(session: str) -> None:
        together.wait()
        recorder.finished(
            replace(HEADER, id=session), SessionLine(session, 1, AT, session, "")
        )

    with closing(archive):
        with ThreadPoolExecutor(max_workers=2) as callers:
            list(callers.map(submit, ("one", "two")))
        rows = recorder.recent_sessions(3).result(timeout=5)
        assert [row.id for row in rows] == ["two", "one"]
    (worker,) = workers
    assert worker.name == "history-store" and not worker.is_alive()


def test_first_write_racing_close_is_either_drained_or_rejected() -> None:
    saved: list[str] = []
    archive = caption_archive(
        lambda: SqliteHistory(Path(":memory:"), rules=RULES),
        rules=RULES,
        now=lambda: START,
        enabled=True,
        saved=saved.append,
    )
    assert archive is not None
    together = threading.Barrier(2, timeout=5)
    line = SessionLine(HEADER.id, 1, AT, "First line", "")

    def write() -> None:
        together.wait()
        archive.recorder.finished(HEADER, line)

    with ThreadPoolExecutor(max_workers=1) as caller:
        submitted = caller.submit(write)
        together.wait()
        archive.close()
    if submitted.exception() is None:
        assert saved == [HEADER.id]
    else:
        with pytest.raises(RuntimeError, match="closed"):
            submitted.result()
        assert not saved
    assert not archive.recorder.first_commit_pending(HEADER.id)


def seeded_store() -> SqliteHistory:
    store = SqliteHistory(Path(":memory:"), rules=RULES)
    store.add_session(HEADER)
    return store


def test_first_read_needs_no_write_and_preserves_fifo() -> None:
    archive = caption_archive(
        seeded_store, rules=RULES, now=lambda: START, enabled=True
    )
    assert archive is not None
    with closing(archive):
        assert archive.recorder.recent_sessions(3).result(timeout=5) == (HEADER,)
        ref = archive(update("video", "Temporary"))
        assert ref is not None
        before = archive.recorder.recent_sessions(3)
        archive.delete_session(ref.session_id)
        after = archive.recorder.recent_sessions(3)
        assert {h.id for h in before.result(timeout=5)} == {HEADER.id, ref.session_id}
        assert after.result(timeout=5) == (HEADER,)


def test_first_delete_commits_without_waiting_for_a_read() -> None:
    deleted = threading.Event()
    archive = caption_archive(
        seeded_store,
        rules=RULES,
        now=lambda: START,
        enabled=True,
        saved=lambda _session: deleted.set(),
    )
    assert archive is not None
    with closing(archive):
        archive.delete_session(HEADER.id)
        assert deleted.wait(5)
        assert archive.recorder.recent_sessions(3).result(timeout=5) == ()


def test_first_open_failure_reports_once_then_recovers_on_the_same_worker() -> None:
    available = threading.Event()
    failed = threading.Event()
    notices: list[str] = []
    workers: set[threading.Thread] = set()

    def store() -> SqliteHistory:
        workers.add(threading.current_thread())
        if not available.is_set():
            raise OSError
        return SqliteHistory(Path(":memory:"), rules=RULES)

    def report_failure() -> None:
        notices.append("failed")
        failed.set()

    archive = caption_archive(
        store,
        rules=RULES,
        now=lambda: START,
        enabled=True,
        saved=notices.append,
        failed=report_failure,
    )
    assert archive is not None
    with closing(archive):
        first = archive(update("video", "Unavailable"))
        assert first is not None and failed.wait(5)
        assert archive.finish_session().complete.result(timeout=5) == {}
        assert not archive.recorder.first_commit_pending(first.session_id)
        available.set()
        next_line = archive(update("video", "Available"))
        assert next_line is not None
        assert archive.finish_session().complete.result(timeout=5) == {
            "video": (next_line.session_id, 1)
        }
    assert notices == [
        "failed",
        first.session_id,
        next_line.session_id,
        next_line.session_id,
    ]
    (worker,) = workers
    assert worker.name == "history-store" and not worker.is_alive()


@pytest.mark.parametrize("used", [False, True])
def test_late_home_and_retention_callbacks_cannot_restart_a_closed_archive(
    used: bool,
) -> None:
    opened: list[threading.Thread] = []

    def store() -> SqliteHistory:
        opened.append(threading.current_thread())
        return seeded_store()

    archive = caption_archive(store, rules=RULES, now=lambda: START, enabled=True)
    assert archive is not None
    if used:
        assert archive.recorder.recent_sessions(3).result(timeout=5) == (HEADER,)
    archive.close()
    archive.queue_retention(Retention(KeepFor.NEVER))
    recent = archive.recorder.recent_sessions(3)
    with pytest.raises(RuntimeError, match="closed"):
        archive.recorder.header(HEADER)
    archive.close()
    assert recent.cancelled()
    assert not archive.recorder.first_commit_pending(HEADER.id)
    assert len(opened) == int(used)
    assert not any(worker.is_alive() for worker in opened)
