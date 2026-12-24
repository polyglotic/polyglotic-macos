"""The sidebar's acceptance states stay in the UI lab gate."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QWidget
from tests.window_sweep import sweep_test_windows
from tools.ui_lab import checks, pages, sidebar
from tools.ui_lab.lab import Lab


@pytest.fixture
def lab(test_profile: Path) -> Iterator[Lab]:
    """Building a state directly bypasses the lab runner's per-state teardown."""
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    state = Lab(app, test_profile)
    yield state
    for close in state.closing:
        close()


@pytest.fixture(autouse=True)
def close_sidebar_windows() -> Iterator[None]:
    yield from sweep_test_windows(
        [], lambda app: app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    )


def test_sidebar_states_cover_the_required_visual_variants() -> None:
    assert {state.name for state in sidebar.STATES} == {
        "ui_next.sidebar_dark",
        "ui_next.sidebar_light",
        "ui_next.sidebar_selected_home",
        "ui_next.sidebar_selected_words",
        "ui_next.sidebar_selected_learning",
        "ui_next.sidebar_selected_account",
        "ui_next.sidebar_selected_settings",
        "ui_next.sidebar_selected_help",
        "ui_next.sidebar_live_strip",
        "ui_next.sidebar_live_two",
        "ui_next.sidebar_largest",
        "ui_next.sidebar_windows_200",
        "ui_next.sidebar_narrow",
    }
    assert all(state.gated for state in sidebar.STATES)


def test_history_lab_sidebar_matches_the_apps_learning_group(lab: Lab) -> None:
    window = pages.window_with(lab, "history", QWidget())

    assert [button.text() for button in window.top_buttons] == ["Home"]
    assert "history" in window.pages and "history" not in window.nav_buttons
    assert not window.foot_buttons


@pytest.mark.parametrize("light", [False, True])
def test_floor_home_has_no_clipped_visible_text(lab: Lab, light: bool) -> None:
    """The real floor wraps a source name instead of cutting its ink."""
    window = sidebar._sidebar(lab, theme="light" if light else None)
    window.resize(*sidebar.minimum_size())
    lab.pump()

    findings = checks.inspect(
        "ui_next.sidebar_narrow", window, lambda shown: shown.grab().toImage()
    ).findings

    assert not [finding for finding in findings if finding.check == "clipped_text"]


@pytest.mark.parametrize("light", [False, True])
def test_settings_preview_visible_text_meets_the_floor(lab: Lab, light: bool) -> None:
    """Settings' real preview never paints type below the 12 px floor."""
    window = sidebar._sidebar(lab, "settings", theme="light" if light else None)

    findings = checks.inspect(
        "ui_next.sidebar_selected_settings",
        window,
        lambda shown: shown.grab().toImage(),
    ).findings

    assert not [finding for finding in findings if finding.check == "small_text"]
