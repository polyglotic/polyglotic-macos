"""Words' "Heard in": History links saved words to kept lines. Driven from the caption
archive the app feeds, through
History's worker, to the file; the captions are invented."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median

import pytest
from tools.pytest_budgets_not_judged import budgets_not_judged

from polyglotic_desktop.adapters.sqlite_history import HEARD_IN_MOST, SqliteHistory
from polyglotic_desktop.app.sessions import (
    CaptionArchiveSubscription,
    caption_archive,
)
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
    Language,
)
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ports.history import SessionHeader, SessionLine

START = datetime(2026, 12, 10, 4, tzinfo=UTC)
SAVED = ("gato", "perro")


class Clock:
    now = START

    def __call__(self) -> datetime:
        return self.now


def finished(text: str, n: int) -> CaptionUpdate:
    language = Language("es")
    return CaptionUpdate(
        CaptionId(f"caption-{n}"),
        SourceId("video"),
        CaptionKind.FINISHED,
        (Clause(text),),
        language,
        (language,),
    )


class SavedWords:
    """A stand-in for the learner's saved words, recording the thread it
    was asked on."""

    def __init__(self) -> None:
        self.threads: list[str] = []

    def __call__(self, update: CaptionUpdate) -> Iterable[str]:
        self.threads.append(threading.current_thread().name)
        text = " ".join(clause.original for clause in update.clauses)
        return [word for word in SAVED if word in text.split()]


def open_live(
    path: Path,
    clock: Clock,
    saved_words: SavedWords,
    *,
    archive_rules: Retention | None = None,
    store_rules: Retention | None = None,
) -> CaptionArchiveSubscription:
    live = caption_archive(
        lambda: SqliteHistory(path, rules=store_rules or Retention()),
        rules=archive_rules or Retention(),
        now=clock,
        enabled=True,
        saved_words=saved_words,
    )
    assert live is not None
    return live


def say(live: CaptionArchiveSubscription, clock: Clock, *texts: str) -> None:
    for n, text in enumerate(texts):
        live(finished(text, n))
        clock.now += timedelta(seconds=1)


def heard(path: Path, word: str) -> list[str]:
    archive = SqliteHistory(path, rules=Retention())
    try:
        return [item.line.original for item in archive.heard_in(word)]
    finally:
        archive.close()


def test_a_finished_caption_links_its_saved_words_to_the_kept_line(
    history_file: Path,
) -> None:
    clock = Clock()
    live = open_live(history_file, clock, SavedWords())
    say(live, clock, "el gato duerme", "nada aquí", "el perro y el gato")
    live.close()
    assert heard(history_file, "gato") == ["el perro y el gato", "el gato duerme"]
    assert heard(history_file, "perro") == ["el perro y el gato"]
    assert heard(history_file, "nada") == []


def test_saved_words_are_found_and_written_on_historys_worker_only() -> None:
    clock = Clock()
    saved_words = SavedWords()
    live = open_live(Path(":memory:"), clock, saved_words)
    say(live, clock, "el gato duerme", "el perro corre")
    live.close()
    assert saved_words.threads == ["history-store", "history-store"]
    assert threading.current_thread().name not in saved_words.threads


def test_a_word_keeps_only_its_newest_heard_in_lines(history_file: Path) -> None:
    clock = Clock()
    live = open_live(history_file, clock, SavedWords())
    say(live, clock, *(f"gato {n}" for n in range(HEARD_IN_MOST + 2)))
    live.close()
    assert HEARD_IN_MOST == 10
    assert heard(history_file, "gato") == [f"gato {n}" for n in range(11, 1, -1)]


def test_nothing_is_linked_when_history_keeps_nothing(tmp_path: Path) -> None:
    path = tmp_path / "history.db"
    clock = Clock()
    saved_words = SavedWords()
    live = open_live(path, clock, saved_words, archive_rules=Retention(KeepFor.NEVER))
    say(live, clock, "el gato duerme")
    live.close()
    assert saved_words.threads == []
    assert not path.exists() or heard(path, "gato") == []


def test_no_link_when_the_store_refuses_the_line(history_file: Path) -> None:
    """History was switched to keep nothing after the caption was queued:
    the store refuses the line, and its links go with it."""
    clock = Clock()
    live = open_live(
        history_file, clock, SavedWords(), store_rules=Retention(KeepFor.NEVER)
    )
    say(live, clock, "el gato duerme")
    live.close()
    archive = SqliteHistory(history_file, rules=Retention())
    try:
        assert archive._db.execute("SELECT count(*) FROM lines").fetchone() == (0,)
        assert archive._db.execute("SELECT count(*) FROM heard_in").fetchone() == (0,)
    finally:
        archive.close()


def test_deleting_the_session_deletes_its_heard_in_links(history_file: Path) -> None:
    clock = Clock()
    live = open_live(history_file, clock, SavedWords())
    say(live, clock, "el gato duerme", "el perro corre")
    live.close()
    archive = SqliteHistory(history_file, rules=Retention())
    try:
        (session,) = archive.list_sessions()
        assert len(archive.heard_in("gato")) == 1
        archive.delete_session(session.id)
        assert archive._db.execute("SELECT count(*) FROM heard_in").fetchone() == (0,)
    finally:
        archive.close()


@pytest.mark.timing
def test_heard_in_links_add_little_to_a_batch_write(tmp_path: Path) -> None:
    """The write cost of the links, per caption batch of 50 lines with 3
    saved words each (printed for the report; a loose ceiling here)."""
    header = SessionHeader(
        "s", START.isoformat(), None, "video", "video", "es", "", "", True
    )

    def batch(start: int) -> list[SessionLine]:
        return [
            SessionLine("s", n, (START + timedelta(seconds=n)).isoformat(), f"l{n}", "")
            for n in range(start, start + 50)
        ]

    def cost(path: Path, links: int) -> float:
        archive = SqliteHistory(path, rules=Retention())
        took = []
        try:
            archive.add_session(header)
            for round_ in range(20):
                lines = batch(round_ * 50 + 1)
                heard = [
                    (f"w{(line.number + k) % 40}", line.number)
                    for line in lines
                    for k in range(links)
                ]
                began = time.perf_counter()
                archive.add_lines(header, lines, heard)
                took.append(time.perf_counter() - began)
        finally:
            archive.close()
        return median(took) * 1000

    plain = cost(tmp_path / "plain.db", 0)
    linked = cost(tmp_path / "linked.db", 3)
    print(f"\n50-line batch: {plain:.2f} ms plain, {linked:.2f} ms with 150 links")
    if not budgets_not_judged():
        assert linked - plain < 20


def test_heard_in_wraps_sqlite_errors_as_history_read_error(history_file: Path) -> None:
    from polyglotic_desktop.ports.history import HistoryReadError

    archive = SqliteHistory(history_file, rules=Retention())
    archive.close()
    with pytest.raises(HistoryReadError):
        archive.heard_in("gato")
