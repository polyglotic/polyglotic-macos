"""Start with an unreadable learning store, preserve the damaged file and allow
recovery."""

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.test_background_learning import damage
from tests.test_learning_set_aside import DAMAGE, SENTENCE, contents
from tests.ui.test_check_install import checked

from polyglotic_desktop import main
from polyglotic_desktop.adapters.sqlite_learning import (
    SqliteLearningStore,
    set_aside_in,
)
from polyglotic_desktop.core.learning.levels import KnownLine
from polyglotic_desktop.core.learning.lookups import LookupContext
from polyglotic_desktop.core.shared import Level, WordStatus
from polyglotic_desktop.ports.learning import (
    LearningDataProblem,
    LearningSnapshot,
    StoredStatus,
)


@pytest.mark.parametrize("english", [False, True])
@pytest.mark.parametrize("damage", ["a folder", "cut off", "not SQLite"])
def test_the_learning_tools_start_with_a_new_store(
    bundled_dictionaries: Path, tmp_path: Path, damage: str, english: bool
) -> None:
    folder = bundled_dictionaries
    data = tmp_path / "data"
    data.mkdir()
    name = "learning-en.sqlite" if english else "learning.sqlite"
    make, _ = DAMAGE[damage]
    make(data / name)
    before = list(contents(data / name).values())

    tools, store = main.learner_tools(folder, english, data)

    word = tools.lookup("run" if english else "电脑")[0]
    tools.vocabulary.set_status(word.entry_id, WordStatus.KNOWN)
    assert not tools.vocabulary.saved_words
    store.close()
    (aside,) = set_aside_in(data)  # with its WAL files, if SQLite made them
    assert list(contents(data / aside).values()) == before  # kept as it was
    again, store = main.learner_tools(folder, english, data)
    assert again.vocabulary.status(again.facts(word)).status is WordStatus.KNOWN
    store.close()


@pytest.mark.windows_only  # a whole check: the windows need the OS's adapters
def test_check_install_names_the_files_set_aside(
    bundled_dictionaries: Path, tmp_path: Path
) -> None:
    """Listed, never opened; the check passes - the app starts."""
    data = tmp_path / "data"
    data.mkdir()
    for name in (
        "learning.sqlite.damaged-20261108T063000Z",
        "learning.sqlite.damaged-20261108T063000Z-wal",
        "learning-en.sqlite.damaged-20261101T000000Z",
    ):
        (data / name).write_bytes(b"set aside")

    code, found = checked(tmp_path, bundled_dictionaries, data=data)

    assert code == 0 and found["ok"] is True, found
    assert found["learning_set_aside"] == [
        "learning-en.sqlite.damaged-20261101T000000Z",
        "learning.sqlite.damaged-20261108T063000Z",
    ]


def test_a_new_store_is_new_and_a_whole_one_isnt(
    bundled_dictionaries: Path, tmp_path: Path
) -> None:
    """What `main` tells the exchange, so it syncs from the start, and Home
    and Help, so they say so."""
    folder = bundled_dictionaries
    data = tmp_path / "data"
    tools, store = main.learner_tools(folder, False, data)
    assert tools.learning_data_new  # a first start
    assert tools.learning_set_aside is None
    store.close()
    tools, store = main.learner_tools(folder, False, data)
    assert not tools.learning_data_new
    store.close()
    DAMAGE["not SQLite"][0](data / "learning.sqlite")
    tools, store = main.learner_tools(folder, False, data)
    assert tools.learning_data_new  # set aside
    aside = tools.learning_set_aside  # for Home and Help to say so
    assert aside is not None and aside.problem is LearningDataProblem.DAMAGED
    assert aside.path.name == set_aside_in(data)[0]
    store.close()
    tools, store = main.learner_tools(folder, False, data)
    assert tools.learning_set_aside is None  # once
    store.close()


