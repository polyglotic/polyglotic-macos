"""Real scratch checkouts for tools that compare revisions or read the index."""

import os
import subprocess
from pathlib import Path

import pytest

# Short-lived repos need neither reflogs nor background maintenance.
GIT = [
    "git",
    "-c",
    "user.name=Test",
    "-c",
    "user.email=test@example.invalid",
    "-c",
    "core.logAllRefUpdates=false",
    "-c",
    "maintenance.auto=false",
]


def isolate_git(monkeypatch: pytest.MonkeyPatch) -> None:
    # A parent Git hook can export its own index, refs and config. The tools
    # also spawn Git themselves, outside the setup commands' -c overrides.
    for name in list(os.environ):
        if name.startswith("GIT_") and not name.startswith("GIT_TRACE"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def git(root: Path, *args: str, stdin: bytes | None = None) -> str:
    return (
        subprocess.run(
            [*GIT, *args], cwd=root, input=stdin, capture_output=True, check=True
        )
        .stdout.decode("utf-8")
        .strip()
    )


def commit_base(root: Path, monkeypatch: pytest.MonkeyPatch, *paths: str) -> None:
    isolate_git(monkeypatch)
    git(root, "init", "-q", "--template=", "-b", "main")
    git(root, "add", "--", *paths)
    git(root, "commit", "-qm", "base")
