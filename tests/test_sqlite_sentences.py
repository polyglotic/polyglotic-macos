"""Saved sentences in the learning file (polyglotic-hq 459, version 9)."""

import sqlite3
import subprocess
import sys
import tarfile
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.sqlite_learning import VERSION, SqliteLearningStore
from polyglotic_desktop.ports.learning import (
    StoredSentence,
    StoredSentencePart,
    StoredStatus,
)

AT = datetime(2026, 11, 17, 4, 30, 15, 250000, tzinfo=UTC)


def _sentence(n: int, text: str = "") -> StoredSentence:
    original = text or f"我们去吃饭吧 {n}"
    return StoredSentence(
        f"s{n}",
        original + " 好吗",
        f"Let's go and eat {n}. OK?",
        (
            StoredSentencePart(original, f"Let's go and eat {n}.", ((4, 6, 13, 16, True),), "Discord"),
            StoredSentencePart("好吗", "OK?", (), "You"),
        ),
        "en",
        AT,
    )  # fmt: skip


def _store(path: Path) -> SqliteLearningStore:
    return SqliteLearningStore(path)


def test_a_saved_sentence_comes_back_whole_after_reopening(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_sentence(_sentence(1))
    store.close()
    again = SqliteLearningStore(path)
    assert again.saved_sentences() == [_sentence(1)]
    again.delete_sentence("s1")
    assert again.saved_sentences() == []
    again.close()


def _write_ten_edits(path: Path) -> None:
    """Write the same edits in the current store."""
    store = _store(path)
    store.save_sentence(_sentence(1))
    store.save_sentence(_sentence(2))
    for edit in range(10):
        store.save_sentence(
            replace(
                _sentence(1),
                original=f"corrected sentence {edit}",
                translation=f"fixed translation {edit}",
            )
        )
    store.close()


def test_last_release_refuses_new_file_and_its_ten_edits_migrate(
    tmp_path: Path,
) -> None:
    release = tmp_path / "release-0.1.13"
    commit = "29173f36f"
    available = subprocess.run(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"], check=False
    )
    if available.returncode:
        pytest.skip(f"0.1.13 git history is unavailable ({commit})")
    archive = tmp_path / "release-0.1.13.tar"
    subprocess.run(
        ["git", "archive", "--format=tar", "-o", archive, commit, "src"], check=True
    )
    with tarfile.open(archive) as files:
        files.extractall(release, filter="data")

    new_file = tmp_path / "new.sqlite"
    _write_ten_edits(new_file)
    before = new_file.read_bytes()
    old_file = tmp_path / "old.sqlite"
    script = """
import sys
from pathlib import Path
sys.path[:0] = [sys.argv[1], sys.argv[2]]
from polyglotic_desktop.adapters.sqlite_learning import LearningStoreFormatError, SqliteLearningStore
from datetime import UTC, datetime
from polyglotic_desktop.ports.learning import StoredCategory, StoredSentence, StoredSentencePart

# Use the published format's constructor and writer for the old file.
at = datetime(2026, 11, 17, 4, 30, 15, 250000, tzinfo=UTC)

def sentence(n, category="saved"):
    original = f"我们去吃饭吧 {n}"
    return StoredSentence(
        f"s{n}", original + " 好吗", f"Let's go and eat {n}. OK?",
        (
            StoredSentencePart(original, f"Let's go and eat {n}.", ((4, 6, 13, 16, True),), "Discord"),
            StoredSentencePart("好吗", "OK?", (), "You"),
        ),
        "en", category, at,
    )


try:
    SqliteLearningStore(Path(sys.argv[3])).close()
except LearningStoreFormatError as error:
    print(error)
else:
    raise AssertionError("0.1.13 accepted a newer file")
from dataclasses import replace
store = SqliteLearningStore(Path(sys.argv[4]))
store.save_category(StoredCategory("saved", "Saved", "#6fc3ff", 0))
store.save_category(StoredCategory("trip", "Trip", "#ff7a9a", 1))
store.save_sentence(sentence(1))
store.save_sentence(sentence(2, "trip"))
for edit in range(10):
    store.save_sentence(replace(sentence(1), original=f"corrected sentence {edit}", translation=f"fixed translation {edit}"))
store.close()

"""
    opened = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            script,
            str(release / "src"),
            str(Path(__file__).resolve().parents[1]),
            str(new_file),
            str(old_file),
            str(Path(__file__).resolve()),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert (
        opened.stdout.strip()
        == f"learning data version {VERSION}; this app reads up to 11"
    )
    assert new_file.read_bytes() == before

    db = sqlite3.connect(old_file)
    assert db.execute("PRAGMA user_version").fetchone() == (11,)
    db.close()
    store = SqliteLearningStore(old_file)
    assert sorted(store.saved_sentences(), key=lambda row: row.id) == [
        replace(
            _sentence(1),
            original="corrected sentence 9",
            translation="fixed translation 9",
        ),
        _sentence(2),
    ]
    store.close()
    db = sqlite3.connect(old_file)
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    db.close()


def test_sentences_go_with_their_category_and_with_the_learning_data(
    tmp_path: Path,
) -> None:
    store = _store(tmp_path / "learning.sqlite")
    store.save_sentence(_sentence(1))
    store.save_sentence(_sentence(2))
    store.delete_sentence("s1")
    assert [s.id for s in store.saved_sentences()] == ["s2"]
    store.delete_learning_data()
    assert store.saved_sentences() == []
    store.close()


def test_sentence_archive_reference_survives_reopen(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_sentence(replace(_sentence(1), session_id="session-7", line_number=42))
    store.close()

    reopened = SqliteLearningStore(path)
    kept = reopened.saved_sentences()[0]
    assert (kept.session_id, kept.line_number) == ("session-7", 42)
    reopened.close()


def test_last_release_positional_sql_still_reads_and_writes_new_file(
    tmp_path: Path,
) -> None:
    """v15 adds spoken_language (DECISIONS #348, add-only) while keeping
    saved_sentence_lines beside saved_sentences so explicit-column writers
    (0.1.16/0.1.17) still read and write the store cleanly."""
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_sentence(
        replace(
            _sentence(1),
            session_id="kept-session",
            line_number=42,
            spoken_language="zh",
        )
    )
    store.close()

    old = sqlite3.connect(path)
    assert [row[1] for row in old.execute("PRAGMA table_info(saved_sentences)")] == [
        "id",
        "original",
        "translation",
        "parts",
        "translation_language",
        "category_id",
        "saved_at",
        "spoken_language",
    ]
    old.execute(
        "INSERT OR REPLACE INTO saved_sentences "
        "(id, original, translation, parts, translation_language, category_id, saved_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "s2",
            "old app sentence",
            "old translation",
            "[]",
            "en",
            "saved",
            AT.isoformat(),
        ),
    )
    rows = old.execute(
        "SELECT id, original, translation, parts, translation_language, "
        "category_id, saved_at FROM saved_sentences"
    ).fetchall()
    old.commit()
    old.close()
    assert {row[0] for row in rows} == {"s1", "s2"}

    reopened = SqliteLearningStore(path)
    by_id = {sentence.id: sentence for sentence in reopened.saved_sentences()}
    assert (by_id["s1"].session_id, by_id["s1"].line_number) == (
        "kept-session",
        42,
    )
    assert by_id["s1"].spoken_language == "zh"
    assert (by_id["s2"].session_id, by_id["s2"].line_number) == (None, None)
    assert by_id["s2"].spoken_language == ""
    reopened.close()


def test_last_release_replacing_a_sentence_keeps_its_line_reference(
    tmp_path: Path,
) -> None:
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_sentence(
        replace(_sentence(1), session_id="kept-session", line_number=42)
    )
    store.close()

    old = sqlite3.connect(path)
    old.execute(
        "INSERT OR REPLACE INTO saved_sentences "
        "(id, original, translation, parts, translation_language, category_id, saved_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "s1",
            "edited by old app",
            "old translation",
            "[]",
            "en",
            "saved",
            AT.isoformat(),
        ),
    )
    old.commit()
    old.close()

    reopened = SqliteLearningStore(path)
    sentence = reopened.saved_sentences()[0]
    assert sentence.original == "edited by old app"
    assert (sentence.session_id, sentence.line_number) == ("kept-session", 42)
    assert sentence.spoken_language == ""
    reopened.close()


