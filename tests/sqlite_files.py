"""Private disposable files and copies of closed SQLite stores."""

import os
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager, suppress
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

import pytest
from tools.pytest_fs_guard import real_fs_session

from tools import ci_cache

if TYPE_CHECKING:
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore

_SCRATCH = Path("/var/lib/polyglotic-ci/scratch")
_SMALL_PROFILE = 8 * 1024**2


class MemoryDatabase:
    """Independent SQLite connections sharing one private in-memory database."""

    def __init__(self) -> None:
        self._uri = f"file:/test-{uuid4()}?vfs=memdb"

    @property
    def uri(self) -> str:
        return self._uri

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
        from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore

        return SqliteLearningStore(self.uri)


class MemoryProfile:
    """Named in-memory SQLite databases and fakes for one isolated profile."""

    def __init__(self) -> None:
        self.history = MemoryDatabase()
        self.learning = MemoryDatabase()
        self.outbox = MemoryDatabase()
        self.collections = MemoryDatabase()
        self.clips = MemoryDatabase()
        self._settings: Any | None = None
        self._sessions: Any | None = None
        self._stack = ExitStack()

    @property
    def settings(self) -> Any:
        if self._settings is None:
            from tests.ui.fakes import MemorySettingsStore

            self._settings = MemorySettingsStore()
        return self._settings

    @property
    def sessions(self) -> Any:
        if self._sessions is None:
            from tests.test_audio_clips import MemorySessions

            self._sessions = MemorySessions()
        return self._sessions

    def __enter__(self) -> Self:
        for db in (
            self.history,
            self.learning,
            self.outbox,
            self.collections,
            self.clips,
        ):
            self._stack.enter_context(closing(db.connect()))
        return self

    def __exit__(self, *args: object) -> None:
        self._stack.close()


@pytest.fixture
def memory_profile() -> Iterator[MemoryProfile]:
    with MemoryProfile() as profile:
        yield profile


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


# Tiny fixtures otherwise write a full 4 KiB page per changed index and WAL
# frame. At 1 KiB short saved words still fit on a leaf without overflow.
COMPACT_LEARNING_PAGE_SIZE = 1024


def compact_learning_store() -> "SqliteLearningStore":
    """Prepare a small file image through the usual migrations in memory."""
    from tools.rebuild_fixtures.ladder import open_memory_store

    db = sqlite3.connect(":memory:", isolation_level=None)
    db.execute(f"PRAGMA page_size = {COMPACT_LEARNING_PAGE_SIZE}")
    return open_memory_store(":memory:", db)


@cache
def closed_learning_image(image: bytes) -> bytes:
    """Let the app enable WAL once before copying its closed database."""
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore

    with disposable_directory() as directory:
        path = directory / "learning.sqlite"
        path.write_bytes(image)
        with closing(SqliteLearningStore(path)) as store:
            assert store._db.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        return _closed_schema(path)


@pytest.fixture(scope="session")
def compact_learning_schema() -> bytes:
    """Opt into smaller pages only where the default file layout is incidental."""
    with closing(compact_learning_store()) as store:
        return closed_learning_image(store._db.serialize())


@pytest.fixture(scope="session")
@real_fs_session(
    reason="builds immutable session-shared initialized learning schema bytes once"
)
def _learning_schema(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore

    path = tmp_path_factory.mktemp("learning-schema") / "learning.sqlite"
    SqliteLearningStore(path).close()
    return _closed_schema(path)


@pytest.fixture(scope="session")
@real_fs_session(
    reason="builds immutable session-shared initialized history schema bytes once"
)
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
