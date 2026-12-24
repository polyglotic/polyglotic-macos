"""Check each step of the learning store's schema migrations."""

import shutil
import sqlite3
from contextlib import closing
from functools import cache
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests import budget_judge
from tests.learning.closed_store import read_closed_store
from tests.sqlite_files import MemoryDatabase
from tools.rebuild_fixtures import ladder
from tools.rebuild_fixtures.learning import DEFAULT_OUT
from tools.rebuild_fixtures.store_dump import dump, materialise_memory

from polyglotic_desktop.adapters.sqlite_learning import (
    _MIGRATION_DIGEST_COLUMNS,
    VERSION,
    LearningStoreMigrationError,
    SqliteLearningStore,
    _migration_digest,
    level_file,
)
from polyglotic_desktop.perf.budgets import Budget

LADDER = DEFAULT_OUT / "ladder"
VERSIONS = range(1, VERSION + 1)

# An upgrade runs this check once for each version it crosses. At 30,000 words,
# each check's valid range is 0 through this many milliseconds; the 150 ms cap
# preserves learner data without charging ordinary starts that do not migrate.
MIGRATION_DIGEST_BUDGET_MS = 150.0
MIGRATION_DIGEST_WORDS = 30_000
MIGRATION_DIGEST_RUNS = 9
MIGRATION_DIGEST_BUDGET = Budget(
    "migration_digest",
    MIGRATION_DIGEST_BUDGET_MS,
    "one upgrade rung's two SQL digests over 30,000 words",
)


@cache
def _rung(version: int) -> str:
    return (LADDER / f"v{version:02d}.sql").read_text(encoding="utf-8")


def _recorded(name: str) -> str:
    return (LADDER / name).read_text(encoding="utf-8")


@cache
def _rung_image(version: int) -> bytes:
    with closing(materialise_memory(_rung(version))) as db:
        return db.serialize()


def _rung_file(version: int, folder: Path) -> Path:
    # Migration, rollback and reopen checks need a private file. Only the
    # construction of the historical input can skip the file journal.
    path = folder / "learning.sqlite"
    path.write_bytes(_rung_image(version))
    return path


def test_there_is_a_rung_for_every_version() -> None:
    assert sorted(p.name for p in LADDER.iterdir()) == sorted(
        [f"v{v:02d}.{kind}" for v in VERSIONS for kind in ("sql", "json")]
        + ["started-again.json"]
    )


@pytest.mark.parametrize("version", VERSIONS)
def test_each_rung_is_what_its_migrations_make(version: int) -> None:
    """The first N migrations, seeded: an old migration edited shows here."""
    assert ladder.rung(version) == _rung(version)


def _as_dumped(value: object) -> object:
    return {"blob": value.hex()} if isinstance(value, bytes) else value


@pytest.mark.parametrize("version", VERSIONS)
def test_every_historical_store_upgrades_and_reopens_without_losing_data(
    version: int, tmp_path: Path
) -> None:
    path = _rung_file(version, tmp_path)
    with closing(sqlite3.connect(path)) as db:
        before = dump(db)
        tables = before["tables"]
        columns = {name: table["columns"] for name, table in tables.items()}
        digest = _migration_digest(db, columns)
    assert sorted(tables) == sorted(ladder.tables_of(version))
    assert all(tables[name]["rows"] for name in tables)
    assert set(tables) - set(ladder.UNREADABLE) <= {"level", "handed_over_days"}

    opened = ladder.opened(path)
    upgraded = opened["file"]
    assert upgraded["user_version"] == VERSION
    found = {"from_version": before["user_version"], "to_version": VERSION, **opened}
    assert ladder._text(found) == _recorded(f"v{version:02d}.json")
    with read_closed_store(path) as db:
        assert _migration_digest(db, columns) == digest

    for table, garbled in ladder.UNREADABLE.items():
        if table not in tables:
            continue
        stored = upgraded["tables"][table]
        rows = [
            dict(zip(stored["columns"], row, strict=True)) for row in stored["rows"]
        ]
        for seed in garbled:
            wanted = {
                column: _as_dumped(value)
                for column, value in seed.items()
                if column in tables[table]["columns"]
                # Version 11 fills these in.
                and column not in {"days_heard", "last_heard"}
            }
            assert any(all(row[c] == v for c, v in wanted.items()) for row in rows), (
                table,
                seed,
            )

    level = level_file(path).read_bytes()
    SqliteLearningStore(path).close()
    with read_closed_store(path) as db:
        assert dump(db) == upgraded
    assert level_file(path).read_bytes() == level


def test_version_11_declares_only_the_old_columns_its_sql_uses() -> None:
    """The narrow check is sound: every old column named by v11 SQL is covered;
    an untouched value is excluded and the recorded-rung test proves it stays put.
    """
    assert _MIGRATION_DIGEST_COLUMNS[10] == {
        "daily_exposures": ("day", "entry_id", "count"),
        "exposures": ("entry_id", "heard", "first_heard"),
    }
    assert "heard_by_you" not in _MIGRATION_DIGEST_COLUMNS[10]["exposures"]


