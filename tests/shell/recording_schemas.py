"""Empty, compact stores for recording probes that reopen saved sentences."""

from contextlib import closing
from functools import cache


@cache
def learning_schema(empty: bytes) -> bytes:
    from tests.sqlite_files import _closed_schema, disposable_directory

    from polyglotic_desktop.adapters.sqlite_learning import SqliteLearningStore

    # A closed file preserves WAL mode, so each child can save immediately.
    # The paired outbox starts with consent only, with no sync cursor to reset.
    with disposable_directory() as directory:
        path = directory / "learning.sqlite"
        path.write_bytes(empty)
        SqliteLearningStore(path).close()
        return _closed_schema(path)


@cache
def clip_schema(empty: bytes) -> bytes:
    from tests.sqlite_files import MemoryDatabase
    from tests.test_audio_clips import memory_clip_store

    # Let the real ClipStore create its tables once. Each probe owns the
    # resulting file so independent playback readers see the worker's commits.
    database = MemoryDatabase()
    with closing(database.connect()) as db:
        database.seed(empty)
        with memory_clip_store(database) as clips:
            assert clips.recordings() == []
        return db.serialize()
