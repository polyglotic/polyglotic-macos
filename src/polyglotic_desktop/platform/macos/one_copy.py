"""One copy of the app per user and data folder on a Mac (`ports.one_copy`,
decision 0101), as Windows' named mutex keeps it on
Windows (`platform/windows/one_copy.py`).

- `FileLock` is the `CopyLock`: an exclusive `flock` on a file named for
  the copy, in `~/Library/Application Support/Polyglotic/locks`. macOS
  lets the lock go when the process ends, however it ends, so a crash
  leaves no stale lock - the file stays, unlocked, and the next start
  takes it. A second start finds it locked and closes its own file at once.
- `let_to_front` does nothing: macOS has no hand-over like Windows'
  `AllowSetForegroundWindow`; the copy that runs raises its own window
  when asked (`ui/one_copy.py`'s local socket, Qt's on each OS).
"""

import logging
from pathlib import Path

from polyglotic_desktop.platform.macos.system import data_folder
from polyglotic_desktop.platform.posix_copy_lock import PosixFileLock

log = logging.getLogger(__name__)


def locks_folder() -> Path:
    return data_folder() / "locks"


class FileLock(PosixFileLock):
    """`CopyLock` as an exclusive `flock` on `<folder>/<name>.lock`."""

    folder_mode = None
    platform_error = "flock is macOS's and Linux's"
    log = log

    def __init__(self, name: str, folder: Path | None = None) -> None:
        super().__init__((folder or locks_folder()) / f"{name}.lock")


def let_to_front(_pid: int) -> None:
    """`LetToFront`: nothing to hand on, on a Mac."""
