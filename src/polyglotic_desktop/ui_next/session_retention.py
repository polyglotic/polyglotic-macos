"""Home and Settings controls for the local session-retention policy."""

from collections.abc import Callable, Mapping
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMenu, QToolButton, QVBoxLayout, QWidget

from polyglotic_desktop.core.history import KeepFor
from polyglotic_desktop.ui_next.kit.controls import Flow, label


def _tr(text: str) -> str:
    return QApplication.translate("SessionRetention", text)


class LiveKeepButton(QToolButton):
    """The choice for the source currently shown in a reused Home row."""

    def __init__(
        self,
        choice: Callable[[str], KeepFor | None],
        keep: Callable[[str], None],
        discard: Callable[[str], None],
        undo: Callable[[str], None],
        can_undo: Callable[[str], bool],
        never: Callable[[str], None],
        can_never: Callable[[str], bool],
    ) -> None:
        super().__init__()
        self.setObjectName("picker.keep_session")
        self.setProperty("chip", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._choice = choice
        self._keep = keep
        self._discard = discard
        self._undo = undo
        self._can_undo = can_undo
        self._never = never
        self._can_never = can_never
        self._key = ""
        self._title = ""
        self._menu = QMenu(self)
        self.setMenu(self._menu)
        self._menu.aboutToShow.connect(self._actions)
        self.clicked.connect(self._undo_clicked)

    def show_source(self, key: str, title: str) -> None:
        self._key, self._title = key, title
        choice = self._choice(key)
        if choice is None:
            self.hide()
            return
        words = {
            KeepFor.FOREVER: _tr("Kept"),
            KeepFor.ASK: _tr("Ask before quitting"),
            KeepFor.NEVER: _tr("Not kept"),
        }
        pending = self._can_undo(key)
        self.setPopupMode(
            QToolButton.ToolButtonPopupMode.DelayedPopup
            if pending
            else QToolButton.ToolButtonPopupMode.InstantPopup
        )
        self.setText(f"{words[choice]} · {_tr('Undo')}" if pending else words[choice])
        self.setEnabled(choice is not KeepFor.NEVER or pending or self._can_never(key))
        self.show()

    def _undo_clicked(self) -> None:
        if self._can_undo(self._key):
            self._undo(self._key)

    def _actions(self) -> None:
        self._menu.clear()
        key = self._key
        choice = self._choice(key)
        if choice is KeepFor.ASK:
            self._menu.addAction(
                _tr("Keep it until I delete it"), lambda: self._keep(key)
            )
        if choice in (KeepFor.FOREVER, KeepFor.ASK):
            self._menu.addAction(
                _tr("Don't keep this session"), lambda: self._discard(key)
            )
        if self._can_never(key):
            self._menu.addAction(
                _tr("Never keep sessions from {app}").format(app=self._title),
                lambda: self._never(key),
            )


class NeverKeepEditor(QWidget):
    """An editor for the same local exclusions Home can add to."""

    def __init__(
        self,
        excluded: Callable[[], tuple[str, ...]],
        recent: Callable[[], Mapping[str, str]],
        change: Callable[[str, bool], None],
    ) -> None:
        super().__init__()
        self.setObjectName("settings.never_keep")
        self._excluded = excluded
        self._recent = recent
        self._change = change
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        title = _tr("Never keep sessions from")
        column.addWidget(label(title, "CardTitle", wrap=True))
        column.addWidget(
            label(_tr("These apps are still captioned."), "Faint", wrap=True)
        )
        self._chips = Flow()
        column.addLayout(self._chips)
        self.add_app = QToolButton()
        self.add_app.setObjectName("settings.never_keep.add")
        self.add_app.setText(_tr("Add an app"))
        self.add_app.setAccessibleDescription(title)
        self.add_app.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_app.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._menu = QMenu(self.add_app)
        self.add_app.setMenu(self._menu)
        self._menu.aboutToShow.connect(self._choices)
        column.addWidget(self.add_app, 0, Qt.AlignmentFlag.AlignLeft)
        self.refresh()

    def _choices(self) -> None:
        self._menu.clear()
        excluded = frozenset(self._excluded())
        for name, title in self._recent().items():
            if name not in excluded:
                self._menu.addAction(title, partial(self._change, name, True))
        if not self._menu.actions():
            self._menu.addAction(_tr("No recent apps")).setEnabled(False)

    def refresh(self) -> None:
        recent = self._recent()
        focus = False
        while self._chips.count():
            item = self._chips.takeAt(0)
            if item is not None and (chip := item.widget()) is not None:
                focus = focus or chip.hasFocus()
                chip.hide()
                chip.deleteLater()
        for name in self._excluded():
            title = recent.get(name, name)
            chip = QToolButton()
            chip.setProperty("chip", True)
            chip.setText(f"{title} ×")
            chip.setObjectName("settings.never_keep.remove")
            chip.setAccessibleName(
                _tr("Keep sessions from {app} again").format(app=title)
            )
            chip.setCursor(Qt.CursorShape.PointingHandCursor)

            def remove(_checked: bool = False, key: str = name) -> None:
                self._change(key, False)

            chip.clicked.connect(remove)
            self._chips.addWidget(chip)
        if focus:
            self.add_app.setFocus()
