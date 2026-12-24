"""Changing a value changes the text that describes it."""

import pytest
from PySide6.QtWidgets import QApplication

from polyglotic_desktop import os_words
from polyglotic_desktop.core.listening.check import Link, Problem, Status, Step
from polyglotic_desktop.ui_next import help_page


@pytest.mark.parametrize("is_mac", [False, True])
def test_help_shows_the_live_limits(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch, is_mac: bool
) -> None:
    monkeypatch.setattr(os_words, "on_a_mac", lambda: is_mac)
    monkeypatch.setattr(help_page, "SOUND_WINDOW", 1)
    monkeypatch.setattr(help_page, "LIMIT", 8)
    assert help_page.words(Link(Step.SOUND, Status.OK, source="Film"), False)[0] == (
        "Sound from Film in the last 1 second"
    )
    assert help_page.words(Link(Step.SOUND, Status.WAITING), False)[0] == (
        "Sound from it in the last 1 second"
    )
    for reason in (Problem.APP_QUIET, Problem.SYSTEM_QUIET, Problem.MIC_QUIET):
        title, _ = help_page.problem(reason, "Film")
        assert title.endswith("1 second")
    assert "up to 8" in help_page.problem(Problem.NOTHING_TICKED, "")[1]
