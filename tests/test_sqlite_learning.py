"""The learning store on disk (adapters.sqlite_learning): everything the
port keeps survives closing and reopening; a file from a newer app is
refused; legacy categories remain in storage."""

import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from tests.learning.fakes import Clock, words_of
from tests.learning.test_vocabulary import ENTRIES, eid, lookup
from tools.rebuild_fixtures.learning import DEFAULT_OUT
from tools.rebuild_fixtures.store_dump import materialise

from polyglotic_desktop.adapters import sqlite_learning
from polyglotic_desktop.adapters.sqlite_learning import (
    VERSION,
    LearningStoreDamagedError,
    LearningStoreFormatError,
    SqliteLearningStore,
)
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.learning.statuses import StatusRecord, StatusSource
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.shared import Level, WordStatus
from polyglotic_desktop.ports.learning import (
    LearningDataProblem,
    StoredAnkiExport,
    StoredCoverage,
    StoredDeckWord,
    StoredExposures,
    StoredLevel,
    StoredListening,
    StoredLookups,
    StoredSavedWord,
    StoredSentence,
    StoredSentencePart,
    StoredStatus,
)

AT = datetime(2026, 11, 4, 9, 30, 15, 250000, tzinfo=UTC)


def _remove_later_schema(db: sqlite3.Connection, version: int) -> None:
    """Remove schema added after an old version a test is reconstructing.

    These migration tests begin with a current empty store for convenience.
    Merely lowering ``user_version`` is not an old database: in particular,
    leaving v13's side table also leaves v14's index, which v14 must then
    correctly reject as a duplicate rather than silently adopt.
    """
    if version < 13:
        db.execute("DROP TABLE saved_sentence_lines")
    if 9 <= version < 15:
        db.execute("ALTER TABLE saved_sentences DROP COLUMN spoken_language")
    if version < 16:
        db.execute("DROP TABLE saved_sentence_spans")


def test_a_new_store_is_empty(tmp_path: Path) -> None:
    store = SqliteLearningStore(tmp_path / "sub" / "learning.sqlite")
    snapshot = store.load()
    assert snapshot.level is None
    assert not (snapshot.statuses or snapshot.saved_words)
    assert not snapshot.exposures
    store.close()


def test_saved_sentence_lines_are_distinct_and_in_transcript_order(
    tmp_path: Path,
) -> None:
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    store._db.executemany(
        "INSERT INTO saved_sentence_lines VALUES (?, ?, ?)",
        (
            ("sentence-c", "session", 7),
            ("sentence-a", "session", 2),
            ("sentence-b", "session", 7),
            ("elsewhere", "other", 1),
        ),
    )
    assert store.saved_sentence_lines("session") == (2, 7)
    store.close()


@pytest.mark.parametrize("second_action", ["resave", "edit", "list"])
def test_two_open_learning_stores_preserve_sentence_revision(
    tmp_path: Path, second_action: str
) -> None:
    path = tmp_path / "learning.sqlite"
    with (
        closing(SqliteLearningStore(path)) as first,
        closing(SqliteLearningStore(path)) as second,
    ):
        sentence = StoredSentence(
            "one",
            "As heard.",
            "",
            (StoredSentencePart("As heard.", "", (), ""),),
            "",
            AT,
            "kept",
            4,
        )
        first.save_sentence(sentence)
        revised = AT + timedelta(minutes=1)
        first.save_sentence(
            replace(sentence, original="First edit.", export_revised_at=revised)
        )
        copy = second.saved_sentence_at("kept", 4)
        assert copy is not None and copy.original == "First edit."
        expected = revised
        if second_action == "edit":
            expected = revised.replace(microsecond=0) + timedelta(seconds=1)
            second.save_sentence(
                replace(copy, original="Second edit.", export_revised_at=revised)
            )
        elif second_action == "resave":
            # A handle unaware of the optional schema can still resave a sentence.
            second.save_sentence(replace(copy, export_revised_at=None))
        else:
            (listed,) = second.saved_sentences()
            assert listed.export_revised_at == expected
        seen = first.saved_sentence_at("kept", 4)
        assert seen is not None and seen.export_revised_at == expected
        assert seen.original == (
            "Second edit." if second_action == "edit" else "First edit."
        )
        assert seen.parts == sentence.parts and seen.saved_at == AT
        assert (seen.session_id, seen.line_number) == ("kept", 4)
        statements: list[str] = []
        second._db.set_trace_callback(statements.append)
        observed = second.saved_sentence_at("kept", 4)
        assert observed == seen
        assert len(statements) == 1 and statements[0].startswith("SELECT")


