"""`main` must load without OS adapters and select them only at startup."""

import subprocess
import sys
from typing import cast

import pytest
from tests import conftest

from polyglotic_desktop.main import NoOsAdapters, os_adapters

WINDOWS_ONLY = (
    "polyglotic_desktop.platform.windows",
    "polyglotic_desktop.adapters.windows_credentials",
)


def test_main_loads_without_any_os_adapters() -> None:
    """Eager Windows imports prevent test collection on other platforms."""
    script = (
        "import sys, polyglotic_desktop.main\n"
        f"print('\\n'.join(m for m in sys.modules if m.startswith({WINDOWS_ONLY!r})))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    assert loaded.stdout.split() == []


def test_an_os_without_adapters_is_told_what_is_missing() -> None:
    with pytest.raises(NoOsAdapters) as error:
        os_adapters("freebsd14")
    assert "freebsd14" in str(error.value) and "platform" in str(error.value)


class Item:
    """A collected test, as the hook sees it."""

    def __init__(self, windows_only: bool, macos_only: bool = False) -> None:
        self.windows_only = windows_only
        self.macos_only = macos_only
        self.added: list[pytest.MarkDecorator] = []

    def get_closest_marker(self, name: str) -> object | None:
        if name == "macos_only":
            return name if self.macos_only else None
        return name if name == "windows_only" and self.windows_only else None

    def add_marker(self, marker: pytest.MarkDecorator) -> None:
        self.added.append(marker)


@pytest.mark.parametrize(("system", "skipped"), [("linux", 1), ("win32", 0)])
def test_windows_only_tests_are_skipped_off_windows(
    monkeypatch: pytest.MonkeyPatch, system: str, skipped: int
) -> None:
    marked, other = Item(windows_only=True), Item(windows_only=False)
    monkeypatch.setattr(sys, "platform", system)
    items = cast(list[pytest.Item], [marked, other])
    conftest.pytest_collection_modifyitems(cast(pytest.Config, None), items)
    assert (len(marked.added), len(other.added)) == (skipped, 0)


def test_whose_copy_is_asked_without_failing_where_an_os_has_no_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The early Microsoft Store check must tolerate missing OS adapters
    so `--check-install` can report what's missing."""
    import polyglotic_desktop.main.boot as boot_module

    def none_here() -> None:
        raise NoOsAdapters("none here")

    monkeypatch.setattr(boot_module, "os_adapters", none_here)
    assert boot_module.store_copy_here() is None


@pytest.mark.parametrize(
    ("system", "skipped"), [("linux", 1), ("win32", 1), ("darwin", 0)]
)
def test_macos_only_tests_are_skipped_off_macos(
    monkeypatch: pytest.MonkeyPatch, system: str, skipped: int
) -> None:
    """Exercise Keychain and native calls on macOS."""
    marked = Item(windows_only=False, macos_only=True)
    monkeypatch.setattr(sys, "platform", system)
    conftest.pytest_collection_modifyitems(
        cast(pytest.Config, None), cast(list[pytest.Item], [marked])
    )
    assert len(marked.added) == skipped
