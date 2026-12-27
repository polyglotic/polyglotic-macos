"""Saved sentences in the learning file."""

import sqlite3
import subprocess
import sys
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from tests.sqlite_files import MemoryDatabase
from tools.settings_corpus.reopen import (
    REPO_ROOT,
    ReleaseSourceUnavailable,
    _archive_desktop_py,
)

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


def test_a_saved_sentence_comes_back_whole_after_reopening(
    memory_database: MemoryDatabase,
) -> None:
    store = memory_database.open_learning()
    store.save_sentence(_sentence(1))
    store.close()
    again = memory_database.open_learning()
    assert again.saved_sentences() == [_sentence(1)]
    again.delete_sentence("s1")
    assert again.saved_sentences() == []
    again.close()


def _ten_edits() -> bytes:
    """Write the same edits in the current store."""
    store = SqliteLearningStore(":memory:")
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
    assert not store._db.in_transaction
    image = store._db.serialize()
    store.close()
    return image


@pytest.mark.real_fs(
    reason="spawns isolated 0.1.13 child process against real SQLite files"
)
def test_last_release_refuses_new_file_and_its_ten_edits_migrate(
    tmp_path: Path,
) -> None:
    commit = "29173f36f"
    try:
        archive = _archive_desktop_py(REPO_ROOT, commit, commit)
    except ReleaseSourceUnavailable:
        pytest.skip(f"0.1.13 git history is unavailable ({commit})")

    new_file = tmp_path / "new.sqlite"
    before = _ten_edits()
    new_file.write_bytes(before)
    old_file = tmp_path / "old.sqlite"
    script = """
import importlib.abc
import importlib.util
import io
import sys
import tarfile
from pathlib import Path

# Load the shipped modules from Git's archive on stdin. The child needs only
# the learning adapter and its imports, never a checkout of the entire app.
archive = tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read()))
sources = {member.name for member in archive if member.isfile()}

class Release(importlib.abc.MetaPathFinder, importlib.abc.SourceLoader):
    def find_spec(self, fullname, path, target=None):
        if fullname.split(".")[0] == "polyglotic_desktop":
            return importlib.util.spec_from_loader(fullname, self)

    def get_filename(self, fullname):
        name = "src/" + fullname.replace(".", "/")
        for suffix in ("/__init__.py", ".py"):
            if name + suffix in sources:
                return name + suffix
        raise ModuleNotFoundError(fullname)

    def is_package(self, fullname):
        # Tar members use forward slashes even on Windows.
        return self.get_filename(fullname).endswith("/__init__.py")

    def get_data(self, path):
        return archive.extractfile(path).read()

sys.meta_path.insert(0, Release())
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
    SqliteLearningStore(Path(sys.argv[1])).close()
except LearningStoreFormatError as error:
    print(error)
else:
    raise AssertionError("0.1.13 accepted a newer file")
from dataclasses import replace
store = SqliteLearningStore(":memory:")
store.save_category(StoredCategory("saved", "Saved", "#6fc3ff", 0))
store.save_category(StoredCategory("trip", "Trip", "#ff7a9a", 1))
store.save_sentence(sentence(1))
store.save_sentence(sentence(2, "trip"))
for edit in range(10):
    store.save_sentence(replace(sentence(1), original=f"corrected sentence {edit}", translation=f"fixed translation {edit}"))
assert not store._db.in_transaction
Path(sys.argv[2]).write_bytes(store._db.serialize())
store.close()

"""
    opened = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            script,
            str(new_file),
            str(old_file),
        ],
        cwd=tmp_path,
        capture_output=True,
        input=archive,
        check=True,
    )
    assert (
        opened.stdout.decode().strip()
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


def test_sentences_go_with_their_category_and_with_the_learning_data() -> None:
    store = SqliteLearningStore(":memory:")
    store.save_sentence(_sentence(1))
    store.save_sentence(_sentence(2))
    store.delete_sentence("s1")
    assert [s.id for s in store.saved_sentences()] == ["s2"]
    store.delete_learning_data()
    assert store.saved_sentences() == []
    store.close()


def test_sentence_archive_reference_survives_reopen(
    memory_database: MemoryDatabase,
) -> None:
    store = memory_database.open_learning()
    store.save_sentence(replace(_sentence(1), session_id="session-7", line_number=42))
    store.close()

    reopened = memory_database.open_learning()
    kept = reopened.saved_sentences()[0]
    assert (kept.session_id, kept.line_number) == ("session-7", 42)
    reopened.close()


def test_last_release_positional_sql_still_reads_and_writes_new_file(
    memory_database: MemoryDatabase,
) -> None:
    """v15 adds spoken_language while keeping
    saved_sentence_lines beside saved_sentences so explicit-column writers
    (0.1.16/0.1.17) still read and write the store cleanly."""
    store = memory_database.open_learning()
    store.save_sentence(
        replace(
            _sentence(1),
            session_id="kept-session",
            line_number=42,
            spoken_language="zh",
        )
    )
    store.close()

    old = memory_database.connect()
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

    reopened = memory_database.open_learning()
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
    memory_database: MemoryDatabase,
) -> None:
    store = memory_database.open_learning()
    store.save_sentence(
        replace(_sentence(1), session_id="kept-session", line_number=42)
    )
    store.close()

    old = memory_database.connect()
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

    reopened = memory_database.open_learning()
    sentence = reopened.saved_sentences()[0]
    assert sentence.original == "edited by old app"
    assert (sentence.session_id, sentence.line_number) == ("kept-session", 42)
    assert sentence.spoken_language == ""
    reopened.close()