def test_v13_saved_sentence_locations_upgrade_and_reopen(tmp_path: Path) -> None:
    """A genuinely recorded v13 file gains the location index exactly once."""
    sql = (DEFAULT_OUT / "ladder" / "v13.sql").read_text(encoding="utf-8")
    path = materialise(sql, tmp_path / "learning.sqlite")

    store = SqliteLearningStore(path)
    sentence = next(
        item for item in store.saved_sentences() if item.id == "fixture-sentence-1"
    )
    assert sentence.original == "我喝茶。"
    assert sentence.translation == "I drink tea."
    assert sentence.session_id == "fixture-history-session"
    assert sentence.line_number == 7
    # The recorded rung also deliberately carries one unreadable location;
    # migration preserves it just as it preserves every other user row.
    assert store.saved_sentence_lines("fixture-history-session") == (7, "seventh")
    found = store.saved_sentence_at("fixture-history-session", 7)
    assert found is not None and found.id == sentence.id
    store.close()

    reopened = SqliteLearningStore(path)
    assert reopened.saved_sentence_at("fixture-history-session", 7) == found
    reopened.close()
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    assert db.execute("PRAGMA index_info(saved_sentence_location)").fetchall() == [
        (0, 1, "session_id"),
        (1, 2, "line_number"),
    ]
    assert db.execute(
        "SELECT sentence_id, session_id, line_number FROM saved_sentence_lines "
        "WHERE sentence_id='fixture-sentence-1'"
    ).fetchone() == (
        "fixture-sentence-1",
        "fixture-history-session",
        7,
    )
    db.close()


