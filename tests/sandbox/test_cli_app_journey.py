"""The supported command line and its real offscreen application journey."""

from __future__ import annotations

from pathlib import Path

from tests.shell.test_shell_net import record_in_subprocess
from tests.test_command_line import run_desktop


def test_the_normal_cli_starts_the_app_and_grabs_its_main_window(
    tmp_path: Path,
) -> None:
    """The public module entry and synthetic startup both reach their boundaries."""
    cli = run_desktop("--help")
    assert cli.returncode == 0
    assert cli.stderr == ""
    assert cli.stdout.startswith("usage: python -m polyglotic_desktop.main")

    startup = record_in_subprocess("linux_start_to_quit", tmp_path)
    automatic = startup["notes"]["automatic_fonts"]

    assert startup["exit_code"] == 0
    assert startup["start"][0] == "leave_packed_environment"
    assert "desktop.show_window" in startup["start"]
    assert automatic["dictionary_held"] is True
    assert automatic["direct"] == ["packs/v1/list.signed"]
    assert automatic["injected"][0] == "packs/v1/list.signed"
    assert set(automatic["injected"][1:]) == {
        "packs/files/notosansjp-upright-2026.11.18.ttf.gz",
        "packs/files/notosansjp-ofl-2026.11.18.txt.gz",
    }
    assert automatic["registered_families"] == ["PT Sans"]
    assert automatic["repainted"] is True
    grab = startup["notes"]["main_window_grab"]
    assert grab["is_null"] is False
    assert grab["width"] > 0
    assert grab["height"] > 0
    assert startup["notes"]["pack_worker_shutdown"] == ["packs", "fonts"]
    assert "windows_deleted" in startup["stop"]
