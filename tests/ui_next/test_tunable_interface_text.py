"""Changing a value changes the text that describes it."""

import pytest
from PySide6.QtWidgets import QApplication

from polyglotic_desktop import os_words
from polyglotic_desktop.core.learning.coverage import Coverage
from polyglotic_desktop.core.listening.check import Link, Problem, Status, Step
from polyglotic_desktop.ui_next import (
    heard_card,
    help_page,
)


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


def test_words_shows_each_feature_window(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(heard_card, "RECENT_DAYS", 1)
    assert "words in 1 day," in heard_card.coverage_lines(Coverage())[2]
    assert heard_card.listening_lines(0, 0)[1] == "0 min in the last 1 day"
    assert heard_card.met_lines(5, 2)[1] == "+2 new in the last 1 day"
    card = heard_card.HeardCard()
    try:
        assert card.coverage.title.text() == "COVERAGE, LAST 1 DAY"
    finally:
        card.deleteLater()
    # the known map's week and why lines went with it (1872, DECISIONS #301)
