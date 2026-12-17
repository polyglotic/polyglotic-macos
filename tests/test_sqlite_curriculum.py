"""Our curriculum's set, the histories and named word sets in the learning
file."""

import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

from polyglotic_desktop.adapters.sqlite_learning import VERSION, SqliteLearningStore
from polyglotic_desktop.ports.learning import (
    StoredCurriculumWord,
    StoredLineChange,
    StoredSetWord,
    StoredStatus,
    StoredStatusChange,
)

AT = datetime(2026, 11, 18, 4, 30, 15, 250000, tzinfo=UTC)
WORD = StoredCurriculumWord(
    "cedict:a", "in", "heard", AT, 2, date(2026, 11, 18), 3, None
)
RETIRED = StoredCurriculumWord(
    "cedict:b", "retired", "order", AT, 3, date(2026, 11, 17), 4, AT
)
SET_WORD = StoredSetWord("quiet", "cedict:a", ("curriculum", "saved"), AT)


def _filled(path: Path | str) -> SqliteLearningStore:
    store = SqliteLearningStore(path)
    store.save_status(StoredStatus("cedict:a", "learning", "learner", AT))
    store.save_curriculum_words([WORD, RETIRED])
    store.save_set_words([SET_WORD])
    store.add_status_changes(
        [StoredStatusChange("cedict:a", "new", "learning", "learner", AT)]
    )
    store.add_line_change(StoredLineChange("hsk-2025", 3.5, "picked", AT))
    store.add_line_change(StoredLineChange(None, None, "restored", AT))
    return store


def test_the_set_and_word_sets_come_back_whole_after_reopening(
    learning_file: Path,
) -> None:
    _filled(learning_file).close()
    store = SqliteLearningStore(learning_file)
    data = store.load()
    store.close()
    assert sorted(data.curriculum_words) == [WORD, RETIRED]
    assert list(data.set_words) == [SET_WORD]


def test_the_histories_are_kept_in_order() -> None:
    with closing(_filled(":memory:")) as store:
        assert not store._db.in_transaction
        assert [r[1:] for r in store._db.execute("SELECT * FROM status_history")] == [
            ("cedict:a", "new", "learning", "learner", AT.isoformat())
        ]
        assert [r[1:] for r in store._db.execute("SELECT * FROM line_history")] == [
            ("hsk-2025", 3.5, "picked", AT.isoformat()),
            (None, None, "restored", AT.isoformat()),
        ]


def test_words_leave_the_set_and_a_word_set() -> None:
    store = _filled(":memory:")
    store.delete_curriculum_words(["cedict:a"])
    store.delete_set_words("quiet", ["cedict:a"])
    data = store.load()
    assert list(data.curriculum_words) == [RETIRED] and not data.set_words
    store.close()


def test_deleting_learning_data_deletes_all_of_it() -> None:
    with closing(_filled(":memory:")) as store:
        store.delete_learning_data()
        assert not store._db.in_transaction
        for table in (
            "curriculum_words",
            "status_history",
            "line_history",
            "set_words",
        ):
            assert store._db.execute(f"SELECT * FROM {table}").fetchall() == [], table


def test_a_merged_entry_leaves_the_set_and_word_sets() -> None:
    store = _filled(":memory:")
    store.forget_entry("cedict:a")
    data = store.load()
    assert list(data.curriculum_words) == [RETIRED] and not data.set_words
    store.close()


def test_a_version_9_file_gains_the_tables_and_keeps_its_data(tmp_path: Path) -> None:
    """0.1.8's first learning file (version 9) opened by this app."""
    path = tmp_path / "learning.sqlite"
    store = SqliteLearningStore(path)
    store.save_status(StoredStatus("cedict:a", "known", "learner", AT))
    store.close()
    db = sqlite3.connect(path, autocommit=False)
    for column in ("note", "note_edited_at"):  # version 12's
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE saved_sentence_spans")  # version 16's
    db.execute("DROP TABLE saved_sentence_lines")  # version 13's
    db.execute(
        "ALTER TABLE saved_sentences DROP COLUMN spoken_language"
    )  # version 15's
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    db.execute("PRAGMA user_version = 9")
    db.commit()
    db.close()

    store = SqliteLearningStore(path)
    assert len(store.load().statuses) == 1
    store.save_curriculum_words([WORD])
    assert list(store.load().curriculum_words) == [WORD]
    store.close()
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    db.close()


def test_a_garbled_row_is_left_out_and_kept(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    _filled(path).close()
    db = sqlite3.connect(path)
    db.execute(
        "INSERT INTO curriculum_words VALUES ('cedict:c', 'in', 'heard', 'not a time', "
        "0, NULL, 0, NULL)"
    )
    db.commit()
    db.close()
    with closing(SqliteLearningStore(path)) as store:
        assert sorted(store.load().curriculum_words) == [WORD, RETIRED]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT count(*) FROM curriculum_words").fetchone() == (3,)