def test_a_new_store_is_made_in_one_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every migration of a new store in one transaction - one write to the
    disk, not one per migration (polyglotic-hq 509: the interface waits
    for a pack language's new learning data as its pack opens) - and none
    for a store that's up to date."""
    said: list[str] = []
    connect = sqlite3.connect

    def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        db = connect(*args, **kwargs)
        db.set_trace_callback(said.append)
        return db

    monkeypatch.setattr(sqlite_learning.sqlite3, "connect", traced)
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    assert [s for s in said if s == "COMMIT"] == ["COMMIT"]
    said.clear()
    SqliteLearningStore(path).close()
    assert "COMMIT" not in said
    db = connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    db.close()


def test_a_migration_that_fails_leaves_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The migrations are applied whole or not at all: a file isn't left
    part way between two versions."""
    broken = (*sqlite_learning._MIGRATIONS[:-1], ("CREATE TABLE broken (",))
    monkeypatch.setattr(sqlite_learning, "_MIGRATIONS", broken)
    path = tmp_path / "learning.sqlite"
    with pytest.raises(sqlite3.OperationalError):
        SqliteLearningStore(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (0,)
    assert db.execute("SELECT name FROM sqlite_master").fetchall() == []
    db.close()


def test_everything_survives_reopening(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    store.save_level(StoredLevel("hsk-2025", 3.5))
    store.save_level(StoredLevel("hsk-2021", 2.5))  # replaces
    store.save_status(StoredStatus("cedict:a", "known", "learner", AT))
    word = StoredSavedWord(
        "cedict:a", "电脑", "電腦", "diàn nǎo", "computer", "我的电脑, 又卡了", 'My computer "froze" again', AT,
    )  # fmt: skip
    store.save_word(word)
    store.save_exposures(
        [StoredExposures("cedict:a", 3, 1, 2)], {date(2026, 11, 4): {"cedict:a": 3}}
    )
    store.save_exposures([], {date(2026, 11, 4): {"cedict:a": -1, "cedict:b": 1}})
    store.close()

    again = SqliteLearningStore(path)
    snapshot = again.load()
    assert snapshot.level == StoredLevel("hsk-2021", 2.5)
    assert snapshot.statuses == [StoredStatus("cedict:a", "known", "learner", AT)]
    assert snapshot.saved_words == [word]  # renaming kept the word
    assert snapshot.exposures == [StoredExposures("cedict:a", 3, 1, 2)]
    assert again.daily_exposures(date(2026, 11, 4)) == {"cedict:a": 2, "cedict:b": 1}
    assert again.daily_exposures(date(2026, 11, 5)) == {}
    again.close()


def test_deleting_a_category_deletes_its_words(tmp_path: Path) -> None:
    # Legacy category metadata is left unread, and its content stays saved.
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    old_words = [_saved(1, "first"), _saved(2, "second")]
    for word in old_words:
        store.save_word(word)
    old_sentence = StoredSentence("s1", "Original", "Translation", (), "en", AT)
    store.save_sentence(old_sentence)
    store.close()
    legacy = ("trip", b"category from an old store")
    with sqlite3.connect(path) as db:
        for n, category in enumerate(legacy, start=1):
            db.execute(
                "INSERT INTO categories VALUES (?, ?, ?, ?)",
                (category, f"Custom {n}", "#556677", n),
            )
            db.execute(
                "UPDATE saved_words SET category_id = ? WHERE entry_id = ?",
                (category, old_words[n - 1].entry_id),
            )
        db.execute("UPDATE saved_sentences SET category_id = ?", (legacy[1],))

    reopened = SqliteLearningStore(path)
    statements: list[str] = []
    reopened._db.set_trace_callback(statements.append)
    assert reopened.load().saved_words == old_words
    assert reopened.saved_sentences() == [old_sentence]
    reads = [
        sql.lower() for sql in statements if sql.lstrip().upper().startswith("SELECT")
    ]
    assert any("saved_words" in sql for sql in reads)
    assert any("saved_sentences" in sql for sql in reads)
    assert not [
        sql for sql in reads if "category_id" in sql or "from categories" in sql
    ]
    reopened.save_word(replace(old_words[0], note="Personal note"))
    reopened.save_sentence(replace(old_sentence, translation="Edited translation"))
    reopened.save_word(_saved(3, "new"))
    reopened.close()
    with sqlite3.connect(path) as db:
        assert db.execute(
            "SELECT category_id FROM saved_words ORDER BY entry_id"
        ).fetchall() == [(legacy[0],), (legacy[1],), ("saved",)]
        assert db.execute("SELECT category_id FROM saved_sentences").fetchone() == (
            legacy[1],
        )
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_file_from_a_newer_app_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {VERSION + 1}")
    db.close()
    with pytest.raises(LearningStoreFormatError, match="version"):
        SqliteLearningStore(path)


def test_a_file_that_isnt_a_database_is_damaged(tmp_path: Path) -> None:
    """Not refused as a newer app's: `open_learning_store` sets it aside
    (tests/test_learning_set_aside.py)."""
    path = tmp_path / "learning.sqlite"
    path.write_bytes(b"not a database at all, just some bytes" * 20)
    with pytest.raises(LearningStoreDamagedError) as raised:
        SqliteLearningStore(path)
    assert raised.value.problem is LearningDataProblem.DAMAGED


def test_the_vocabulary_on_disk(tmp_path: Path) -> None:
    """Learning's rules over the real store, closed and reopened."""
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    vocab = Vocabulary(store, lookup, "hsk-2025", Clock())
    vocab.set_level(Level("hsk-2025", 1))
    vocab.set_status(eid("超市"), WordStatus.KNOWN)
    vocab.looked_up(ENTRIES["我"], pinned=True)
    vocab.looked_up(ENTRIES["我"], pinned=True)  # the second turns it new (397)
    vocab.save(
        eid("榴莲"), "榴莲", "榴槤", "liú lián", "durian", LookupContext("榴莲很臭", "Durian stinks"),
    )  # fmt: skip
    vocab.caption_finished("c1", words_of("超市 酸奶 榴莲", ENTRIES), by_you=False)
    vocab.caption_finished("c2", words_of("超市", ENTRIES), by_you=True)
    store.close()

    reopened = Vocabulary(SqliteLearningStore(path), lookup, "hsk-2025")
    assert reopened.line == KnownLine("hsk-2025", 1)
    assert reopened.status(ENTRIES["超市"]) == StatusRecord(
        WordStatus.KNOWN, StatusSource.LEARNER, Clock().now
    )
    assert reopened.status(ENTRIES["我"]) == StatusRecord(
        WordStatus.NEW, StatusSource.ESTIMATED, Clock().now
    )
    word = reopened.saved_word(eid("榴莲"))
    assert word is not None and word.source_translation == "Durian stinks"
    assert reopened.exposures(eid("超市")).heard == 1
    assert reopened.exposures(eid("超市")).heard_by_you == 1


def test_forgetting_an_entry_keeps_its_daily_counts(tmp_path: Path) -> None:
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    store.save_status(StoredStatus("old", "known", "learner", AT))
    store.save_word(StoredSavedWord("old", "w", "", "", "", "", "", AT))
    store.save_exposures(
        [StoredExposures("old", 2, 0, 0)], {date(2026, 11, 4): {"old": 2}}
    )
    store.save_status(StoredStatus("kept", "new", "estimated", AT))
    store.forget_entry("old")
    snapshot = store.load()
    assert [s.entry_id for s in snapshot.statuses] == ["kept"]
    assert not snapshot.saved_words and not snapshot.exposures
    assert store.daily_exposures(date(2026, 11, 4)) == {"old": 2}
    store.close()


def test_daily_counts_handed_over_and_deleting_everything(tmp_path: Path) -> None:
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    store.save_level(StoredLevel("hsk-2025", 2.5))
    store.save_status(StoredStatus("cedict:a", "known", "learner", AT))
    store.save_exposures(
        [StoredExposures("cedict:a", 3, 0, 0)],
        {date(2026, 11, 3): {"cedict:a": 2}, date(2026, 11, 4): {"cedict:a": 1}},
    )
    assert store.exposure_days() == [date(2026, 11, 3), date(2026, 11, 4)]
    store.forget_daily_exposures([date(2026, 11, 3)])
    assert store.exposure_days() == [date(2026, 11, 4)]
    store.delete_learning_data()
    data = store.load()
    assert not data.statuses and not data.exposures and not data.saved_words
    assert store.exposure_days() == []
    assert data.level is not None


def test_deleting_everything_leaves_none_of_it_readable_in_the_file(
    tmp_path: Path,
) -> None:
    """Polyglotic-hq 207: SQLite only marks a deleted row's space free, so
    "Delete learning data... also from this PC" left every sentence in the
    file and its write-ahead log, readable with any text editor."""
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    for n in range(50):
        store.save_word(
            StoredSavedWord(
                f"cedict:{n}", "电脑", "電腦", "diàn nǎo", "computer", f"我的电脑又卡了 {n}", f"My computer froze again {n}", AT,
            )
        )  # fmt: skip
    store.delete_word("cedict:1")  # deleted before: already free space
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO categories VALUES (?, ?, ?, ?)",
            ("legacy", "A private category name", "#ddeeff", 1),
        )
    store.delete_learning_data()
    on_disk = {each.name: each.read_bytes() for each in tmp_path.iterdir()}
    store.close()

    assert {*on_disk} <= {path.name, f"{path.name}-wal", f"{path.name}-shm"}
    for held in on_disk.values():
        assert "我的电脑又卡了".encode() not in held
        assert b"My computer froze again" not in held
        assert b"A private category name" not in held
    assert b"froze" not in path.read_bytes()
    again = SqliteLearningStore(path)
    kept = again.load()
    again.close()
    assert not kept.saved_words


