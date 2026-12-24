"""Immutable source inputs for rollback tests running the shipped readers."""

from collections.abc import Callable
from pathlib import Path

import pytest


def import_or_skip(ref: str, dest: Path, *, repo_root: Path) -> Path:
    # Loading the settings tools imports the app. Keep unrelated tests isolated.
    from tools.settings_corpus.reopen import (
        PROVISION_COMMAND,
        ReleaseSourceUnavailable,
        release_import_path,
        release_writer_required,
    )

    try:
        return release_import_path(ref, dest, repo_root=repo_root)
    except ReleaseSourceUnavailable as exc:
        if release_writer_required():
            pytest.fail(f"{exc} (provision with `{PROVISION_COMMAND}`)")
        pytest.skip(str(exc))


@pytest.fixture(scope="session")
def release_source_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Reuse archives even when readers have different provisioning policies."""
    return tmp_path_factory.getbasetemp() / "writers"


@pytest.fixture(scope="session")
def release_source(release_source_root: Path) -> Callable[[str], Path]:
    """Share only the committed Python sources. Each child uses -B and a
    private profile. Look up the archive again to repair damaged entries."""
    from tools.settings_corpus.reopen import REPO_ROOT

    def source(commit: str) -> Path:
        dest = release_source_root / commit
        return import_or_skip(commit, dest, repo_root=REPO_ROOT)

    return source
