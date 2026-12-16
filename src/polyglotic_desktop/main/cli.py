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
"""Which copy this is: the release, a preview or a rehearsal, from the
build's stamp (`core.releases.identity`, polyglotic-hq 1045)."""

SERVER = _BUILD_IDENTITY.server
"""The live server, built into every installed copy (the domain since
2026-11-09; the tunnel's address since 2026-11-11, polyglotic-hq DECISIONS
#108). Changed only by a pull request, never by the build (decision
0015); `--server` overrides it for development, and for the PC the server
runs on. A rehearsal's is its own (`identity`)."""

UPDATES = _BUILD_IDENTITY.update_feed(Path(sys.executable).resolve().parent)
"""The update feed, built into every installed copy (decision 0015). Not
served yet on 2026-11-11: the first friends' builds find no feed and stay
as installed. `--updates` overrides it to try updates from a folder on
this PC. A preview's or rehearsal's is its private folder, else its own
program folder: never the release's (`identity`, RULES #7)."""


def beside_the_app(executable: str | Path | None = None) -> Path:
    """Where the build puts its own files - the dictionaries, the notices,
    the release notes, the licences (tools/package/build.py): beside the
    packed app's `Polyglotic.exe` on Windows; inside a macOS app's
    `Contents/Resources`, since `Contents/MacOS` holds only code and its
    signature seals Resources (polyglotic-hq 410). `executable`: the packed
    app's (`sys.executable` unless given)."""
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
    """Ends the process here, with code 2, when the command line holds
    anything this version doesn't know - saying so in the app's log (and
    on the console, from source), never in a box, before anything is
    opened (polyglotic-hq 569). An option it doesn't know is a caller
    expecting what this version can't do (`--check-release`, given to
    0.1.9 on 2026-11-20): starting anyway would run the whole app, on the
    account's own data folder if `--data` wasn't given as well. Only the
    options' names are logged - their values may be paths or text. The
    installer's hooks (`--veloapp-...`) are Velopack's, left for
    `run_installer_hooks`. Otherwise return the options for the copy check
    and normal startup."""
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
