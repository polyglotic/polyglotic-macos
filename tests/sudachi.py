"""The installed Sudachi dictionary for Japanese reading tests."""

import shutil
from pathlib import Path

import sudachidict_small

SYSTEM_DIC = Path(sudachidict_small.__file__).parent / "resources" / "system.dic"


def stage_sudachi_for_reading(destination: Path) -> None:
    """Expose the dictionary under a fresh pack name for JapaneseSplit only.

    The link shares the wheel's permissions. Never use it for delivery tests
    that write to the pack directory or change the dictionary's permissions.
    """
    try:
        destination.symlink_to(SYSTEM_DIC)
    except (OSError, NotImplementedError):
        # Windows can deny symlinks. Exclusive creation also prevents writing
        # through an existing link if the caller reuses a pack directory.
        with SYSTEM_DIC.open("rb") as source, destination.open("xb") as target:
            shutil.copyfileobj(source, target)