def test_v14_store_migrates_to_v15_with_spoken_language_and_deletes_with_sentence(
    memory_database: MemoryDatabase,
) -> None:
    with closing(SqliteLearningStore(":memory:")) as store:
        store.save_sentence(_sentence(1))
        db = store._db
        db.execute("DROP TABLE saved_sentence_spans")  # version 16's
        db.execute("ALTER TABLE saved_sentences DROP COLUMN spoken_language")
        db.execute("PRAGMA user_version = 14")
        memory_database.seed(db.serialize())

    migrated = memory_database.open_learning()
    assert migrated.saved_sentences() == [_sentence(1)]
    assert migrated.saved_sentences()[0].spoken_language == ""
    with_lang = replace(_sentence(2), spoken_language="ja")
    migrated.save_sentence(with_lang)
    migrated.close()

    reopened = memory_database.open_learning()
    by_id = {s.id: s for s in reopened.saved_sentences()}
    assert by_id["s1"].spoken_language == ""
    assert by_id["s2"].spoken_language == "ja"
    reopened.delete_sentence("s2")
    assert [s.id for s in reopened.saved_sentences()] == ["s1"]
    reopened.close()

    db = memory_database.connect()
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    assert (
        db.execute(
            "SELECT spoken_language FROM saved_sentences WHERE id = 's2'"
        ).fetchone()
        is None
    )
    db.close()


def test_deleting_a_sentence_deletes_its_line_reference() -> None:
    with closing(SqliteLearningStore(":memory:")) as store:
        store.save_sentence(
            replace(_sentence(1), session_id="kept-session", line_number=42)
        )
        assert store.saved_sentence_lines("kept-session") == (42,)
        store.delete_sentence("s1")
        assert not store._db.in_transaction
        assert store._db.execute("SELECT * FROM saved_sentence_lines").fetchall() == []


def _delete(store: SqliteLearningStore) -> None:
    store.delete_sentence("s0")


def _replace(store: SqliteLearningStore) -> None:
    store.save_sentence(_sentence(0, "换了一句"))


def _delete_everything(store: SqliteLearningStore) -> None:
    store.delete_learning_data()


