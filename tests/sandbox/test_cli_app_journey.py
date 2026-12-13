"""The supported command line and its real offscreen application journey."""

from __future__ import annotations

from pathlib import Path

import pytest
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


def test_the_cli_installs_a_signed_dictionary_and_reopens_it_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same profile looks up a downloaded word in two fresh processes."""
    from tests.packs_server import StandIn
    from tests.packs_storage import publish, tiny_pack

    built = tmp_path / "built"
    signed = tmp_path / "signed"
    tiny_pack(built)
    tiny_pack(built, meanings="zh")
    assert publish(monkeypatch, signed, built) == 0
    url = tmp_path / "dictionary-fixture-url.txt"
    installed = tmp_path / "run/dictionaries/packs/wiktru-en-2026.11.14.sqlite"
    assert not installed.exists()

    with StandIn(signed) as online:
        url.write_text(online.base, encoding="utf-8")
        first = record_in_subprocess("signed_dictionary_install", tmp_path)
        assert "pack_journey_error" not in first["notes"], first["notes"]
        assert any(
            path == "packs/files/wiktru-en-2026.11.14.sqlite.gz" and status == 200
            for path, _, status in online.requests
        )
    installed_bytes = installed.read_bytes()

    with StandIn(tmp_path / "offline") as offline:
        offline.faults.status["packs/v1/list.signed"] = 503
        url.write_text(offline.base, encoding="utf-8")
        second = record_in_subprocess("signed_dictionary_cold_reopen", tmp_path)
        assert "pack_journey_error" not in second["notes"], second["notes"]
        assert all(status >= 400 for _, _, status in offline.requests)

    assert installed.read_bytes() == installed_bytes
    for checked in (first, second):
        assert checked["exit_code"] == 0
        assert checked["notes"]["pack_lookup"] == {
            "word": "дом",
            "basic": True,
            "senses": ["house"],
        }
        assert all(dimension > 0 for dimension in checked["notes"]["main_window_grab"])
        assert checked["notes"]["pack_worker_shutdown"] == ["packs", "fonts"]
        assert "windows_deleted" in checked["stop"]
