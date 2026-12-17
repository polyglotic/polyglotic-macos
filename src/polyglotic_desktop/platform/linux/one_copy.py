"""One copy of the app per user and data folder on Linux (`ports.one_copy`,
decision 0101), as the Mac keeps it
(`platform/macos/one_copy.py`) and Windows' named mutex does.

- `FileLock` is the `CopyLock`: an exclusive `flock` on a file named for
  the copy, in `$XDG_RUNTIME_DIR/Polyglotic` (`system.runtime_folder`).
  Linux lets the lock go when the process ends, however it ends, so a
  crash leaves no stale lock. A second start finds it locked and closes
  its own file at once.
- `let_to_front` does nothing: the copy that runs raises its own window
  when asked (`ui/one_copy.py`'s local socket).
"""

import logging
from pathlib import Path

from polyglotic_desktop.platform.linux.system import runtime_folder
from polyglotic_desktop.platform.posix_copy_lock import PosixFileLock

log = logging.getLogger(__name__)


class FileLock(PosixFileLock):
    """`CopyLock` as an exclusive `flock` on `<folder>/<name>.lock`."""

    folder_mode = 0o700
    platform_error = "flock is Linux's and macOS's"
    log = log

    def __init__(self, name: str, folder: Path | None = None) -> None:
        super().__init__((folder or runtime_folder()) / f"{name}.lock")


def let_to_front(_pid: int) -> None:
    """`LetToFront`: nothing to hand on, on Linux."""
