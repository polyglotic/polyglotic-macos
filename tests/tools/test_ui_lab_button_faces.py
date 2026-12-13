"""Regression checks for buttons in the Preview 17 UI lab scenes."""

from pathlib import Path

import pytest
from tools.ui_lab import lab
from tools.ui_lab.__main__ import visual_states


@pytest.mark.parametrize(
    "name",
    (
        "w4_picker_full",
        "w4_paused",
        "w4_words_full",
        "w4_words_sentences",
        "w4_learning_both_open",
        "w4_history",
        "w4_settings",
        "w4_settings_links",
        "w4_settings_hotkeys",
        "w4_settings_hotkeys_conflict",
        "w4_settings_language_restart",
        "w4_account_signed_out",
        "w1_hovered",
        "w1_settings_popover",
        "w1_bar_overflow",
        "w1j_hovered",
        "w2_1000",
        "w1_end_kept",
        "sidebar_live_strip",
        "sidebar_live_two",
        "w4_together",
        "crash_offer",
    ),
)
def test_preview_text_buttons_have_visible_faces(name: str, tmp_path: Path) -> None:
    by_name = {state.name: state for state in visual_states()}
    state = by_name[f"ui_next.{name}"]

    (result,) = lab.run([state], tmp_path, timed=False)

    assert [
        (finding.check, finding.where)
        for finding in result.failed_checks()
        if finding.check in {"unshaped_button", "contrast"}
    ] == []


def test_settings_explanation_is_readable_at_small_text_size(tmp_path: Path) -> None:
    state = next(
        state
        for state in visual_states()
        if state.name == "ui_next.text_smaller_w4_settings_app"
    )
    (result,) = lab.run([state], tmp_path, timed=False)

    assert [
        (finding.check, finding.where)
        for finding in result.failed_checks()
        if finding.check in {"contrast", "small_text"}
    ] == []


def test_caption_rest_reading_line_meets_small_text_floor(tmp_path: Path) -> None:
    """2977: default 21 px captions with reading lines keep readings at least 12 px."""
    state = next(state for state in visual_states() if state.name == "ui_next.w1_rest")
    (result,) = lab.run([state], tmp_path, timed=False)

    assert [
        (finding.check, finding.where)
        for finding in result.failed_checks()
        if finding.check == "small_text"
    ] == []