@pytest.fixture(scope="module")
def sentences_to_delete() -> bytes:
    with closing(SqliteLearningStore(":memory:")) as store:
        store.save_sentence(_sentence(0, "GONE1 " + "长" * 600))
        for n in range(1, 30):
            store.save_sentence(_sentence(n, f"KEPT{n}"))
        return store._db.serialize()


@pytest.mark.real_fs(
    reason="verifies secure deletion scrubs deleted sentence text from DB and WAL bytes"
)
@pytest.mark.parametrize("remove", [_delete, _replace, _delete_everything])
def test_a_deleted_sentence_leaves_none_of_its_text_readable(
    tmp_path: Path,
    remove: Callable[[SqliteLearningStore], None],
    sentences_to_delete: bytes,
) -> None:
    """Check the real file and its write-ahead log while the app is running."""
    path = tmp_path / "learning.sqlite"
    path.write_bytes(sentences_to_delete)
    assert b"GONE1" in sentences_to_delete
    store = SqliteLearningStore(path)
    assert store._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    remove(store)
    on_disk = {each.name: each.read_bytes() for each in tmp_path.iterdir()}
    store.close()
    for name, held in on_disk.items():
        assert b"GONE1" not in held, name
        assert ("长" * 50).encode() not in held, name
    assert b"GONE1" not in path.read_bytes()


def test_a_version_8_file_gains_saved_sentences_and_keeps_its_data(
    memory_database: MemoryDatabase,
) -> None:
    """0.1.7's learning file (version 8) opened by this app."""
    with closing(SqliteLearningStore(":memory:")) as store:
        store.save_status(StoredStatus("cedict:a", "known", "learner", AT))
        db = store._db
        for column in ("note", "note_edited_at"):  # version 12's
            db.execute(f"ALTER TABLE saved_words DROP COLUMN {column}")
        db.execute("DROP TABLE saved_sentence_spans")  # version 16's
        db.execute("DROP TABLE saved_sentence_lines")  # version 13's
        db.execute("DROP TABLE saved_sentences")
        for table in (
            "curriculum_words",
            "status_history",
            "line_history",
            "set_words",
        ):
            db.execute(f"DROP TABLE {table}")  # version 10's
        for column in ("days_heard", "last_heard"):  # version 11's
            db.execute(f"ALTER TABLE exposures DROP COLUMN {column}")
        db.execute("PRAGMA user_version = 8")
        memory_database.seed(db.serialize())

    store = memory_database.open_learning()
    data = store.load()
    assert store.saved_sentences() == [] and len(data.statuses) == 1
    store.save_sentence(_sentence(1))
    assert len(store.saved_sentences()) == 1
    store.close()
    db = memory_database.connect()
    assert db.execute("PRAGMA user_version").fetchone() == (VERSION,)
    db.close()


@pytest.fixture(scope="module")
def readable_sentences() -> bytes:
    with closing(SqliteLearningStore(":memory:")) as store:
        for n in range(1, 60):
            store.save_sentence(_sentence(n))
        return store._db.serialize()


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
def test_a_garbled_sentence_is_left_out_and_kept(
    memory_database: MemoryDatabase, readable_sentences: bytes, parts: str
) -> None:
    """The reader skips a bad row on startup but leaves it in the database."""
    memory_database.seed(readable_sentences)
    with closing(memory_database.connect()) as db:
        db.execute(
            "INSERT INTO saved_sentences "
            "(id, original, translation, parts, translation_language, category_id, saved_at) "
            "VALUES ('bad', 'a', 'b', ?, 'en', 'saved', ?)",
            (parts, AT.isoformat()),
        )
        db.commit()
        with closing(memory_database.open_learning()) as store:
            sentences = store.saved_sentences()
            assert len(sentences) == 59
            assert {s.id for s in sentences} == {f"s{n}" for n in range(1, 60)}
        assert db.execute("SELECT count(*) FROM saved_sentences").fetchone() == (60,)
        assert db.execute(
            "SELECT parts FROM saved_sentences WHERE id='bad'"
        ).fetchone() == (parts,)
