"""The UI lab photographs word links at rest, not at the start of their
fade: a state is photographed a pump after it's built,
and its links' 0.7 s fade has only just begun then."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QWidget
from tools.ui_lab import __main__ as cli
from tools.ui_lab import lab

from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.captions import Line

STATE = "ui_next.w1_selected"
"""A lab state with links in colour (`WordLinks.COLOURS`)."""


@pytest.fixture
def photographed(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[float]]:
    """Each link's progress as the lab's photograph paints it."""
    if not hasattr(CaptionWindow, "link_fades"):
        pytest.skip("this build's caption window has no link fade (#1479)")
    seen: list[float] = []
    taking = [False]
    real_fades = CaptionWindow.link_fades
    real_photograph = lab.photograph

    def link_fades(
        self: CaptionWindow, line: Line
    ) -> dict[tuple[int, int], float] | None:
        fades = real_fades(self, line)
        if taking[0] and fades:
            seen.extend(fades.values())
        return fades

    def photograph(widget: QWidget, scene: bool) -> QImage:
        taking[0] = True
        try:
            return real_photograph(widget, scene)
        finally:
            taking[0] = False

    monkeypatch.setattr(CaptionWindow, "link_fades", link_fades)
    monkeypatch.setattr(lab, "photograph", photograph)
    yield seen


def test_a_link_state_is_photographed_with_its_links_faded_in(
    tmp_path: Path, photographed: list[float]
) -> None:
    (state,) = [each for each in cli.new_states() if each.name == STATE]
    (result,) = lab.run([state], tmp_path, timed=False)
    assert result.photo is not None
    assert photographed, "the photograph painted no links"
    assert min(photographed) == 1.0
