"""Build closed SQLite seeds once for private shell subprocess profiles."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest


def _compact_pages(path: Path) -> None:
    # Tiny fixtures otherwise write a full 4 KiB page per changed index and
    # WAL frame. VACUUM persists the page size before the adapters enable WAL.
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA page_size=512")
        db.execute("VACUUM")


@pytest.fixture(scope="session")
def shell_templates(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from tests.shell.recorder import make_sample_dictionaries, save_seed_consent

    root = tmp_path_factory.mktemp("shell-templates")
    samples = make_sample_dictionaries(root / "dictionaries")
    for sample in samples.glob("*.sqlite"):
        _compact_pages(sample)
    path = root / "outbox.sqlite"
    _compact_pages(path)
    # Closing the only connection checkpoints the seed and preserves WAL mode.
    save_seed_consent(path)
    return root


@pytest.fixture(scope="module", autouse=True)
def share_shell_templates(shell_templates: Path) -> Iterator[None]:
    from tests.shell.recorder import CONSENT_TEMPLATE_ENV, DICTIONARY_TEMPLATE_ENV

    # Module fixtures such as _excluded_profile launch children before function
    # setup. Restore the environment before pytest enters a non-shell module.
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv(CONSENT_TEMPLATE_ENV, str(shell_templates / "outbox.sqlite"))
        patch.setenv(DICTIONARY_TEMPLATE_ENV, str(shell_templates / "dictionaries"))
        yield


@pytest.fixture(scope="session")
def recording_seed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # Leave the schema version at zero so learning still runs its new-store
    # startup. Each child creates the real tables on its own writable copy.
    root = tmp_path_factory.mktemp("recording-seed")
    for name in ("learning.sqlite", "history.db"):
        _compact_pages(root / name)
    return root
