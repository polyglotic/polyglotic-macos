"""Where History lives on Linux when `XDG_DATA_HOME` is empty, relative or set.

The XDG Base Directory spec says an empty value means unset, and a relative
one is invalid and ignored; either way History stays in `~/.local/share`.
"""

from __future__ import annotations

from pathlib import Path

from polyglotic_desktop.adapters.sqlite_history import history_path

# Under tmp_path: absolute on the host, Windows as well as Linux - a bare
# "/home/me" has no drive on Windows, so isn't absolute there (desk on #1699)


def test_an_empty_xdg_data_home_is_unset(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = history_path(platform="linux", environ={"XDG_DATA_HOME": ""}, home=home)
    assert result == home / ".local" / "share" / "polyglotic" / "history.db"
    assert result.is_absolute()


def test_a_relative_xdg_data_home_is_ignored(tmp_path: Path) -> None:
    home = tmp_path / "home"
    result = history_path(
        platform="linux", environ={"XDG_DATA_HOME": "data"}, home=home
    )
    assert result == home / ".local" / "share" / "polyglotic" / "history.db"
    assert result.is_absolute()


def test_an_absolute_xdg_data_home_is_used(tmp_path: Path) -> None:
    result = history_path(
        platform="linux",
        environ={"XDG_DATA_HOME": str(tmp_path / "data")},
        home=tmp_path / "home",
    )
    assert result == tmp_path / "data" / "polyglotic" / "history.db"
    assert result.is_absolute()