def _saved(n: int, sentence: str) -> StoredSavedWord:
    return StoredSavedWord(
        f"cedict:{n}", "电脑", "電腦", "diàn nǎo", "computer", sentence, f"In English {sentence}", AT,
    )  # fmt: skip


def _delete_a_word(store: SqliteLearningStore) -> None:
    store.delete_word("cedict:0")


def _replace_a_sentence(store: SqliteLearningStore) -> None:
    store.save_word(_saved(0, "换了一句"))


def _delete_a_deck_word(store: SqliteLearningStore) -> None:
    store.delete_deck_word("cedict:0")


def _replace_a_deck_line(store: SqliteLearningStore) -> None:
    store.save_deck_word(
        StoredDeckWord("cedict:0", "电脑", "電腦", "", "", "另一句", "Another", AT)
    )


def _forget_the_entry(store: SqliteLearningStore) -> None:
    store.forget_entry("cedict:0")


_SENTENCE = [b"GONE1", "长长长长".encode()]
_DECK_LINE = [b"GONE2", b"GONE3"]


@pytest.mark.parametrize(
    ("remove", "gone"),
    [
        (_delete_a_word, _SENTENCE),
        (_replace_a_sentence, _SENTENCE),
        (_delete_a_deck_word, _DECK_LINE),
        (_replace_a_deck_line, _DECK_LINE),
        (_forget_the_entry, [*_SENTENCE, *_DECK_LINE]),
    ],
)
def test_one_delete_leaves_none_of_its_text_readable_while_the_app_runs(
    tmp_path: Path,
    remove: Callable[[SqliteLearningStore], None],
    gone: list[bytes],
) -> None:
    """Polyglotic-hq 213 (207's probe): one delete, or a replace, left the
    old text in the file's free space and the write-ahead log - readable
    with any text editor until written over, and in the file after the app
    closed. Saved in an earlier run, so it's in the file, not only the log;
    a long sentence fills pages of its own (overflow pages)."""
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    store.save_word(_saved(0, "我的电脑又卡了 GONE1 " + "长" * 600))
    store.save_deck_word(
        StoredDeckWord("cedict:0", "电脑", "電腦", "", "", "GONE2 卡了", "GONE3", AT)
    )
    for n in range(1, 40):
        store.save_word(_saved(n, f"别的句子 KEPT{n}"))
    store.close()

    store = SqliteLearningStore(path)
    remove(store)
    on_disk = {each.name: each.read_bytes() for each in tmp_path.iterdir()}
    store.close()
    after_close = path.read_bytes()

    for name, held in on_disk.items():
        assert not [g for g in gone if g in held], name
    assert not [g for g in gone if g in after_close]
    assert b"KEPT39" in after_close  # the rest stays


