"""Declare the desktop command-line options and their argument types."""

import argparse
from pathlib import Path


def build_command_line(
    *, server: str, updates: str | Path, packs: str, dictionaries: Path, in_tray: str
) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m polyglotic_desktop.main")
    parser.add_argument(
        "--server",
        default=server,
        help=f"the server (default {server}); e.g. http://127.0.0.1:8217",
    )
    parser.add_argument("--tunables", type=Path, help="use this tunables TOML file")
    parser.add_argument("--dictionaries", type=Path, default=dictionaries)
    parser.add_argument(
        "--data", type=Path, help="where settings and learning data live"
    )
    parser.add_argument(
        "--credentials",
        help="the Credential Manager entry (default: the app's for its own server;"
        " Polyglotic/device@HOST:PORT for any other --server)",
    )
    parser.add_argument(
        "--updates",
        default=updates,
        help=f"the update feed (default {updates}), or a folder on this PC",
    )
    parser.add_argument("--next-interface", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        in_tray,
        action="store_true",
        help="start in the tray, without the main window (as Windows starts it)",
    )
    parser.add_argument(
        "--basic-dictionaries",
        nargs="?",
        const="en",
        choices=["en", "zh"],
        help="developers: the dictionary packs' meanings in English or Chinese,"
        " and English's dictionary's, whatever the interface's language",
    )
    parser.add_argument(
        "--packs-from",
        default=packs,
        help=f"developers, from source: the dictionary packs' storage (default"
        f" {packs}) - a stand-in to try downloads against, https or this PC's"
        " loopback; an installed copy ignores it",
    )
    parser.add_argument(
        "--packs-key",
        action="append",
        default=[],
        help="developers, from source: a public key (base64) a stand-in's packs"
        " list may be signed with, as well as FEED_KEYS; an installed copy ignores it",
    )
    parser.add_argument(
        "--check-install",
        type=Path,
        metavar="REPORT",
        help="build everything without showing, capturing or connecting;"
        " write what was found to REPORT (JSON) and quit",
    )
    commands = parser.add_mutually_exclusive_group()
    for command, does in (
        ("lock", "lock or unlock the caption windows"),
        ("pause", "pause or resume captioning"),
        ("hide", "hide or show the caption windows"),
    ):
        commands.add_argument(
            f"--{command}",
            dest="command",
            action="store_const",
            const=command,
            help=f"{does} of the copy that runs, as its hotkey does, and end -"
            " for a shortcut made in the desktop's own keyboard settings",
        )
    parser.set_defaults(command=None)
    for hidden in (
        "--check-capture",
        "--check-parity",
        "--check-tls",
        "--check-release",
    ):
        parser.add_argument(hidden, type=Path, help=argparse.SUPPRESS)
    return parser
