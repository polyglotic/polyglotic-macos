"""Reserve a quiet window for standalone measurements on the shared Linux VM."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import BinaryIO

from tools.ci_workers import WorkerPool, _lock

# Give ordinary jobs three minutes to finish naturally. Under continuous
# demand, pause admissions for up to three more minutes to let them drain.
GRACE_SECONDS = 180
WAIT_SECONDS = 360


def _occupied(folder: Path) -> bool:
    # Even slots beyond this job's CPU affinity can have live owners.
    for path in folder.iterdir():
        if path.name.isdecimal():
            with path.open("ab") as slot:
                if not _lock(slot):
                    return True
    return False


class _QuietTimingPool(WorkerPool):
    def __init__(self, folder: Path, gate: BinaryIO):
        super().__init__(1, timing=True)
        self.folder = folder
        self.gate = gate

    def _reserve(self, want: int) -> None:
        elapsed = monotonic() - self._start
        if elapsed >= WAIT_SECONDS:
            raise SystemExit("Timed out waiting for a quiet worker pool")
        try:
            # Check and admit under the same lock as every other worker.
            # Never hold the budget across polls or while pytest runs.
            with (self.folder / "budget").open("a+b") as budget:
                if not _lock(budget):
                    return
                busy = _occupied(self.folder)
                if busy and elapsed < GRACE_SECONDS:
                    return
                # Exclusive also excludes other timing waiters. Keep it through
                # pytest so a new job cannot start just after the pool empties.
                if not _lock(self.gate) or busy:
                    return
                self._admit(want, self.folder, budget)
        except (OSError, ValueError, RuntimeError) as exc:
            # WorkerPool normally falls back to an uncoordinated serial worker.
            raise SystemExit(f"Cannot reserve a quiet worker: {exc}") from exc


@contextmanager
def quiet_timing_pool() -> Iterator[WorkerPool]:
    folder = Path.home() / ".cache/ci-polyglotic-workers"
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / "timing").open("ab") as gate, _QuietTimingPool(folder, gate) as pool:
        yield pool
