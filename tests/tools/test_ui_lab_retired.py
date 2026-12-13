"""PARITY row 73 (polyglotic-hq 1032; 2896): the seven lab states the
Languages redesign retired, each re-shot where it lives now or removed with
its reason - none dropped silently (`tools.ui_lab.retired`)."""

import pytest
from tools.ui_lab import __main__ as cli
from tools.ui_lab import goldens, retired

ROW_73 = {
    "ui_next.w4_learning_window_custom",
    "ui_next.w4_learning_window_unlimited",
    "ui_next.w4_learning_unsaved",
    "ui_next.w4_learning_both_open",
    "ui_next.w4_learning_set_aside",
    "ui_next.w4_help_learning_set_aside",
    "ui_next.w3_learning_action",
}
"""PARITY.md row 73's states, as it names them (2026-11-27)."""


@pytest.mark.row(73)
def test_row73_each_retired_languages_state_is_pictured_or_removed_with_why() -> None:
    assert set(retired.LANGUAGES) == ROW_73
    states = {state.name for state in cli.visual_states()}
    stored = {path.stem for path in goldens.GOLDENS.glob("*.png")}
    for old, where in retired.LANGUAGES.items():
        assert where.why.strip(), f"{old}: no reason"
        if where.now:
            assert where.now in states, f"{old}: {where.now} isn't a lab state"
            assert where.now in stored, f"{old}: {where.now} has no golden"
        else:
            assert old not in states, f"{old} is still a state: say where it is"
            assert old not in stored, f"{old} still has a golden"
            assert where.why.startswith("removed"), old