def test_a_captions_counts_and_a_new_word_leave_the_log_to_sqlite(
    tmp_path: Path,
) -> None:
    """Only a write that removes the learner's text empties the write-ahead
    log (213): a caption's exposure counts, or a word saved for the first
    time, don't wait on a checkpoint."""
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    wal = tmp_path / "learning.sqlite-wal"
    for write in (
        lambda: store.save_exposures(
            [StoredExposures("cedict:a", 1, 0, 0)],
            {date(2026, 11, 8): {"cedict:a": 1}},
        ),
        lambda: store.save_word(_saved(1, "第一次")),
        lambda: store.delete_word("not-saved"),
        lambda: store.forget_entry("not-there"),
    ):
        write()
        assert wal.stat().st_size > 0  # emptied by a checkpoint: 0
    store.close()


def test_deck_words_and_export_marks_survive_reopening_and_go_with_the_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    deck_word = StoredDeckWord(
        "cedict:a", "榴莲", "榴槤", "liú lián", "durian", "榴莲好吃", "yum", AT
    )
    store.save_deck_word(deck_word)
    store.save_anki_exports([StoredAnkiExport("cedict:a", AT)])
    store.close()
    again = SqliteLearningStore(path)
    data = again.load()
    assert data.deck_words == [deck_word]
    assert data.anki_exports == [StoredAnkiExport("cedict:a", AT)]
    again.forget_entry("cedict:a")
    data = again.load()
    assert not data.deck_words and not data.anki_exports
    again.save_deck_word(deck_word)
    again.save_anki_exports([StoredAnkiExport("cedict:a", AT)])
    again.delete_deck_word("cedict:a")
    assert not again.load().deck_words
    again.delete_learning_data()
    assert not again.load().anki_exports


