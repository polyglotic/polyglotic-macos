"""Build closed SQLite seeds once for private shell subprocess profiles."""

import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest
from tools.pytest_fs_guard import real_fs_session


def _compact_pages(db: sqlite3.Connection, *, auto_vacuum: bool = False) -> None:
    # Tiny fixtures otherwise write a full 4 KiB page per changed index and
    # WAL frame. Set the page size before auto-vacuum allocates its pointer map.
    db.execute("PRAGMA page_size=512")
    if auto_vacuum:
        db.execute("PRAGMA auto_vacuum=FULL")
    db.execute("VACUUM")


def _empty_database(*, auto_vacuum: bool = False) -> bytes:
    with closing(sqlite3.connect(":memory:")) as db:
        _compact_pages(db, auto_vacuum=auto_vacuum)
        return db.serialize()


@pytest.fixture(scope="session")
def empty_learning_store() -> bytes:
    return _empty_database()


@pytest.fixture(scope="session")
def empty_clip_store() -> bytes:
    return _empty_database(auto_vacuum=True)


@pytest.fixture(scope="session")
@real_fs_session(reason="builds shared sample dictionaries once per pytest session")
def shell_templates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from tests.test_sqlite_dictionary import sample_dictionary_bytes

    root = tmp_path_factory.mktemp("shell-templates")
    samples = root / "dictionaries"
    samples.mkdir()
    # SQLite cannot change the page size of a populated in-memory database.
    # Load each small dictionary into compact pages before writing it once.
    for name, image in sample_dictionary_bytes():
        with (
            closing(sqlite3.connect(":memory:")) as source,
            closing(sqlite3.connect(":memory:")) as db,
        ):
            source.deserialize(image)
            _compact_pages(db)
            db.executescript("\n".join(source.iterdump()))
            (samples / name).write_bytes(db.serialize())
    return root


@pytest.fixture(scope="session")
@real_fs_session(reason="seeds shared outbox consent database once per pytest session")
def consent_template(shell_templates: Path) -> Path:
    from tests.shell.recorder import save_seed_consent

    path = shell_templates / "outbox.sqlite"
    path.write_bytes(_empty_database())
    # Closing the only connection checkpoints the seed and preserves WAL mode.
    save_seed_consent(path)
    return path


@pytest.fixture(scope="module")
def shell_consent(consent_template: Path) -> Iterator[None]:
    """Only batches reopening a real outbox need a file-backed seed."""
    from tests.shell.recorder import CONSENT_TEMPLATE_ENV

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(CONSENT_TEMPLATE_ENV, str(consent_template))
        yield


@pytest.fixture(scope="session")
def shell_environment(shell_templates: Path) -> dict[str, str]:
    """Share immutable shell inputs with child processes, including UI probes."""
    from tests.shell.recorder import (
        DICTIONARY_TEMPLATE_ENV,
        TICKS_ENV,
    )

    from polyglotic_desktop.ui.theme import MARGIN
    from polyglotic_desktop.ui_next.kit import style

    colours = (MARGIN.light.ACCENT_TEXT, MARGIN.dark.ACCENT_TEXT)
    ticks = {colour: style.tick(colour) for colour in colours}

    # Offline speech detection otherwise opens a telemetry database per child.
    return {
        "ORT_DISABLE_TELEMETRY": "1",
        TICKS_ENV: json.dumps(ticks),
        DICTIONARY_TEMPLATE_ENV: str(shell_templates / "dictionaries"),
    }


@pytest.fixture(scope="module", autouse=True)
def share_shell_templates(shell_environment: dict[str, str]) -> Iterator[None]:
    # Module fixtures such as _excluded_profile launch children before function
    # setup. Restore the environment before pytest enters a non-shell module.
    with pytest.MonkeyPatch.context() as patch:
        for name, value in shell_environment.items():
            patch.setenv(name, value)
        yield


@pytest.fixture(scope="session")
def recording_seed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
    from polyglotic_desktop.core.history import Retention

    # History validates file identity when its second connection opens.
    root = tmp_path_factory.mktemp("recording-seed")
    history = root / "history.db"
    history.write_bytes(_empty_database())
    SqliteHistory(history, rules=Retention()).close()
    assert set(root.iterdir()) == {history}
    return root


@pytest.fixture
def recording_work(tmp_path: Path, recording_seed: Path) -> Path:
    shutil.copytree(recording_seed, tmp_path / "data")
    return tmp_path


@pytest.fixture(scope="session")
def older_history(
    tmp_path_factory: pytest.TempPathFactory, recording_seed: Path
) -> bytes:
    from tests.shell.recording_profile import add_old_session

    path = tmp_path_factory.mktemp("older-history")
    history = path / "history.db"
    shutil.copyfile(recording_seed / history.name, history)
    add_old_session(path)
    assert set(path.iterdir()) == {history}
    return history.read_bytes()


@pytest.fixture(scope="session")
def saved_clips(
    tmp_path_factory: pytest.TempPathFactory, empty_clip_store: bytes
) -> bytes:
    from tests.shell.recording_profile import OLD
    from tests.shell.test_recording_retention_quit import PCM

    from polyglotic_desktop.platform.clip_store import ClipStore, flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording

    path = tmp_path_factory.mktemp("saved-clips")
    clips = path / "audio-clips.sqlite"
    clips.write_bytes(empty_clip_store)
    ClipStore(clips).append(
        Recording("saved", OLD, 0, ClipMode.SENTENCE, "fixture", 0),
        [(0, flac(PCM))],
    )
    assert set(path.iterdir()) == {clips}
    return clips.read_bytes()


@pytest.fixture(scope="session")
def saved_dictionaries(shell_templates: Path) -> Callable[[Path], None]:
    from tests.shell.recorder import link_sample_dictionaries

    def prepare(work: Path) -> None:
        link_sample_dictionaries(
            work / "dictionaries", shell_templates / "dictionaries"
        )

    return prepare


@pytest.fixture
def saved_work(
    tmp_path: Path,
    older_history: bytes,
    saved_clips: bytes,
) -> Path:
    # Faults and restarts must see the same private writable databases,
    # including any pending deletion from the first run.
    data = tmp_path / "data"
    data.mkdir()
    (data / "history.db").write_bytes(older_history)
    (data / "audio-clips.sqlite").write_bytes(saved_clips)
    return tmp_path