def test_what_the_server_keeps_comes_back_and_the_rest_stays_aside(
    bundled_dictionaries: Path,
    tmp_path: Path,
) -> None:
    """Sync restores saved words and statuses. The level comes from its separate local
    copy (decision 0048)."""
    folder = bundled_dictionaries
    data = tmp_path / "data"
    tools, store = main.learner_tools(folder, False, data)
    vocabulary = tools.vocabulary
    vocabulary.set_level(Level("hsk-2025", 3))
    computer = tools.lookup("电脑")[0]
    me = tools.lookup("人")[0]
    text = main.entry_text(tools, computer.entry_id)
    assert text is not None
    vocabulary.save(
        computer.entry_id, text.headword, text.traditional, text.reading,
        text.meaning, LookupContext(SENTENCE, "My computer froze again"),
    )  # fmt: skip
    vocabulary.set_status(computer.entry_id, WordStatus.KNOWN)
    me_text = main.entry_text(tools, me.entry_id)
    assert me_text is not None
    vocabulary.learn(me.entry_id, me_text, LookupContext(SENTENCE))
    vocabulary.caption_finished("a", tools.words_in(SENTENCE), False)
    vocabulary.mark_exported([computer.entry_id])
    on_the_server = vocabulary.learning_state()  # what this PC has sent
    store.close()
    DAMAGE["overwritten in places"][0](data / "learning.sqlite")

    tools, store = main.learner_tools(folder, False, data)
    vocabulary = tools.vocabulary
    changed = vocabulary.apply_from_server(
        on_the_server, lambda entry_id: main.entry_text(tools, entry_id)
    )

    assert changed == 3
    assert vocabulary.status_of_entry(computer.entry_id).status is WordStatus.KNOWN
    assert vocabulary.status_of_entry(me.entry_id).status is WordStatus.NEW
    assert {w.entry_id: w.headword for w in vocabulary.saved_words} == {
        computer.entry_id: "电脑",
        me.entry_id: me_text.headword,
    }
    saved = vocabulary.saved_word(computer.entry_id)
    assert saved is not None
    # not back: only this PC had them
    assert saved.source_sentence == ""
    assert vocabulary.deck_word(me.entry_id) is None  # its line
    assert vocabulary.line == KnownLine.picked(Level("hsk-2025", 3))  # kept
    assert vocabulary.exposures(computer.entry_id).heard == 0
    assert not vocabulary.is_exported(computer.entry_id)
    store.close()


def test_damage_found_by_the_first_read_is_set_aside_as_at_the_start(
    bundled_dictionaries: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Damage SQLite's own check missed, found by the snapshot's read: set
    aside, and a new store started - not an empty session."""
    folder = bundled_dictionaries
    data = tmp_path / "data"
    tools, store = main.learner_tools(folder, False, data)
    store.close()
    load = SqliteLearningStore.load
    reads: list[SqliteLearningStore] = []

    def damaged_once(self: SqliteLearningStore) -> LearningSnapshot:
        reads.append(self)
        if len(reads) == 1:
            raise damage()
        return load(self)

    monkeypatch.setattr(SqliteLearningStore, "load", damaged_once)

    tools, store = main.learner_tools(folder, False, data)

    assert not store.out  # the new one
    assert tools.learning_data_new  # syncs back from the start
    aside = tools.learning_set_aside
    assert aside is not None and aside.path.exists()
    tools.vocabulary.set_status(tools.lookup("电脑")[0].entry_id, WordStatus.KNOWN)
    store.close()
    assert (data / "learning.sqlite").exists()


def test_damage_found_later_tells_the_tools_once(
    qapp: QApplication,
    bundled_dictionaries: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A save failing on a damaged file, from the store's thread to the
    learner's tools: nothing more is saved, and where the file went."""
    folder = bundled_dictionaries
    data = tmp_path / "data"
    tools, store = main.learner_tools(folder, False, data)
    seen: list[object] = []
    tools.learning_damaged.connect(seen.append)

    def damaged(self: SqliteLearningStore, status: StoredStatus) -> None:
        raise damage()

    monkeypatch.setattr(SqliteLearningStore, "save_status", damaged)
    computer = tools.lookup("电脑")[0]
    tools.vocabulary.set_status(computer.entry_id, WordStatus.KNOWN)
    tools.vocabulary.set_status(computer.entry_id, WordStatus.LEARNING)
    store.flush()
    qapp.processEvents()  # emitted on the store's thread: queued

    assert len(seen) == 1
    assert tools.learning_unsaved
    aside = tools.learning_set_aside
    assert aside is not None and aside.path.exists()
    assert not (data / "learning.sqlite").exists()
    status = tools.vocabulary.status_of_entry(computer.entry_id).status
    assert status is WordStatus.NEW
    store.close()


@pytest.mark.parametrize("damage", ["cut off", "a folder"])
def test_deleting_the_learning_data_forgets_the_file_set_aside_once_its_gone(
    qapp: QApplication, bundled_dictionaries: Path, tmp_path: Path, damage: str
) -> None:
    """Deleting local data must also clear references to the copy set aside at
    startup."""
    folder = bundled_dictionaries
    data = tmp_path / "data"
    data.mkdir()
    make, _ = DAMAGE[damage]
    make(data / "learning.sqlite")
    tools, store = main.learner_tools(folder, False, data)
    aside = tools.learning_set_aside
    assert aside is not None and aside.path.exists()

    tools.vocabulary.delete_learning_data()
    store.flush()
    qapp.processEvents()  # told on the store's thread: queued

    if damage == "a folder":
        assert aside.path.is_dir() and tools.learning_set_aside == aside
    else:
        assert not aside.path.exists() and tools.learning_set_aside is None
    store.close()
