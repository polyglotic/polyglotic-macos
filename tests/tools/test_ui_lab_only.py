from PySide6.QtWidgets import QLabel, QWidget
from tools.ui_lab import __main__ as cli
from tools.ui_lab import lab


def unused_state(lab_: lab.Lab) -> QWidget:
    return QLabel("never built: chosen() only reads names")


def test_only_accepts_the_documented_unprefixed_state_name() -> None:
    states = [
        lab.State("ui_next.w3_sentence_saved", unused_state, gated=True),
        lab.State("ui_next.w3_hover", unused_state, gated=True),
    ]

    assert [state.name for state in cli.chosen(states, ["w3_sentence_saved"])] == [
        "ui_next.w3_sentence_saved"
    ]
