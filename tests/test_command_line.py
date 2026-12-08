"""The desktop command line through its public, production entries."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from polyglotic_desktop.main import arguments


def run_desktop(*options: str) -> subprocess.CompletedProcess[str]:
    """Run the same module entry used by a from-source desktop copy."""
    return subprocess.run(
        [sys.executable, "-m", "polyglotic_desktop.main", *options],
        check=False,
        capture_output=True,
        text=True,
    )


def test_the_desktop_entry_lists_its_options_and_rejects_conflicting_commands() -> None:
    help_result = run_desktop("--help")
    assert help_result.returncode == 0
    assert "--server SERVER" in help_result.stdout
    assert "--lock" in help_result.stdout
    assert "--next-interface" not in help_result.stdout

    conflict = run_desktop("--lock", "--pause")
    assert conflict.returncode == 2
    assert "not allowed with argument --lock" in conflict.stderr


def test_the_compatibility_imports_parse_values_and_the_ignored_flag() -> None:
    parsed = arguments(
        [
            "--server",
            "http://127.0.0.1:8217",
            "--dictionaries",
            "somewhere",
            "--packs-key",
            "first",
            "--packs-key",
            "second",
            "--next-interface",
            "--hide",
        ]
    )
    assert parsed.server == "http://127.0.0.1:8217"
    assert parsed.dictionaries == Path("somewhere")
    assert parsed.packs_key == ["first", "second"]
    assert parsed.next_interface is True
    assert parsed.command == "hide"
