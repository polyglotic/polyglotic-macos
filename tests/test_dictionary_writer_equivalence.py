"""The dictionary writer's complete small-pack compatibility contract."""

import hashlib
import sqlite3
from pathlib import Path

import pytest

from polyglotic_desktop.adapters.sqlite_dictionary import (
    SqliteDictionary,
    write_dictionary,
)
from polyglotic_desktop.ports.dictionary import EntryRecord
from polyglotic_desktop.ports.word_classes import WordClass

_BASE_SCHEMA = [
    ("index", "sqlite_autoindex_entries_1", "entries", None),
    (
        "table",
        "entries",
        "entries",
        """CREATE TABLE entries (
    n INTEGER PRIMARY KEY,
    id TEXT NOT NULL UNIQUE,
    headword TEXT NOT NULL,
    traditional TEXT NOT NULL,
    reading TEXT NOT NULL,
    meanings TEXT NOT NULL,
    frequency_rank INTEGER,
    levels TEXT NOT NULL
)""",
    ),
    (
        "table",
        "form_readings",
        "form_readings",
        (
            "CREATE TABLE form_readings (form TEXT PRIMARY KEY, reading TEXT NOT NULL) "
            "WITHOUT ROWID"
        ),
    ),
    (
        "table",
        "forms",
        "forms",
        """CREATE TABLE forms (
    form TEXT NOT NULL, position INTEGER NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (form, position)
) WITHOUT ROWID""",
    ),
    (
        "table",
        "info",
        "info",
        "CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID",
    ),
    (
        "table",
        "lemmas",
        "lemmas",
        "CREATE TABLE lemmas (form TEXT PRIMARY KEY, lemma TEXT NOT NULL) WITHOUT ROWID",
    ),
    (
        "table",
        "meaning_words",
        "meaning_words",
        (
            "CREATE TABLE meaning_words (word TEXT PRIMARY KEY, entries BLOB NOT NULL) "
            "WITHOUT ROWID"
        ),
    ),
    (
        "table",
        "merged",
        "merged",
        "CREATE TABLE merged (old_id TEXT PRIMARY KEY, id TEXT NOT NULL) WITHOUT ROWID",
    ),
]

_EXTENSION_SCHEMA = [
    (
        "table",
        "sense_classes",
        "sense_classes",
        """CREATE TABLE sense_classes (
    n INTEGER NOT NULL REFERENCES entries(n),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    classes INTEGER NOT NULL CHECK (classes BETWEEN 0 AND 127),
    PRIMARY KEY (n, ordinal)
) WITHOUT ROWID
""",
    ),
    (
        "table",
        "sense_dialects",
        "sense_dialects",
        """CREATE TABLE sense_dialects (
    n INTEGER NOT NULL REFERENCES entries(n),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    dialect TEXT NOT NULL CHECK (dialect <> ''),
    PRIMARY KEY (n, ordinal)
) WITHOUT ROWID
""",
    ),
    (
        "table",
        "sense_prefixes",
        "sense_prefixes",
        """CREATE TABLE sense_prefixes (
    n INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    length INTEGER NOT NULL CHECK (length > 0),
    PRIMARY KEY (n, ordinal),
    FOREIGN KEY (n, ordinal) REFERENCES sense_classes(n, ordinal)
) WITHOUT ROWID
""",
    ),
    (
        "table",
        "traditional_meanings",
        "traditional_meanings",
        (
            "CREATE TABLE traditional_meanings (n INTEGER PRIMARY KEY REFERENCES "
            "entries(n), meanings TEXT NOT NULL)"
        ),
    ),
]


def _fixture() -> tuple[list[EntryRecord], dict[str, list[str]]]:
    records = [
        EntryRecord(
            "test:one",
            "行",
            "行",
            "xíng",
            ("(verb) to go", "a row"),
            20,
            (("hsk", 1),),
            ((WordClass.VERB,), (WordClass.NOUN,)),
            (7, 0),
            ("", "cmn"),
        ),
        EntryRecord("test:two", "行", "行", "háng", ("profession",), 10),
        EntryRecord("test:house", "casa", "", "", ("house",), None),
    ]
    return records, {"行": ["test:two", "test:one"], "casa": ["test:house"]}