def test_a_partial_replace_refuses_the_whole_migration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = _rung_file(10, tmp_path)
    before = dump(path)
    partial_replace = (
        "INSERT OR REPLACE INTO exposures "
        "(entry_id, heard, heard_by_you, heard_in_deck) "
        "SELECT entry_id, heard, heard_by_you, heard_in_deck FROM exposures"
    )
    migrations = (
        *ladder.sqlite_learning._MIGRATIONS[:10],
        (*ladder.sqlite_learning._MIGRATIONS[10], partial_replace),
        *ladder.sqlite_learning._MIGRATIONS[11:],
    )
    monkeypatch.setattr(ladder.sqlite_learning, "_MIGRATIONS", migrations)

    with pytest.raises(LearningStoreMigrationError, match="upgrade was refused"):
        SqliteLearningStore(path)

    assert dump(path) == before
    assert caplog.messages == [
        "the learning data upgrade was refused: LearningStoreMigrationError"
    ]


def test_the_ladder_digest_catches_a_migration_that_drops_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise an actual rung, rather than merely inspecting migration SQL."""
    path = _rung_file(10, tmp_path)
    migrations = (
        *ladder.sqlite_learning._MIGRATIONS[:10],
        (
            *ladder.sqlite_learning._MIGRATIONS[10],
            (
                "DELETE FROM exposures WHERE entry_id = "
                "(SELECT entry_id FROM exposures LIMIT 1)"
            ),
        ),
        *ladder.sqlite_learning._MIGRATIONS[11:],
    )
    monkeypatch.setattr(ladder.sqlite_learning, "_MIGRATIONS", migrations)

    with pytest.raises(LearningStoreMigrationError):
        SqliteLearningStore(path)


@pytest.mark.timing
def test_a_digest_check_at_30000_words_is_within_one_upgrades_budget(
    tmp_path: Path,
) -> None:
    """The budget judge holds the median of nine complete before/after checks."""
    qapp = QApplication.instance() or QApplication([])
    assert isinstance(qapp, QApplication)
    # The timed reads need a freshly opened file. Prepare the large input
    # before writing it so setup doesn't journal 30,000 disposable rows.
    source = tmp_path / "learning.sqlite"
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(_rung_image(10))
        db.execute("DELETE FROM exposures")
        db.executemany(
            "INSERT INTO exposures "
            "(entry_id, heard, heard_by_you, heard_in_deck, first_heard) "
            "VALUES (?, 1, 0, 0, '2026-01-01')",
            ((f"made-up:{number}",) for number in range(MIGRATION_DIGEST_WORDS)),
        )
        db.commit()
        source.write_bytes(db.serialize())

    db = sqlite3.connect(source)
    columns = _MIGRATION_DIGEST_COLUMNS[10]

    def check() -> None:
        before = _migration_digest(db, columns)
        assert _migration_digest(db, columns) == before

    try:
        budget_judge.within(
            MIGRATION_DIGEST_BUDGET,
            lambda: budget_judge.sampled(
                qapp, [check] * MIGRATION_DIGEST_RUNS, warm=False
            ),
        )
    finally:
        db.close()


def _with_entry_ids(db: sqlite3.Connection) -> dict[str, int]:
    return {
        table: db.execute(
            f"SELECT COUNT(*) FROM {table} WHERE entry_id = ?", (ladder.FORGOTTEN,)
        ).fetchone()[0]
        for (table,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
        if "entry_id" in {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
    }


@pytest.mark.parametrize("version", VERSIONS)
def test_a_forgotten_entry_is_left_only_where_it_is_kept(
    version: int, memory_database: MemoryDatabase
) -> None:
    """Forgetting a merged entry keeps only daily counts and status history,
    including when the store has gained tables since the entry was saved."""
    memory_database.seed(_rung_image(version))
    memory_database.open_learning().close()
    with closing(memory_database.connect()) as db:
        before = _with_entry_ids(db)
        assert all(before[t] for t in ladder.tables_of(version) if t in before), before
        with closing(memory_database.open_learning()) as store:
            store.forget_entry(ladder.FORGOTTEN)
        after = _with_entry_ids(db)
    kept = {t: n for t, n in before.items() if n and t in ladder.KEPT_WHEN_FORGOTTEN}
    assert {t: n for t, n in after.items() if n} == kept


def test_a_store_started_again_takes_the_level_from_its_copy(tmp_path: Path) -> None:
    found = ladder.started_again(_rung(VERSION), tmp_path)
    assert found["reads"]["load"]["level"] == {"scheme": "hsk-2025", "midpoint": 2.5}
    assert ladder._text(found) == _recorded("started-again.json")


def test_the_recorded_v11_profile_upgrades_without_changing_logical_rows(
    tmp_path: Path,
) -> None:
    """The production-v11 recording stays historical while today's schema opens it."""
    path = tmp_path / "profile-v11.sqlite"
    shutil.copyfile(DEFAULT_OUT / "profile-v11.sqlite", path)
    shutil.copyfile(DEFAULT_OUT / "profile-v11-level.json", level_file(path))
    with read_closed_store(path) as db:
        before = dump(db)
    copy = level_file(path).read_bytes()
    # This fixture was written by the app called v11, whose learning schema was
    # 13.  The fixture recorder must not silently rewrite it with today's schema.
    assert before["user_version"] == 13
    SqliteLearningStore(path).close()
    with read_closed_store(path) as db:
        after = dump(db)
    assert after["user_version"] == VERSION
    assert {
        table: facts["rows"]
        for table, facts in after["tables"].items()
        if table in before["tables"]
    } == {table: facts["rows"] for table, facts in before["tables"].items()}
    assert level_file(path).read_bytes() == copy
