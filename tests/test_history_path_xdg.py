"""Where History lives on Linux when `XDG_DATA_HOME` is empty, relative or set.

The XDG Base Directory spec says an empty value means unset, and a relative
one is invalid and ignored; either way History stays in `~/.local/share`.
"""

from __future__ import annotations

from pathlib import Path

from polyglotic_desktop.adapters.sqlite_history import history_path

# A bare "/home/me" has no drive on Windows.
HOME = Path("home").absolute()


def test_an_empty_xdg_data_home_is_unset() -> None:
    result = history_path(platform="linux", environ={"XDG_DATA_HOME": ""}, home=HOME)
    assert result == HOME / ".local" / "share" / "polyglotic" / "history.db"
    assert result.is_absolute()


def test_a_relative_xdg_data_home_is_ignored() -> None:
    result = history_path(
        platform="linux", environ={"XDG_DATA_HOME": "data"}, home=HOME
    )
    assert result == HOME / ".local" / "share" / "polyglotic" / "history.db"
    assert result.is_absolute()


def test_an_absolute_xdg_data_home_is_used() -> None:
    result = history_path(
        platform="linux",
        environ={"XDG_DATA_HOME": str(HOME / "data")},
        home=HOME,
    )
    assert result == HOME / "data" / "polyglotic" / "history.db"
    assert result.is_absolute()