def _snapshot(path: Path) -> dict[str, list[tuple]]:
    with sqlite3.connect(path) as db:
        tables = [
            name
            for (name,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        snapshot = {}
        for table in tables:
            columns = len(db.execute(f'PRAGMA table_info("{table}")').fetchall())
            order = ", ".join(str(index) for index in range(1, columns + 1))
            snapshot[table] = db.execute(
                f'SELECT * FROM "{table}" ORDER BY {order}'
            ).fetchall()
        return snapshot


def _schema(path: Path) -> list[tuple]:
    with sqlite3.connect(path) as db:
        return db.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()


def _write(path: Path, *, compact: bool = True) -> None:
    records, forms = _fixture()
    write_dictionary(
        path,
        {"dictionary": "synthetic", "language": "mul"},
        records,
        forms,
        {"house": ["test:house"], "go": ["test:one", "test:two"]},
        {"casas": "casa"},
        {"test:old": "test:one"},
        {"行": "xíng, háng"},
        traditional_glosses={"test:one": ("(verb) to go", "a row")},
        compact=compact,
    )


def test_small_pack_schema_content_and_reader_answers(tmp_path: Path) -> None:
    path = tmp_path / "dictionary.sqlite"
    _write(path)
    snapshot = _snapshot(path)
    assert sorted(snapshot) == [
        "entries",
        "form_readings",
        "forms",
        "info",
        "lemmas",
        "meaning_words",
        "merged",
        "sense_classes",
        "sense_dialects",
        "sense_prefixes",
        "traditional_meanings",
    ]
    assert snapshot["entries"] == [
        (1, "test:one", "行", "行", "xíng", "(verb) to go\na row", 20, "hsk:1"),
        (2, "test:two", "行", "行", "háng", "profession", 10, ""),
        (3, "test:house", "casa", "", "", "house", None, ""),
    ]
    assert snapshot["forms"] == [("casa", 0, 3), ("行", 0, 2), ("行", 1, 1)]
    assert snapshot["info"] == [
        ("dictionary", "synthetic"),
        ("format", "1"),
        ("language", "mul"),
        ("sense_classes_version", "1"),
    ]
    assert snapshot["meaning_words"] == [
        ("go", b"\x02\x00\x00\x00\x01\x00\x00\x00"),
        ("house", b"\x03\x00\x00\x00"),
    ]
    assert snapshot["lemmas"] == [("casas", "casa")]
    assert snapshot["merged"] == [("test:old", "test:one")]
    assert snapshot["form_readings"] == [("行", "xíng, háng")]
    assert snapshot["sense_classes"] == [(1, 0, 2), (1, 1, 1)]
    assert snapshot["sense_prefixes"] == [(1, 0, 7)]
    assert snapshot["sense_dialects"] == [(1, 1, "cmn")]
    assert snapshot["traditional_meanings"] == [(1, "(verb) to go\na row")]
    assert _schema(path) == _BASE_SCHEMA + _EXTENSION_SCHEMA

    dictionary = SqliteDictionary(path)
    assert [record.entry_id for record in dictionary.records("行")] == [
        "test:two",
        "test:one",
    ]
    assert dictionary.records("missing") == []
    assert [record.entry_id for record in dictionary.records_by_meaning("go", 9)] == [
        "test:two",
        "test:one",
    ]
    assert dictionary.lemma("casas") == "casa"
    assert dictionary.record("test:old") == _fixture()[0][0]
    assert dictionary.form_reading("行") == "xíng, háng"
    dictionary.close()


def test_empty_pack_has_only_the_base_schema_and_is_deterministic(
    tmp_path: Path,
) -> None:
    first = tmp_path / "first.sqlite"
    second = tmp_path / "second.sqlite"
    write_dictionary(first, {}, [], {})
    write_dictionary(second, {}, [], {})
    assert _snapshot(first) == {
        "entries": [],
        "form_readings": [],
        "forms": [],
        "info": [("format", "1")],
        "lemmas": [],
        "meaning_words": [],
        "merged": [],
    }
    assert _schema(first) == _BASE_SCHEMA
    assert _schema(first) == _schema(second)
    assert (
        hashlib.sha256(first.read_bytes()).hexdigest()
        == hashlib.sha256(second.read_bytes()).hexdigest()
    )


def test_snapshot_detects_same_size_alias_and_value_corruption(tmp_path: Path) -> None:
    path = tmp_path / "dictionary.sqlite"
    _write(path)
    expected = _snapshot(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE forms SET form = '屋子' WHERE form = 'casa'")
        db.execute("UPDATE entries SET reading = 'xǐng' WHERE id = 'test:one'")
        db.commit()
    actual = _snapshot(path)
    assert {table: len(rows) for table, rows in actual.items()} == {
        table: len(rows) for table, rows in expected.items()
    }
    assert actual != expected


def test_invalid_input_does_not_replace_destination_and_clean_retry_works(
    tmp_path: Path,
) -> None:
    path = tmp_path / "dictionary.sqlite"
    _write(path)
    before = path.read_bytes()
    bad = EntryRecord("bad", "bad", "", "", ("two\nlines",))
    with pytest.raises(ValueError, match="line break"):
        write_dictionary(path, {}, [bad], {"bad": ["bad"]})
    assert path.read_bytes() == before
    write_dictionary(path, {}, [], {})
    assert SqliteDictionary(path).records("bad") == []


def test_compact_false_skips_vacuum_and_preserves_content_and_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_connect = sqlite3.connect
    executed: list[str] = []

    def traced_connect(database: Path | str) -> sqlite3.Connection:
        conn = real_connect(database)
        conn.set_trace_callback(executed.append)
        return conn

    compacted = tmp_path / "compacted.sqlite"
    uncompacted = tmp_path / "uncompacted.sqlite"

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", traced_connect)
        _write(compacted, compact=True)
        assert any(sql.strip().upper() == "VACUUM" for sql in executed)

        executed.clear()
        _write(uncompacted, compact=False)
        assert not any(sql.strip().upper() == "VACUUM" for sql in executed)

    assert _snapshot(uncompacted) == _snapshot(compacted)
    assert _schema(uncompacted) == _schema(compacted)

    a = SqliteDictionary(compacted)
    b = SqliteDictionary(uncompacted)
    try:
        assert b.records("行") == a.records("行")
        assert b.records("missing") == a.records("missing")
        assert b.records_by_meaning("go", 9) == a.records_by_meaning("go", 9)
        assert b.lemma("casas") == a.lemma("casas")
        assert b.record("test:old") == a.record("test:old")
        assert b.form_reading("行") == a.form_reading("行")
    finally:
        a.close()
        b.close()