def test_a_version_1_file_gains_the_deck_tables(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE load_words")
    db.execute("DROP TABLE deck_words")
    db.execute("DROP TABLE anki_exports")
    db.execute("DROP TABLE daily_coverage")
    db.execute("DROP TABLE daily_listening")
    db.execute("DROP TABLE handed_over_days")
    db.execute("ALTER TABLE exposures DROP COLUMN first_heard")
    db.execute("DROP TABLE anki_csv_exports")  # version 7's
    db.execute("DROP TABLE lookups")  # version 8's
    db.execute("DROP TABLE saved_sentences")  # version 9's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    _remove_later_schema(db, 1)
    db.execute("PRAGMA user_version = 1")
    db.close()
    store = SqliteLearningStore(path)
    assert store.load().deck_words == []


def test_a_days_coverage_adds_up_survives_reopening_and_goes_with_the_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    day, nxt = date(2026, 11, 4), date(2026, 11, 5)
    store.add_coverage([StoredCoverage(day, 10, 2, 3)])
    store.add_coverage([StoredCoverage(day, -4, 0, -1), StoredCoverage(nxt, 1, 0, 0)])
    store.close()
    again = SqliteLearningStore(path)
    assert again.load().coverage == [
        StoredCoverage(day, 6, 2, 2),
        StoredCoverage(nxt, 1, 0, 0),
    ]
    again.delete_learning_data()
    assert again.load().coverage == []


def test_a_version_2_file_gains_the_coverage_table_and_keeps_its_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    store.save_status(StoredStatus("cedict:a", "known", "learner", AT))
    store.close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE load_words")
    db.execute("DROP TABLE daily_coverage")
    db.execute("DROP TABLE daily_listening")
    db.execute("DROP TABLE handed_over_days")
    db.execute("ALTER TABLE exposures DROP COLUMN first_heard")
    db.execute("DROP TABLE anki_csv_exports")  # version 7's
    db.execute("DROP TABLE lookups")  # version 8's
    db.execute("DROP TABLE saved_sentences")  # version 9's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    _remove_later_schema(db, 2)
    db.execute("PRAGMA user_version = 2")
    db.close()
    store = SqliteLearningStore(path)
    data = store.load()
    assert data.coverage == [] and len(data.statuses) == 1
    store.add_coverage([StoredCoverage(date(2026, 11, 4), 1, 0, 0)])
    assert len(store.load().coverage) == 1


def test_a_days_listening_adds_up_by_category_and_goes_with_the_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    day = date(2026, 11, 4)
    store.add_listening([StoredListening(day, "video", 4.5)])
    store.add_listening(
        [StoredListening(day, "video", 2.0), StoredListening(day, "game", 1.0)]
    )
    store.close()
    again = SqliteLearningStore(path)
    assert again.load().listening == [
        StoredListening(day, "game", 1.0),
        StoredListening(day, "video", 6.5),
    ]
    again.delete_learning_data()
    assert again.load().listening == []


def test_a_version_3_file_gains_the_listening_table(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE load_words")
    db.execute("DROP TABLE daily_listening")
    db.execute("DROP TABLE handed_over_days")
    db.execute("ALTER TABLE exposures DROP COLUMN first_heard")
    db.execute("DROP TABLE anki_csv_exports")  # version 7's
    db.execute("DROP TABLE lookups")  # version 8's
    db.execute("DROP TABLE saved_sentences")  # version 9's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    _remove_later_schema(db, 3)
    db.execute("PRAGMA user_version = 3")
    db.close()
    store = SqliteLearningStore(path)
    assert store.load().listening == []
    store.add_listening([StoredListening(date(2026, 11, 4), "call", 3.0)])
    assert len(store.load().listening) == 1


def test_first_heard_and_days_handed_over_survive_reopening(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    day = date(2026, 11, 4)
    store.save_exposures(
        [StoredExposures("a", 1, 0, 0, day), StoredExposures("b", 2, 0, 0)],
        {day: {"a": 1}, date(2026, 11, 5): {"b": 2}},
    )
    store.mark_handed_over([day])
    store.close()
    again = SqliteLearningStore(path)
    found = {e.entry_id: e.first_heard for e in again.load().exposures}
    assert found == {"a": day, "b": None}
    assert again.days_to_hand_over() == [date(2026, 11, 5)]
    assert again.exposure_days() == [day, date(2026, 11, 5)]  # kept
    again.forget_daily_exposures([day])
    again.save_exposures([], {day: {"a": 1}})  # a late change to a forgotten day
    assert again.days_to_hand_over() == [day, date(2026, 11, 5)]
    again.delete_learning_data()
    assert again.days_to_hand_over() == [] and again.exposure_days() == []


def test_a_version_4_file_gains_first_heard_and_keeps_its_counts(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE load_words")
    db.execute("DROP TABLE handed_over_days")
    db.execute("ALTER TABLE exposures DROP COLUMN first_heard")
    db.execute(
        "INSERT INTO exposures (entry_id, heard, heard_by_you, heard_in_deck)"
        " VALUES ('a', 3, 0, 1)"
    )
    db.execute("DROP TABLE anki_csv_exports")  # version 7's
    db.execute("DROP TABLE lookups")  # version 8's
    db.execute("DROP TABLE saved_sentences")  # version 9's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    _remove_later_schema(db, 4)
    db.execute("PRAGMA user_version = 4")
    db.commit()
    db.close()
    store = SqliteLearningStore(path)
    # heard: at least one day (489's version 11), the last unknown
    assert store.load().exposures == [StoredExposures("a", 3, 0, 1, None, 1, None)]


def test_the_exposure_counts_are_read_with_one_call_a_word_met(tmp_path: Path) -> None:
    """The start reads a row for every word met - 30,000 for a long-time
    learner - before the window shows, so what a row costs is held: its
    record made, and nothing else called for it. Each row parsed through
    a function of its own, its day through two more, made four calls a
    row, and the start about 20 ms longer at 30,000 (polyglotic-hq 314).
    Counted, not timed: the same on a busy PC."""
    words = 2000
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    store.save_exposures(
        [
            StoredExposures(f"cedict:{n}", n, 0, 0, date(2026, 11, 1 + n % 14))
            for n in range(words)
        ],
        {},
    )
    store.close()
    store = SqliteLearningStore(path)
    calls = 0

    def count(frame: object, event: str, arg: object) -> None:
        nonlocal calls
        calls += event == "call"  # Python functions only

    sys.setprofile(count)
    try:
        snapshot = store.load()
    finally:
        sys.setprofile(None)
        store.close()

    assert len(snapshot.exposures) == words
    read = {row.entry_id: row for row in snapshot.exposures}
    assert read["cedict:3"] == StoredExposures("cedict:3", 3, 0, 0, date(2026, 11, 4))
    assert calls < 1.5 * words  # one a row (its record), and the read's own


def test_the_learning_loads_words_stay_in_the_file_and_go_with_the_data(
    tmp_path: Path,
) -> None:
    """polyglotic-hq 324's load went in 0.2.0 (1663 U5): nothing reads its
    words, but a learner's stay in the file as they were (an add-only
    store) and are still deleted with a word or with all the data."""
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for entry_id in ("cedict:a", "cedict:b"):
        db.execute(
            "INSERT INTO load_words (entry_id, standing, stage, meetings, by_hand,"
            " place, entered_at) VALUES (?, 'in', 2, 1, 0, 1200, ?)",
            (entry_id, AT.isoformat()),
        )
    db.commit()
    db.close()

    def kept() -> list[str]:
        db = sqlite3.connect(path)
        try:
            rows = db.execute("SELECT entry_id FROM load_words ORDER BY entry_id")
            return [row[0] for row in rows]
        finally:
            db.close()

    store = SqliteLearningStore(path)
    store.save_level(StoredLevel("words", 1000.0))  # a save of something else
    store.close()
    assert kept() == ["cedict:a", "cedict:b"]
    store = SqliteLearningStore(path)
    store.forget_entry("cedict:a")
    store.close()
    assert kept() == ["cedict:b"]
    store = SqliteLearningStore(path)
    store.delete_learning_data()
    store.close()
    assert kept() == []


def test_a_version_5_file_gains_the_load_table_and_keeps_its_data(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE load_words")
    db.execute(
        "INSERT INTO exposures (entry_id, heard, heard_by_you, heard_in_deck,"
        " first_heard) VALUES ('a', 3, 0, 1, NULL)"
    )
    db.execute("DROP TABLE anki_csv_exports")  # version 7's
    db.execute("DROP TABLE lookups")  # version 8's
    db.execute("DROP TABLE saved_sentences")  # version 9's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    _remove_later_schema(db, 5)
    db.execute("PRAGMA user_version = 5")
    db.commit()
    db.close()
    store = SqliteLearningStore(path)
    data = store.load()
    assert data.exposures == [StoredExposures("a", 3, 0, 1, None, 1, None)]
    store.close()


def test_a_version_10_file_counts_the_days_its_words_were_heard_on(
    tmp_path: Path,
) -> None:
    """489's version 11: the separate days a word was heard on, counted
    from the daily counts still kept (8 weeks), and at least one for a
    word heard - its last day the latest of them, or its first heard."""
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    for column in ("days_heard", "last_heard"):
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    db.executemany(
        "INSERT INTO exposures VALUES (?, ?, ?, ?, ?)",
        [
            ("days", 9, 0, 0, "2026-11-01"),
            ("old", 4, 0, 0, None),  # heard before any day was kept
            ("mic", 0, 2, 0, None),  # only the learner's own speech
        ],
    )
    db.executemany(
        "INSERT INTO daily_exposures VALUES (?, ?, ?)",
        [
            ("2026-11-01", "days", 4),
            ("2026-11-03", "days", 2),
            ("2026-11-09", "days", 3),
            ("2026-11-10", "days", 0),  # a caption taken back: not a day
        ],
    )
    _remove_later_schema(db, 10)
    db.execute("PRAGMA user_version = 10")
    db.commit()
    db.close()
    store = SqliteLearningStore(path)
    found = {e.entry_id: (e.days_heard, e.last_heard) for e in store.load().exposures}
    assert found == {
        "days": (3, date(2026, 11, 9)),
        "old": (1, None),
        "mic": (0, None),
    }
    store.close()


def test_each_kind_of_anki_file_keeps_its_own_exports(tmp_path: Path) -> None:
    """368: a deck file's exports and a CSV's are kept apart, so "only words
    not exported yet" in one doesn't leave out what went into the other;
    both go with the word, and with the learning data."""
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    deck = StoredAnkiExport("cedict:a", AT, "deck")
    csv = StoredAnkiExport("cedict:b", AT, "csv")
    store.save_anki_exports([deck, csv])
    assert sorted(store.load().anki_exports, key=lambda e: e.kind) == [csv, deck]
    store.forget_entry("cedict:b")
    assert store.load().anki_exports == [deck]
    store.delete_learning_data()
    assert store.load().anki_exports == []
    store.close()


def test_a_version_6_files_exports_are_remembered_by_both_kinds(
    tmp_path: Path,
) -> None:
    """Which kind wrote a word before version 7 is unknown: both remember
    it, as the one record did - nothing comes out again unasked."""
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE anki_csv_exports")
    db.execute("DROP TABLE lookups")  # version 8's
    db.execute("DROP TABLE saved_sentences")  # version 9's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    db.execute("INSERT INTO anki_exports VALUES ('a', ?)", (AT.isoformat(),))
    _remove_later_schema(db, 6)
    db.execute("PRAGMA user_version = 6")
    db.commit()
    db.close()
    store = SqliteLearningStore(path)
    exports = store.load().anki_exports
    assert sorted(exports, key=lambda e: e.kind) == [
        StoredAnkiExport("a", AT, "csv"),
        StoredAnkiExport("a", AT, "deck"),
    ]
    store.close()


def test_lookups_are_kept_with_the_word_and_go_with_the_learning_data(
    tmp_path: Path,
) -> None:
    """373: how often each word was looked up, and when last."""
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    looked = StoredLookups("cedict:a", 2, 5, AT, 1)
    store.save_lookups(looked)
    store.save_lookups(StoredLookups("cedict:b", 0, 1, AT))
    store.close()
    store = SqliteLearningStore(tmp_path / "learning.sqlite")
    assert sorted(store.load().lookups, key=lambda k: k.entry_id) == [
        looked,
        StoredLookups("cedict:b", 0, 1, AT),
    ]
    store.forget_entry("cedict:b")
    assert store.load().lookups == [looked]
    store.delete_learning_data()
    assert store.load().lookups == []
    store.close()


def test_a_version_7_file_keeps_its_pinned_lookups_as_lookups(tmp_path: Path) -> None:
    """Before version 8 a pinned lookup was kept only as what it did: an
    assumed-known word's status turned "new", source "estimated". Each
    becomes one pinned lookup at that time; the status stays, and nothing
    else is counted."""
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE lookups")
    db.execute("DROP TABLE saved_sentences")  # version 9's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    rows = [
        ("looked", "new", "estimated"),
        ("said-new", "new", "learner"),
        ("known", "known", "learner"),
    ]
    for entry_id, status, source in rows:
        db.execute(
            "INSERT INTO statuses VALUES (?, ?, ?, ?)",
            (entry_id, status, source, AT.isoformat()),
        )
    _remove_later_schema(db, 7)
    db.execute("PRAGMA user_version = 7")
    db.commit()
    db.close()
    store = SqliteLearningStore(path)
    data = store.load()
    assert data.lookups == [StoredLookups("looked", 1, 0, AT, 0)]
    assert len(data.statuses) == 3
    store.close()


def test_an_app_from_before_version_11_refuses_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What 0.1.6 (version 6), a build with 368's #706 (version 7) and
    0.1.7 (version 8), a build with 459's saved sentences (version 9) and
    one with 477's curriculum (version 10) do with a file this version
    opened: refuse it as a newer app's, with nothing written - the rule
    every version kept (decision 0010)."""
    path = tmp_path / "learning.sqlite"
    SqliteLearningStore(path).close()
    for older in (6, 7, 8, 9, 10):
        monkeypatch.setattr(sqlite_learning, "VERSION", older)
        with pytest.raises(LearningStoreFormatError, match=f"version {VERSION}"):
            SqliteLearningStore(path)
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    db.close()


def test_a_saved_words_note_survives_reopening(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    edited = AT.replace(minute=31)
    word = StoredSavedWord(
        "cedict:a",
        "电脑",
        "電腦",
        "diàn nǎo",
        "computer",
        "",
        "",
        AT,
        "Remember the measure word",
        edited,
    )
    store.save_word(word)
    store.close()
    again = SqliteLearningStore(path)
    assert again.load().saved_words == [word]
    again.close()


def test_wal_uses_normal_sync(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    with closing(SqliteLearningStore(path)) as store:
        assert store._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        assert store._db.execute("PRAGMA synchronous").fetchone() == (1,)