def test_v14_store_migrates_to_v15_with_spoken_language_and_deletes_with_sentence(
    tmp_path: Path,
) -> None:
    """DECISIONS #348: v14 upgrades add-only to v15 with spoken_language='',
    new saves store spoken_language, and deleting the sentence deletes it."""
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_sentence(_sentence(1))
    store.close()
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE saved_sentences DROP COLUMN spoken_language")
    db.execute("PRAGMA user_version = 14")
    db.commit()
    db.close()

    migrated = SqliteLearningStore(path)
    assert migrated.saved_sentences() == [_sentence(1)]
    assert migrated.saved_sentences()[0].spoken_language == ""
    with_lang = replace(_sentence(2), spoken_language="ja")
    migrated.save_sentence(with_lang)
    migrated.close()

    reopened = SqliteLearningStore(path)
    by_id = {s.id: s for s in reopened.saved_sentences()}
    assert by_id["s1"].spoken_language == ""
    assert by_id["s2"].spoken_language == "ja"
    reopened.delete_sentence("s2")
    assert [s.id for s in reopened.saved_sentences()] == ["s1"]
    reopened.close()

    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    assert (
        db.execute(
            "SELECT spoken_language FROM saved_sentences WHERE id = 's2'"
        ).fetchone()
        is None
    )
    db.close()


