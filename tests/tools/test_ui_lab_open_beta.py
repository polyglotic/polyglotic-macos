"""The open-beta UI lab states' deterministic setup."""

import threading
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget
from tools.ui_lab import first_run, lab, open_beta

from polyglotic_desktop.ui.open_beta import EmailSignIn


def _close(state_lab: lab.Lab, widget: QWidget) -> None:
    widget.close()
    for close in reversed(state_lab.closing):
        close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    state_lab.pump()


@pytest.mark.parametrize("mainland", [False, True])
def test_sign_in_build_always_focuses_email(test_profile: Path, mainland: bool) -> None:
    """Both photographed states establish their focus on every build."""
    for _ in range(10):
        state_lab = lab.Lab(lab.application(), test_profile)
        dialog = open_beta.sign_in(state_lab, mainland=mainland)
        try:
            assert isinstance(dialog, EmailSignIn)
            assert QApplication.focusWidget() is dialog.email
        finally:
            _close(state_lab, dialog)


def test_sign_in_focus_does_not_depend_on_window_activation(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An offscreen or runner desktop may decline activation requests."""
    monkeypatch.setattr(EmailSignIn, "activateWindow", lambda _dialog: None)
    state_lab = lab.Lab(lab.application(), test_profile)
    dialog = open_beta.sign_in(state_lab, mainland=False)
    try:
        assert isinstance(dialog, EmailSignIn)
        assert QApplication.focusWidget() is dialog.email
    finally:
        _close(state_lab, dialog)


def test_sign_in_focus_is_set_after_queued_activation_focus(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A queued activation side effect cannot steal the captured focus."""
    original_activate = EmailSignIn.activateWindow
    sibling: list[QLineEdit] = []

    def activate_with_queued_focus(dialog: EmailSignIn) -> None:
        original_activate(dialog)
        competing_field = QLineEdit(dialog)
        competing_field.show()
        sibling.append(competing_field)
        QTimer.singleShot(0, competing_field.setFocus)

    monkeypatch.setattr(EmailSignIn, "activateWindow", activate_with_queued_focus)
    state_lab = lab.Lab(lab.application(), test_profile)
    dialog = open_beta.sign_in(state_lab, mainland=False)
    try:
        state_lab.pump()
        assert sibling
        assert QApplication.focusWidget() is dialog.email
    finally:
        _close(state_lab, dialog)


def test_sign_in_focus_is_recovered_after_a_sibling_steals_it(
    test_profile: Path,
) -> None:
    state_lab = lab.Lab(lab.application(), test_profile)
    dialog = open_beta.sign_in(state_lab, mainland=False)
    sibling = QLineEdit(dialog)
    sibling.show()
    sibling.setFocus()
    state_lab.pump()
    assert QApplication.focusWidget() is sibling

    first_run._focus(state_lab, dialog, dialog.email)

    try:
        assert QApplication.focusWidget() is dialog.email
    finally:
        _close(state_lab, dialog)


def test_sign_in_focus_failure_is_a_named_lab_finding(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state_lab = lab.Lab(lab.application(), test_profile)
    dialog = open_beta.sign_in(state_lab, mainland=False)
    thief = QLineEdit(dialog)
    thief.show()
    thief.setFocus()
    state_lab.pump()
    monkeypatch.setattr(QLineEdit, "setFocus", lambda *_args: None)
    monkeypatch.setattr(first_run, "FOCUS_WAIT_MS", 0)

    try:
        with pytest.raises(
            first_run.LabFocusFinding,
            match="email_sign_in.email focus did not land before the lab capture",
        ):
            first_run._focus(state_lab, dialog, dialog.email)
    finally:
        _close(state_lab, dialog)


def test_sign_in_focus_holds_with_leftover_windows_in_the_process(
    test_profile: Path,
) -> None:
    leftovers = [QLineEdit() for _ in range(20)]
    for leftover in leftovers:
        leftover.show()
    last = leftovers[-1]
    last.activateWindow()
    last.setFocus()
    app = lab.application()

    def runner_gives_activation_back(window: object) -> None:
        # A runner's desktop raises the last-activated leftover again,
        # after the lab's dialog asked for activation.
        if window is not None and window is not last.windowHandle():
            QTimer.singleShot(0, last.activateWindow)

    app.focusWindowChanged.connect(runner_gives_activation_back)
    try:
        for build in range(50):
            state_lab = lab.Lab(lab.application(), test_profile)
            dialog = open_beta.sign_in(state_lab, mainland=build % 2 == 1)
            try:
                assert isinstance(dialog, EmailSignIn)
                assert dialog.focusWidget() is dialog.email
            finally:
                _close(state_lab, dialog)
    finally:
        app.focusWindowChanged.disconnect(runner_gives_activation_back)
        for leftover in leftovers:
            leftover.close()
            leftover.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _region_read_held_by(
    gate: threading.Event, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The sign-in's region read answers only once `gate` is set, as a slow
    runner's worker thread does; the dialog keeps its fields disabled until
    then."""
    region = open_beta.Region

    def held(country: str) -> open_beta.Region:
        gate.wait(timeout=10)
        return region(country)

    monkeypatch.setattr(open_beta, "Region", held)


def _email_sign_ins() -> list[QWidget]:
    return [
        widget
        for widget in QApplication.topLevelWidgets()
        if type(widget).__name__ == "EmailSignIn"
    ]


def test_sign_in_focus_lands_after_a_slow_region_read(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The region's answer comes after the lab first sets the email focus,
    which the still-disabled field dropped; the lab sets it again."""
    gate = threading.Event()
    _region_read_held_by(gate, monkeypatch)
    QTimer.singleShot(200, gate.set)
    state_lab = lab.Lab(lab.application(), test_profile)
    dialog = open_beta.sign_in(state_lab, mainland=False)
    try:
        assert gate.is_set()
        assert dialog.focusWidget() is dialog.email
        assert QApplication.focusWidget() is dialog.email
    finally:
        _close(state_lab, dialog)


def test_each_sign_in_build_leaves_no_dialog_behind(
    test_profile: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Builds across both modes, some missing their focus as on a runner too
    slow for the lab's wait, each closed as the lab closes a state: no earlier
    build's dialog is left to win activation from the next."""
    gate = threading.Event()
    _region_read_held_by(gate, monkeypatch)
    try:
        for build in range(20):
            missed = build % 4 >= 2
            monkeypatch.setattr(first_run, "FOCUS_WAIT_MS", 0 if missed else 500)
            if missed:
                gate.clear()
            else:
                gate.set()
            state_lab = lab.Lab(lab.application(), test_profile)
            current: list[QWidget] = []
            if missed:
                with pytest.raises(first_run.LabFocusFinding):
                    open_beta.sign_in(state_lab, mainland=build % 2 == 1)
            else:
                current.append(open_beta.sign_in(state_lab, mainland=build % 2 == 1))
            shown = [widget for widget in _email_sign_ins() if widget.isVisible()]
            assert shown == current, f"build {build}"
            gate.set()
            for close in state_lab.closing:
                close()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            state_lab.pump()
    finally:
        gate.set()
    assert _email_sign_ins() == []
