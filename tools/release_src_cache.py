"""Publish and clean up read-only release sources shared by parallel test batches."""

from __future__ import annotations

import os
import secrets
import shutil
import time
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


def set_readonly_tree(root: Path) -> None:
    """Lock cached entries bottom-up so child imports cannot write into the cache."""
    for current, _dirs, files in os.walk(root, topdown=False, followlinks=False):
        current_path = Path(current)
        for name in files:
            file_path = current_path / name
            if not file_path.is_symlink():
                file_path.chmod(0o444)
        if not current_path.is_symlink():
            current_path.chmod(0o555)


def prepare_entry(entry: Path, write: Callable[[Path], str]) -> None:
    """Give shared and private copies the same read-only verification marker."""
    marker = write(entry)
    (entry / ".ready").write_bytes(f"{marker}\n".encode())
    set_readonly_tree(entry)


def publish_entry(
    entry: Path, valid: Callable[[], bool], write: Callable[[Path], str]
) -> bool:
    """Atomically publish a complete tree or ZIP, or let the caller use a private copy."""
    if valid():
        return True
    entry.parent.mkdir(parents=True, exist_ok=True)
    guard = entry.with_name(f"{entry.name}.lock")
    # Claim the work before building the archive or writing any staging files.
    # An interrupted worker can leave its directory behind. Give a live peer
    # up to two seconds, then use a private copy without stealing its guard.
    try:
        guard.mkdir()
    except FileExistsError:
        for _ in range(80):
            if not guard.exists():
                break
            time.sleep(0.025)
        return valid()

    suffix = f"{os.getpid()}.{secrets.token_hex(4)}"
    staging = entry.with_name(f"{entry.name}.tmp.{suffix}")
    try:
        # Keep the second validity check and both renames under the same
        # guard so a stale repair cannot move a peer's newly published entry.
        if valid():
            return True
        prepare_entry(staging, write)
        try:
            if entry.exists():
                broken = entry.with_name(f"{entry.name}.broken.{suffix}")
                entry.rename(broken)
                rmtree_writable(broken)
            staging.rename(entry)
            return True
        except OSError:
            return valid()
    finally:
        guard.rmdir()
        rmtree_writable(staging)
