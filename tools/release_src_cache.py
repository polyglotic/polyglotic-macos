"""Shared constants and read-only cleanup helpers for the release-source cache."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

RELEASE_SRC_CACHE_ENV = "POLYGLOTIC_RELEASE_SRC_CACHE"


def make_writable(path: Path) -> None:
    """Restore owner write/execute bits before modifying or removing cached trees."""
    try:
        if path.is_symlink():
            return
        path.chmod(0o700 if path.is_dir() else 0o600)
    except OSError:
        return


def rmtree_writable(path: Path) -> None:
    """Remove `path`, resetting read-only permissions on shared cache entries."""
    if not path.exists() and not path.is_symlink():
        return
    if not path.is_dir() or path.is_symlink():
        make_writable(path)
        with suppress(OSError):
            path.unlink()
        return
    for current, dirs, files in os.walk(path, topdown=True, followlinks=False):
        current_path = Path(current)
        make_writable(current_path)
        for name in files:
            make_writable(current_path / name)
        for name in dirs:
            make_writable(current_path / name)

    def _on_error(func: Callable[..., Any], target: str, _exc: BaseException) -> None:
        target_path = Path(target)
        make_writable(target_path.parent)
        make_writable(target_path)
        func(target)

    shutil.rmtree(path, onexc=_on_error)
