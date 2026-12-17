"""Choose the desktop defaults and validate options before opening a copy."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from polyglotic_desktop.core.releases.identity import current
from polyglotic_desktop.main.feedback_reports import installed
from polyglotic_desktop.main.host import NoOsAdapters, os_adapters
from polyglotic_desktop.main.pack_delivery import PACKS
from polyglotic_desktop.main.startup_logging import start_logging
from polyglotic_desktop.ports.startup import IN_TRAY, VELOPACK_HOOK

if TYPE_CHECKING:
    import argparse

log = logging.getLogger("polyglotic_desktop.main")

_BUILD_IDENTITY = current()
"""Release, preview or rehearsal identity from the build stamp."""

SERVER = _BUILD_IDENTITY.server
"""Default server for this build (decision 0015). Development can override
it with `--server`."""

UPDATES = _BUILD_IDENTITY.update_feed(Path(sys.executable).resolve().parent)
"""Default update feed (decision 0015). Previews and rehearsals use private
folders to isolate them from release updates. Use `--updates` for local tests."""


def beside_the_app(executable: str | Path | None = None) -> Path:
    """Locate bundled resources beside the executable or in the Mac bundle's
    signed `Contents/Resources` directory."""
    path = Path(executable if executable is not None else sys.executable)
    folder = path.parent
    if folder.name == "MacOS" and folder.parent.name == "Contents":
        return folder.parent / "Resources"
    return folder


def dictionaries_folder() -> Path:
    """The dictionary files: beside the packed app's `Polyglotic.exe`, as
    separate, unlocked files (decision 0009); from source, where
    `tools.dictionaries.build` writes them."""
    if installed():
        return beside_the_app() / "dictionaries"
    return Path("build/dictionaries")


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """The command line's options."""
    return command_line().parse_args(argv)


def command_line() -> argparse.ArgumentParser:
    """The options the app takes (`arguments`)."""
    from polyglotic_desktop.command_line import build_command_line

    return build_command_line(
        server=SERVER,
        updates=UPDATES,
        packs=PACKS,
        dictionaries=dictionaries_folder(),
        in_tray=IN_TRAY,
    )


def refuse_unknown_arguments(
    argv: list[str] | None = None,
) -> argparse.Namespace | None:
    """Reject unknown options with exit code 2 before opening any user data.

    Log only option names because values can contain private text or paths.
    Leave Velopack hooks to `run_installer_hooks`."""
    given = sys.argv[1:] if argv is None else argv
    if any(a.startswith(VELOPACK_HOOK) for a in [*given, *sys.argv[1:]]):
        return None
    known, unknown = command_line().parse_known_args(argv)
    if not unknown:
        return known
    data: Path | None = known.data
    if data is None:
        try:
            data = os_adapters().data_folder()
        except NoOsAdapters:
            data = None  # Python's own last resort prints it, where there's a console
    if data is not None:
        start_logging(data)
    options = [a.split("=", 1)[0] for a in unknown if a.startswith("-")]
    log.warning(
        "not started: the command line has %s this version doesn't know"
        " (%d argument%s it doesn't know in all; exit 2)",
        ", ".join(options) or "arguments",
        len(unknown),
        "" if len(unknown) == 1 else "s",
    )
    sys.exit(2)
