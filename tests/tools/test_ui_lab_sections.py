"""Settings' switch between its rows and a caption window's readings and
links in the UI lab (polyglotic-hq 381; decision 0306): the details' first
show is timed as its own action, held to a first show's budget, and
`section_switch` - held to a warm switch's 8 ms - times only switches to
a view already shown."""

import itertools
from collections.abc import Callable
from pathlib import Path

import pytest
from tools.ui_lab import lab, pages

from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from tools import busy_pc


@pytest.mark.parametrize(
    "state_name", ["ui_next.w4_settings", "ui_next.w4_settings_links"]
)
@pytest.mark.usefixtures("lab_load")
def test_a_sections_first_show_is_timed_apart_from_its_warm_switches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state_name: str
) -> None:
    timing: list[str] = []  # the action being timed, if any
    switched: list[tuple[str, str, bool]] = []  # (action, section, shown before)
    seen: set[str] = set()
    show_section = SettingsPage.show_section
    time = lab.Lab.time

    def recorded_show(page: SettingsPage, key: str) -> None:
        switched.append((timing[-1] if timing else "", key, key in seen))
        seen.add(key)
        show_section(page, key)

    def recorded_time(
        lab_: lab.Lab,
        action: str,
        do: Callable[[], object],
        repeat: int = 1,
        budget: budgets.Budget | None = None,
    ) -> list[float]:
        timing.append(action)
        try:
            return time(lab_, action, do, repeat, budget)
        finally:
            timing.pop()

    monkeypatch.setattr(SettingsPage, "show_section", recorded_show)
    monkeypatch.setattr(lab.Lab, "time", recorded_time)
    # one try: a slow PC's first try over budget runs the state again, its
    # sections shown already (polyglotic-hq 420: GitHub's Mac, run 43827502097)
    monkeypatch.setattr(busy_pc, "MOST_TRIES", 1)
    state = next(s for s in pages.STATES if s.name == state_name)
    (result,) = lab.run([state], tmp_path)

    first_shows = [
        (key, before) for a, key, before in switched if a == "section_first_show"
    ]
    warm = [(key, before) for a, key, before in switched if a == "section_switch"]
    assert first_shows == [("captions", False)]
    assert warm == [("captions", True)] * 2  # and the rows between (`show_rows`)
    timed = [key for a, key, _ in switched if a]
    assert all(a == b for a, b in itertools.pairwise(timed))  # only the details
    assert result.actions["section_first_show"].budget == budgets.PAGE_SWITCH_COLD
    assert len(result.actions["section_first_show"].samples) == 1
    assert result.actions["section_switch"].budget == budgets.PAGE_SWITCH_WARM
    assert len(result.actions["section_switch"].samples) == 4  # rows, details x2
    if state_name.endswith("_links"):
        assert switched[-1][1] == "captions"  # photographed on the details
