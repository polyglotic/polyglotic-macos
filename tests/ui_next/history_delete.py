"""Drive History's real confirmation dialog from its nested Qt event loop."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

if TYPE_CHECKING:
    from polyglotic_desktop.ui_next.history_page import HistoryPage


def confirm_delete(prompts: list[str] | None = None) -> None:
    def accept() -> None:
        dialog = QApplication.activeModalWidget()
        if isinstance(dialog, QMessageBox):
            if prompts is not None:
                prompts.append(dialog.text())
            delete = next(
                (
                    btn
                    for btn in dialog.buttons()
                    if dialog.buttonRole(btn) == QMessageBox.ButtonRole.DestructiveRole
                ),
                None,
            )
            assert delete is not None
            delete.click()

    QTimer.singleShot(0, accept)


def delete_row(page: HistoryPage, session: str) -> None:
    for index in range(page.list.count()):
        if page.list.item(index).data(Qt.ItemDataRole.UserRole) == session:
            page.list.setCurrentRow(index)
            break
    assert page.tile_actions.delete_button.isVisible()
    confirm_delete()
    QTest.mouseClick(page.tile_actions.delete_button, Qt.MouseButton.LeftButton)
