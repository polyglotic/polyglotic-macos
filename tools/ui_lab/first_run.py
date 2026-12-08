"""The first run's screens - Your data (the consent screen), the level and
the code - as `main.first_run` shows them: today's dialogs, each in the
window theme's stylesheet (polyglotic-hq 425: the consent screen's check
boxes, drawn for Windows' mode, were unseen on a window in the other).
Your data in each theme, light and dark, a choice ticked; a tester's, its
two choices on for good; the level and the code in Margin, light and dark.

Not timed: shown once, at the first run."""

import time
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QWidget

from polyglotic_desktop.main import window_theme
from polyglotic_desktop.ui import interface_language, theme
from polyglotic_desktop.ui.sign_in import SignInDialog
from polyglotic_desktop.ui_next import style
from polyglotic_desktop.ui_next.consent import ConsentDialog
from polyglotic_desktop.ui_next.language_picker import LanguagePicker
from polyglotic_desktop.ui_next.level_picker import LevelPicker
from polyglotic_desktop.ui_next.views import known_words
from tools.ui_lab.lab import Lab, State

SIZE = (560, 820)
"""Your data's room. The lab's screen leaves it 760 px of height: in Margin
and Glaze, their heading faces loaded, the text scrolls there (437), as it
does on a screen that short; Signal's fits."""

FOCUS_WAIT_MS = 500
"""Tunable (milliseconds, 0..500): how long the lab allows runner window
activation to deliver an expected golden focus before refusing capture."""


class LabFocusFinding(RuntimeError):
    """A state could not establish the focus shown in its golden."""


def _holds(dialog: QWidget, focus: QWidget) -> bool:
    """`focus` holds the dialog's own focus - what its golden draws. The
    app-wide focus counts only while the dialog is the active window: a
    window another test left in the process can win activation on a runner
    desktop, and the dialog's focus field is drawn the same (1722 item 2)."""
    if dialog.focusWidget() is not focus:
        return False
    return not dialog.isActiveWindow() or QApplication.focusWidget() is focus


def _focus(lab: Lab, dialog: QWidget, focus: QWidget) -> None:
    dialog.activateWindow()
    # Activation is queued on offscreen and runner desktops.  Let that request
    # (and any focus it causes) settle before choosing the golden's final focus.
    lab.pump()
    focus.setFocus(Qt.FocusReason.OtherFocusReason)
    deadline = time.monotonic() + FOCUS_WAIT_MS / 1_000
    while not _holds(dialog, focus) and time.monotonic() < deadline:
        lab.pump()
        if dialog.focusWidget() is not focus:
            # A dialog still settling can drop the focus set above: the email
            # sign-in disables its fields while it reads the region on a
            # worker thread, and a slow runner answers after that setFocus.
            focus.setFocus(Qt.FocusReason.OtherFocusReason)
    if not _holds(dialog, focus):
        raise LabFocusFinding(
            f"{focus.objectName() or type(focus).__name__} focus did not land "
            "before the lab capture"
        )


def _shown[Widget: QWidget](
    lab: Lab,
    dialog: Widget,
    name: str,
    mode: str,
    *,
    focus: QWidget | None = None,
) -> Widget:
    """`dialog` in theme `name`'s `mode`, as the first run styles it - its
    heading face loaded, as `main.first_run` has it (`theme.apply`), not
    only if a state before happened to load it (polyglotic-hq 437: train
    10's first-run titles came out in Margin's Literata, the goldens' in
    the fallback sans); the theme back to the lab's (Margin, dark) once
    photographed."""
    theme.apply(mode, name)
    dialog.setStyleSheet(style.stylesheet(window_theme()))
    dialog.show()
    lab.pump()
    if focus is not None:
        try:
            _focus(lab, dialog, focus)
        except LabFocusFinding:
            # Nothing gets this dialog back to close it: left up, it would
            # win activation from the next build's (1860).
            _close(dialog)
            theme.use("dark", theme.DEFAULT_THEME)
            raise
    lab.closing.append(lambda: _close(dialog))
    lab.closing.append(lambda: theme.use("dark", theme.DEFAULT_THEME))
    return dialog


def _close(dialog: QWidget) -> None:
    """`dialog` closed and handed to the next `DeferredDelete`, which the lab
    processes before its next state, so no earlier build's dialog is left.
    Hidden as well: the email sign-in refuses `close` while its region read
    is still out."""
    dialog.close()
    dialog.hide()
    dialog.deleteLater()


def consent(name: str, mode: str) -> Callable[[Lab], QWidget]:
    def run(lab: Lab) -> QWidget:
        dialog = ConsentDialog(history_enabled=True)
        dialog.usage.setChecked(True)  # one ticked, two not
        dialog.resize(*SIZE)
        return _shown(lab, dialog, name, mode)

    return run


def tester(lab: Lab) -> QWidget:
    """A tester's: usage statistics and crash reports on, and staying on."""
    dialog = ConsentDialog(tester=True, history_enabled=True)
    dialog.resize(*SIZE)
    return _shown(lab, dialog, "margin", "dark")


def level(mode: str) -> Callable[[Lab], QWidget]:
    def run(lab: Lab) -> QWidget:
        picker = LevelPicker(
            "Chinese", known_words.choices("zh"), known_words.not_sure("zh"), 2
        )
        return _shown(lab, picker, "margin", mode)

    return run


def language(mode: str) -> Callable[[Lab], QWidget]:
    def run(lab: Lab) -> QWidget:
        picker = LanguagePicker(interface_language.picker(), "de")
        return _shown(lab, picker, "margin", mode, focus=picker.languages)

    return run


def code(mode: str) -> Callable[[Lab], QWidget]:
    def run(lab: Lab) -> QWidget:
        dialog = SignInDialog(lambda typed: None)
        return _shown(lab, dialog, "margin", mode, focus=dialog.code)

    return run


STATES = [
    *(
        State(f"ui_next.first_run_language_{mode}", language(mode), gated=True)
        for mode in ("light", "dark")
    ),
    *(
        State(
            f"ui_next.first_run_consent_{name}_{mode}", consent(name, mode), gated=True
        )
        for name in (theme.DEFAULT_THEME,)  # Margin only (decision 0306)
        for mode in ("light", "dark")
    ),
    State("ui_next.first_run_consent_tester", tester, gated=True),
    *(
        State(f"ui_next.first_run_level_{mode}", level(mode), gated=True)
        for mode in ("light", "dark")
    ),
    *(
        State(f"ui_next.first_run_code_{mode}", code(mode), gated=True)
        for mode in ("light", "dark")
    ),
]