def test_deleting_a_sentence_deletes_its_line_reference(tmp_path: Path) -> None:
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_sentence(
        replace(_sentence(1), session_id="kept-session", line_number=42)
    )
    store.delete_sentence("s1")
    store.close()

    db = sqlite3.connect(path)
    assert db.execute("SELECT * FROM saved_sentence_lines").fetchall() == []
    db.close()


def _delete(store: SqliteLearningStore) -> None:
    store.delete_sentence("s0")


def _replace(store: SqliteLearningStore) -> None:
    store.save_sentence(_sentence(0, "换了一句"))


def _delete_everything(store: SqliteLearningStore) -> None:
    store.delete_learning_data()


@pytest.mark.parametrize("remove", [_delete, _replace, _delete_everything])
def test_a_deleted_sentence_leaves_none_of_its_text_readable(
    tmp_path: Path, remove: Callable[[SqliteLearningStore], None]
) -> None:
    """As a saved word's line (polyglotic-hq 213): gone from the file and
    its write-ahead log at once, not left in free space."""
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_sentence(_sentence(0, "GONE1 " + "长" * 600))
    for n in range(1, 30):
        store.save_sentence(_sentence(n, f"KEPT{n}"))
    store.close()

    store = SqliteLearningStore(path)
    remove(store)
    on_disk = {each.name: each.read_bytes() for each in tmp_path.iterdir()}
    store.close()
    for name, held in on_disk.items():
        assert b"GONE1" not in held, name
        assert ("长" * 50).encode() not in held, name
    assert b"GONE1" not in path.read_bytes()


def test_a_version_8_file_gains_saved_sentences_and_keeps_its_data(
    tmp_path: Path,
) -> None:
    """0.1.7's learning file (version 8) opened by this app."""
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    store.save_status(StoredStatus("cedict:a", "known", "learner", AT))
    store.close()
    db = sqlite3.connect(path)
    for column in ("note", "note_edited_at"):  # version 12's
        db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
    db.execute("DROP TABLE saved_sentence_lines")  # version 13's
    db.execute("DROP TABLE saved_sentences")
    for table in ("curriculum_words", "status_history", "line_history", "set_words"):
        db.execute(f"DROP TABLE {table}")  # version 10's
    for column in ("days_heard", "last_heard"):  # version 11's
        db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
    db.execute("PRAGMA user_version = 8")
    db.commit()
    db.close()

    store = SqliteLearningStore(path)
    data = store.load()
    assert store.saved_sentences() == [] and len(data.statuses) == 1
    store.save_sentence(_sentence(1))
    assert len(store.saved_sentences()) == 1
    store.close()
    db = sqlite3.connect(path)
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    db.close()


@pytest.mark.parametrize(
    "parts",
    [
        "not json",
        '{"a": 1}',
        '[["only", "three", "items"]]',
        '[["a", "b", "c", [[0, 1, 0, 1]]]]',
        '[["a", "b", "c", [[0, 1, 0, 1, "yes"]]]]',
        '[[1, "b", "c", []]]',
    ],
)
def test_a_garbled_sentence_is_left_out_and_kept(tmp_path: Path, parts: str) -> None:
    """A row this app can't read stays in the file and out of the load
    (polyglotic-hq 207), never stopping the start."""
    path = tmp_path / "learning.sqlite"
    store = _store(path)
    for n in range(1, 60):
        store.save_sentence(_sentence(n))
    store.close()
    db = sqlite3.connect(path)
    db.execute(
        "INSERT INTO saved_sentences "
        "(id, original, translation, parts, translation_language, category_id, saved_at) "
        "VALUES ('bad', 'a', 'b', ?, 'en', 'saved', ?)",
        (parts, AT.isoformat()),
    )
    db.commit()
    db.close()
    store = SqliteLearningStore(path)
    assert len(store.saved_sentences()) == 59
    store.close()
    db = sqlite3.connect(path)
    assert db.execute("SELECT count(*) FROM saved_sentences").fetchone() == (60,)
    db.close()
