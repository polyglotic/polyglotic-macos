"""Share a checkpointed consent seed across shell subprocesses."""

from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def consent_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from tests.shell.recorder import save_seed_consent

    # Closing the only connection checkpoints the seed and preserves WAL mode,
    # which SQLite cannot enable on an in-memory database.
    path = tmp_path_factory.mktemp("consent") / "outbox.sqlite"
    save_seed_consent(path)
    return path


@pytest.fixture(autouse=True)
def share_consent_template(
    consent_template: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.shell.recorder import CONSENT_TEMPLATE_ENV

    monkeypatch.setenv(CONSENT_TEMPLATE_ENV, str(consent_template))
