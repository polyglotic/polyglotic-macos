"""Start even if a row in the learner's store is unreadable."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from functools import cache
from pathlib import Path

import pytest
from tests.lexicon.sample import chinese_sample, english_sample
from tests.test_learning_unreadable_rows import GARBLED, rows_in
from tests.ui.fakes import close_learner_dictionaries
from tests.ui.test_check_install import checked

from polyglotic_desktop import main
from polyglotic_desktop.adapters.sqlite_learning import (
    LearningStoreUnreadableError,
    SqliteLearningStore,
    set_aside_in,
)
from polyglotic_desktop.core.learning.vocabulary import Vocabulary
from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import (
    DEFAULT_CHINESE_SCHEME,
    ENGLISH_FREQUENCY,
)
from polyglotic_desktop.core.shared import WordStatus


@cache
def _known_word(english: bool) -> tuple[str, bytes]:
    """Seed the same entry IDs that the bundled dictionaries resolve at startup."""
    text = "run" if english else "电脑"
    dictionary = (
        EnglishDictionary(english_sample())
        if english
        else ChineseDictionary(chinese_sample())
    )
    scheme = ENGLISH_FREQUENCY if english else DEFAULT_CHINESE_SCHEME
    with closing(SqliteLearningStore(":memory:")) as store:
        vocabulary = Vocabulary(store, dictionary.facts, scheme.id)
        vocabulary.set_status(dictionary.lookup(text)[0].entry_id, WordStatus.KNOWN)
        return text, store._db.serialize()


@contextmanager
def _seed_file(
    path: Path, *, english: bool
) -> Iterator[tuple[str, sqlite3.Connection]]:
    """Only startup and check-install need the finished, damaged file."""
    text, image = _known_word(english)
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.deserialize(image)
        yield text, db
        path.write_bytes(db.serialize())


def _garble_three(db: sqlite3.Connection, dictionary: str) -> None:
    db.executemany(
        "INSERT INTO statuses VALUES (?, 'mastered', 'learner', '2026-11-08T06:30:00+00:00')",
        [(f"{dictionary}:bad{n}",) for n in range(3)],
    )


@pytest.mark.parametrize("english", [False, True])
@pytest.mark.parametrize(
    "garble", ["a status's bad time", "a status this app doesn't know"]
)
def test_a_garbled_row_never_stops_the_start(
    bundled_dictionaries: Path, tmp_path: Path, garble: str, english: bool
) -> None:
    folder = bundled_dictionaries
    data = tmp_path
    path = data / ("learning-en.sqlite" if english else "learning.sqlite")
    with _seed_file(path, english=english) as (text, db):
        db.execute(*GARBLED[garble])

    tools, store = main.learner_tools(folder, english, data)

    try:
        word = tools.lookup(text)[0]
        assert tools.vocabulary.status(tools.facts(word)).status is WordStatus.KNOWN
        assert not tools.learning_data_new and tools.learning_set_aside is None
    finally:
        store.close()
        close_learner_dictionaries(tools)
    assert rows_in(path, "statuses") == 2  # the garbled one kept
    assert set_aside_in(data) == []


def test_too_many_stop_the_start_with_nothing_set_aside_or_written(
    bundled_dictionaries: Path,
    tmp_path: Path,
) -> None:
    folder = bundled_dictionaries
    data = tmp_path
    path = data / "learning.sqlite"
    with _seed_file(path, english=False) as (_, db):
        _garble_three(db, "cedict")
    # Match the writer's WAL mode before comparing bytes. Startup would
    # otherwise change the SQLite header even when it refuses every write.
    with closing(sqlite3.connect(path)) as file:
        file.execute("PRAGMA journal_mode = WAL")
    before = path.read_bytes()

    with pytest.raises(LearningStoreUnreadableError):
        main.learner_tools(folder, False, data)

    assert set_aside_in(data) == []
    assert path.read_bytes() == before


@pytest.mark.windows_only  # a whole check: the windows need the OS's adapters
def test_check_install_counts_unreadable_rows_and_fails_on_a_refused_store(
    bundled_dictionaries: Path,
    tmp_path: Path,
) -> None:
    folder = bundled_dictionaries
    data = tmp_path / "data"
    data.mkdir()
    with _seed_file(data / "learning.sqlite", english=False) as (_, db):
        db.execute(*GARBLED["a status's bad time"])
    with _seed_file(data / "learning-en.sqlite", english=True) as (_, db):
        _garble_three(db, "ecdict")

    code, found = checked(tmp_path, dictionaries=folder, data=data)

    assert code == 1 and found["ok"] is False, found
    assert found["learning_unreadable"] == {
        "learning-en.sqlite": 3,
        "learning.sqlite": 1,
    }
    assert found["learning_refused"] == {"learning-en.sqlite": "statuses"}
    assert found["error"] == "learning data refused: learning-en.sqlite"
    assert "mastered" not in str(found) and "bad" not in str(found)
