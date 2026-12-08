"""Transcript choice menus, made only when the learner opens one."""

from collections.abc import Callable

from PySide6.QtCore import QCoreApplication
from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMenu, QToolButton

from polyglotic_desktop.ui_next.languages import language_name, target_languages
from polyglotic_desktop.ui_next.views.caption_window import ORIGINAL_ONLY


def _tr(text: str) -> str:
    return QCoreApplication.translate("TranscriptWindow", text)


def build_language_menu(
    button: QToolButton,
    chosen: Callable[[str], None],
    selected: str = ORIGINAL_ONLY,
) -> dict[str, QAction]:
    """Attach the transcript's exclusive language menu to `button`."""
    choices: list[tuple[str, str]] = [
        (ORIGINAL_ONLY, _tr("Original only (no translation)"))
    ]
    choices += [(str(code), language_name(str(code))) for code in target_languages()]
    menu = QMenu(button)
    group = QActionGroup(menu)
    actions: dict[str, QAction] = {}
    for key, name in choices:
        action = menu.addAction(name)
        action.setCheckable(True)
        group.addAction(action)
        action.triggered.connect(lambda _=False, value=key: chosen(value))
        actions[key] = action
    current = actions.get(selected)
    if current is not None:
        current.setChecked(True)
    button.setMenu(menu)
    return actions
