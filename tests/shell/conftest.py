"""Build closed SQLite seeds once for private shell subprocess profiles."""

import json
import shutil
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path

import pytest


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
def shell_templates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from tests.shell.recorder import make_sample_dictionaries, save_seed_consent

    root = tmp_path_factory.mktemp("shell-templates")
    samples = make_sample_dictionaries(root / "dictionaries")
    for sample in samples.glob("*.sqlite"):
        with closing(sqlite3.connect(sample)) as db:
            _compact_pages(db)
    path = root / "outbox.sqlite"
    path.write_bytes(_empty_database())
    # Closing the only connection checkpoints the seed and preserves WAL mode.
    save_seed_consent(path)
    return root


@pytest.fixture(scope="module", autouse=True)
def share_shell_templates(shell_templates: Path) -> Iterator[None]:
    from tests.shell.recorder import (
        CONSENT_TEMPLATE_ENV,
        DICTIONARY_TEMPLATE_ENV,
        TICKS_ENV,
    )

    from polyglotic_desktop.ui.theme import MARGIN
    from polyglotic_desktop.ui_next import style

    colours = (MARGIN.light.ACCENT_TEXT, MARGIN.dark.ACCENT_TEXT)
    ticks = {colour: style.tick(colour) for colour in colours}

    # Module fixtures such as _excluded_profile launch children before function
    # setup. Restore the environment before pytest enters a non-shell module.
    with pytest.MonkeyPatch.context() as patch:
        # ONNX Runtime otherwise opens a telemetry SQLite database per child,
        # even when speech detection runs entirely offline.
        patch.setenv("ORT_DISABLE_TELEMETRY", "1")
        patch.setenv(TICKS_ENV, json.dumps(ticks))
        patch.setenv(CONSENT_TEMPLATE_ENV, str(shell_templates / "outbox.sqlite"))
        patch.setenv(DICTIONARY_TEMPLATE_ENV, str(shell_templates / "dictionaries"))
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
def saved_profile(
    tmp_path_factory: pytest.TempPathFactory,
    recording_seed: Path,
    empty_clip_store: bytes,
) -> tuple[bytes, bytes]:
    from tests.shell.recording_profile import OLD, add_old_session
    from tests.shell.test_recording_retention_quit import PCM

    from polyglotic_desktop.platform.clip_store import ClipStore, flac
    from polyglotic_desktop.ports.clips import ClipMode, Recording

    path = tmp_path_factory.mktemp("saved-profile")
    history = path / "history.db"
    shutil.copyfile(recording_seed / history.name, history)
    add_old_session(path)
    clips = path / "audio-clips.sqlite"
    clips.write_bytes(empty_clip_store)
    ClipStore(clips).append(
        Recording("saved", OLD, 0, ClipMode.SENTENCE, "fixture", 0),
        [(0, flac(PCM))],
    )
    assert set(path.iterdir()) == {history, clips}
    return history.read_bytes(), clips.read_bytes()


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
    saved_profile: tuple[bytes, bytes],
) -> Path:
    # Faults and restarts must see the same private writable databases,
    # including any pending deletion from the first run.
    history, clips = saved_profile
    data = tmp_path / "data"
    data.mkdir()
    (data / "history.db").write_bytes(history)
    (data / "audio-clips.sqlite").write_bytes(clips)
    return tmp_path
