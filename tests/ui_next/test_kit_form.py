"""Tests for declarative form primitives in ui_next.kit.form."""

from PySide6.QtGui import QAction
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from polyglotic_desktop.ui_next.kit.form import Bound, action_view, card, fill, say


def test_bound_caches_unchanged_values_and_supports_force() -> None:
    seen: list[str] = []
    other: list[int] = []
    bound = (
        Bound[tuple[str, int]]()
        .on(lambda state: state[0], seen.append)
        .on(lambda state: state[1], other.append)
    )
    bound.show(("a", 1))
    bound.show(("a", 2))
    bound.show(("a", 2))
    assert seen == ["a"]
    assert other == [1, 2]
    bound.show(("a", 2), force=True)
    assert seen == ["a", "a"]
    assert other == [1, 2, 2]


def test_bound_updates_cache_before_apply_for_reentry_safety() -> None:
    seen: list[int] = []
    bound = Bound[int]()

    def on_change(value: int) -> None:
        seen.append(value)
        if value == 1:
            bound.show(1)

    bound.on(lambda value: value, on_change)
    bound.show(1)
    assert seen == [1]


def test_fill_card_action_view_and_say(qapp: object) -> None:
    del qapp
    host = QWidget()
    inner = QHBoxLayout()
    label = QLabel("hi")
    layout = fill(QVBoxLayout(host), label, None, inner, 1)
    assert layout.count() == 3
    first, second, third = layout.itemAt(0), layout.itemAt(1), layout.itemAt(2)
    assert first is not None and first.widget() is label
    assert second is not None and second.layout() is inner
    assert third is not None and third.spacerItem() is not None

    built = card("Title", QLabel("body"), None, subtitle="Sub")
    assert built.objectName() == "Card"
    assert built.title is not None and built.title.text() == "Title"
    assert built.subtitle is not None and built.subtitle.text() == "Sub"

    action = QAction("Save", host)
    action.setObjectName("test.save")
    triggered: list[bool] = []
    action.triggered.connect(lambda: triggered.append(True))
    button = action_view(action, "primary")
    assert button.objectName() == "test.save"
    assert button.property("kind") == "primary"
    assert button.text() == "Save"
    button.click()
    assert triggered == [True]
    action.setText("Saved")
    action.setEnabled(False)
    action.setVisible(False)
    assert button.text() == "Saved"
    assert not button.isEnabled()
    assert button.isHidden()

    note = QLabel()
    say(note, "Hello")
    assert note.text() == "Hello"
    assert not note.isHidden()
    say(note, "")
    assert note.text() == ""
    assert note.isHidden()
