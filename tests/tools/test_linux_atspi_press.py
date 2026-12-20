"""Selection and activation through the packed tour's AT-SPI driver."""

import json
import sys
from collections.abc import Callable
from itertools import count
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from tools import linux_atspi_press as driver
from tools import linux_packed_tour as tour


class _State:
    def __init__(self, showing: bool) -> None:
        self.showing = showing

    def contains(self, _wanted: object) -> bool:
        return self.showing


class _Node:
    def __init__(self, name: str, role: str, *children: "_Node") -> None:
        self.name = name
        self._role = role
        self._children = children
        self.showing = True

    def __iter__(self):
        return iter(self._children)

    def getRoleName(self) -> str:
        return self._role

    def getState(self) -> _State:
        return _State(self.showing)


class _Atspi:
    STATE_SHOWING = object()


def test_found_matches_a_page_tab_with_an_appended_count_by_prefix() -> None:
    tab = _Node("Saved words (12)", "page tab")
    root = _Node("Polyglotic", "application", tab)

    assert driver.found(_Atspi(), root, ["Saved words"], {"page tab"}, prefix=True) == [
        (tab, True)
    ]
    assert driver.found(_Atspi(), root, ["Saved words"], {"page tab"}) == []


class _Control(_Node):
    def __init__(
        self, name: str, role: str, verbs: list[str], invoke: Callable[[str], None]
    ) -> None:
        super().__init__(name, role)
        self.verbs = verbs
        self.invoke = invoke

    def queryAction(self) -> SimpleNamespace:
        return SimpleNamespace(
            nActions=len(self.verbs),
            getName=self.verbs.__getitem__,
            doAction=lambda index: self.invoke(self.verbs[index]),
        )


def _run(*controls: _Control) -> int:
    app = _Node("Polyglotic", "application", *controls)
    atspi = SimpleNamespace(
        STATE_SHOWING=_Atspi.STATE_SHOWING,
        Registry=SimpleNamespace(getDesktop=lambda _: [app]),
    )
    with (
        patch.dict("os.environ", GITHUB_ACTIONS="true"),
        patch.dict(sys.modules, pyatspi=atspi),
        patch.object(sys, "argv", ["linux_atspi_press.py", *tour.ANKI_EXPORT_STEPS]),
        patch.object(driver, "time", monotonic=count().__next__),
    ):
        return driver.main()


@pytest.mark.parametrize(
    "role", ["check box", "push button", "button", "toggle button"]
)
def test_library_uses_visible_press_before_toggle(
    role: str, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def navigate(verb: str) -> None:
        calls.append(f"Library {verb}")
        export.showing = verb == "Press"

    def open_menu(verb: str) -> None:
        calls.append(f"Export {verb}")
        deck.showing = verb == "ShowMenu"

    words = _Control("Words", "list item", ["Toggle"], calls.append)
    library = _Control("Library", role, ["Toggle", "Press"], navigate)
    export = _Control("Export to Anki…", "button", ["Press", "ShowMenu"], open_menu)
    deck = _Control("Anki deck (.apkg)", "menu item", ["Press"], calls.append)
    export.showing = deck.showing = False

    result = _run(words, library, export, deck)
    assert calls == ["Library Press", "Export ShowMenu", "Press"]
    assert result == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [(r["pressed"], r["role"], r["on_screen"], r["action"]) for r in rows] == [
        ("Library", role, True, "Press"),
        ("Export to Anki…", "button", True, "ShowMenu"),
        ("Anki deck (.apkg)", "menu item", True, "Press"),
    ]


def test_missing_visible_export_fails_without_pressing_hidden_button(
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []
    library = _Control("Library", "check box", ["Press"], calls.append)
    export = _Control(
        "Export to Anki…",
        "push button",
        ["Press"],
        lambda v: calls.append(f"hidden {v}"),
    )
    export.showing = False

    deck = _Control("Anki deck (.apkg)", "menu item", ["Press"], calls.append)
    assert _run(library, export, deck) == 1
    assert calls == ["Press"]
    missing = json.loads(capsys.readouterr().out.splitlines()[1])
    assert missing["wanted"] == "Export to Anki…"
    assert missing["pressed"] is None
    assert missing["optional"] is False


def test_toggle_alone_cannot_navigate_to_library(
    capsys: pytest.CaptureFixture[str],
) -> None:
    calls: list[str] = []
    library = _Control("Library", "check box", ["Toggle"], calls.append)
    assert _run(library) == 1
    assert calls == []
    first = json.loads(capsys.readouterr().out)
    assert first["wanted"] == "Library"
    assert first["pressed"] is None
