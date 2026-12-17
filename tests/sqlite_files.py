"""Private disposable files and copies of closed SQLite stores."""

import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch
from uuid import uuid4

import pytest

from tools import ci_cache

if TYPE_CHECKING:
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore

_SCRATCH = Path("/var/lib/polyglotic-ci/scratch")
_SMALL_PROFILE = 8 * 1024**2


class MemoryDatabase:
    """Independent SQLite connections sharing one private in-memory database."""

    def __init__(self) -> None:
        self._uri = f"file:/test-{uuid4()}?vfs=memdb"

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._uri, uri=True)

    def seed(self, image: bytes) -> None:
        # deserialize replaces the caller's database. Back up into the shared
        # one so other connections see the same rows.
        with (
            closing(sqlite3.connect(":memory:")) as source,
            closing(self.connect()) as db,
        ):
            source.deserialize(image)
            source.backup(db)

    def sqlite_for(self, path: Path | str) -> SimpleNamespace:
        """Redirect only the adapter's expected path, keeping its connection options."""

        def connect(
            database: Path | str, *args: Any, **kwargs: Any
        ) -> sqlite3.Connection:
            assert database == path
            return sqlite3.connect(self._uri, *args, uri=True, **kwargs)

        # Keep SQLite's real exceptions and constants local to the adapter.
        module = SimpleNamespace(**vars(sqlite3))
        module.connect = connect
        return module

    def open_learning(self) -> "SqliteLearningStore":
        from polyglotic_desktop.adapters import sqlite_learning

        with patch.object(sqlite_learning, "sqlite3", self.sqlite_for(self._uri)):
            return sqlite_learning.SqliteLearningStore(self._uri)


@pytest.fixture
def memory_database() -> Iterator[MemoryDatabase]:
    # The last close releases a named memdb. Keep it alive between operations.
    database = MemoryDatabase()
    with closing(database.connect()) as keeper:
        assert keeper.execute("PRAGMA database_list").fetchone()[2] == ""
        yield database


@contextmanager
def disposable_directory(*, expected_bytes: int = _SMALL_PROFILE) -> Iterator[Path]:
    """Budget the peak bytes per worker, including children (default 8 MiB).

    Linux CI prefers tmpfs. Other hosts and low-space runners use the normal
    temporary directory. Either way, finish all readers before leaving the block.
    """
    with ci_cache.ram_directory(expected_bytes) or TemporaryDirectory() as directory:
        yield Path(directory)


@pytest.fixture
def disposable_store_dir() -> Iterator[Path]:
    """A small, private profile. Join any child processes before teardown."""
    with disposable_directory() as directory:
        yield directory


def _scratch_root() -> Path | None:
    """Only disposable copies can use the runner's unjournaled volume."""
    if sys.platform != "linux" or os.environ.get("GITHUB_ACTIONS") != "true":
        return None
    root = _SCRATCH / "tests"
    with suppress(OSError):
        if _SCRATCH.is_mount() and ci_cache.private_directory(root, os.getuid()):
            return root
    return None


@pytest.fixture
def _store_dir(request: pytest.FixtureRequest) -> Iterator[Path]:
    # Only copies of closed SQLite schemas can use unjournaled scratch.
    temporary = ci_cache.ram_directory(_SMALL_PROFILE)
    if temporary is None and (root := _scratch_root()) is not None:
        # A mount can fill up or disappear between the probe and mkdir.
        with suppress(OSError):
            temporary = TemporaryDirectory(dir=root)
    if temporary is None:
        yield request.getfixturevalue("tmp_path")
    else:
        with temporary as directory:
            yield Path(directory)


def _closed_schema(path: Path) -> bytes:
    # The last close checkpoints the WAL. Never copy a database whose latest
    # pages could still live in a separate file.
    assert list(path.parent.iterdir()) == [path]
    return path.read_bytes()


@pytest.fixture(scope="session")
def _learning_schema(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore

    path = tmp_path_factory.mktemp("learning-schema") / "learning.sqlite"
    SqliteLearningStore(path).close()
    return _closed_schema(path)


@pytest.fixture(scope="session")
def _history_schema(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
    from polyglotic_desktop.core.history import Retention

    path = tmp_path_factory.mktemp("history-schema") / "history.db"
    SqliteHistory(path, rules=Retention()).close()
    return _closed_schema(path)


@pytest.fixture
def learning_file(_store_dir: Path, _learning_schema: bytes) -> Path:
    path = _store_dir / "learning.sqlite"
    path.write_bytes(_learning_schema)
    return path


@pytest.fixture
def history_file(_store_dir: Path, _history_schema: bytes) -> Path:
    path = _store_dir / "history.db"
    path.write_bytes(_history_schema)
    return path
