"""Learning choices on the real caption band and transcript strip."""

from PySide6.QtCore import Qt
from PySide6.QtTest import QSignalSpy, QTest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import MemorySettingsStore
from tests.ui_next.test_settings_wiring import APP, _running
from tests.ui_next.test_window_view_modes import _open, _view

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.ui_next.caption.view_menu import ViewingModePopover
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.side_panel import SidePanel

_MODES = [
    "Follow Settings",
    "Plain",
    "All word links",
    "Word links",
    "Unknown words",
    "Subtle",
]


def _popover(
    viewer: CaptionWindow | SidePanel,
    current: str,
    *,
    dim: bool | None = None,
    dim_enabled: bool = False,
    arrows: bool | None = None,
    arrows_enabled: bool = False,
) -> ViewingModePopover:
    button = viewer.local_view.button
    if isinstance(viewer, CaptionWindow):
        viewer.show_band(True)
        title = "Caption view"
        keyboard = True
    else:
        title = "Transcript view"
        keyboard = False
    assert button.isVisible() and button.isEnabled()
    assert button.focusPolicy() == Qt.FocusPolicy.StrongFocus
    assert button.accessibleName() == f"{title} · {current}"
    if keyboard:
        QTest.keyClick(button, Qt.Key.Key_Return)
    else:
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    popup = QApplication.activePopupWidget()
    assert isinstance(popup, ViewingModePopover)
    rows = {row.text: row for row in popup.mode_buttons.values()}
    assert list(rows) == _MODES
    assert [label for label, row in rows.items() if row.isChecked()] == [current]
    if dim is not None:
        assert popup.dim_check.isVisible()
        assert popup.dim_check.isChecked() is dim
        assert popup.dim_check.isEnabled() is dim_enabled
    if arrows is not None:
        assert popup.arrows_check.isVisible()
        assert popup.arrows_check.isChecked() is arrows
        assert popup.arrows_check.isEnabled() is arrows_enabled
    return popup


def _pick(popup: ViewingModePopover, label: str) -> None:
    row = next(r for r in popup.mode_buttons.values() if r.text == label)
    row.clicked.emit()
    QApplication.processEvents()
    assert not popup.isVisible()


def test_learning_modes_and_toggles_are_per_viewer() -> None:
    store = MemorySettingsStore({"word_links": WordLinks.OFF.value})
    with _running(store) as built:
        caption = built.windows.windows[APP]
        panel = _open(built, caption)
        caption_spy = QSignalSpy(caption.local_view.changed)
        panel_spy = QSignalSpy(panel.local_view.changed)

        popup = _popover(caption, "Follow Settings")
        _pick(popup, "Unknown words")
        assert caption_spy.count() == 1
        assert panel_spy.count() == 0

        # Contextual checkboxes stay open when toggled inside the popover.
        popup = _popover(
            caption,
            "Unknown words",
            dim=False,
            dim_enabled=True,
            arrows=False,
            arrows_enabled=True,
        )
        popup.arrows_check.click()
        QApplication.processEvents()
        assert popup.isVisible()
        assert caption_spy.count() == 2
        assert popup.arrows_check.isChecked() is True
        popup.dim_check.click()
        QApplication.processEvents()
        assert popup.isVisible()
        assert caption_spy.count() == 3
        assert popup.dim_check.isChecked() is True
        QTest.keyClick(popup, Qt.Key.Key_Escape)
        QApplication.processEvents()

        popup = _popover(panel, "Follow Settings")
        _pick(popup, "Word links")
        assert panel_spy.count() == 1
        popup = _popover(
            panel,
            "Word links",
            dim=False,
            dim_enabled=True,
            arrows=True,
            arrows_enabled=False,
        )
        popup.dim_check.click()
        QApplication.processEvents()
        assert popup.isVisible()
        assert panel_spy.count() == 2
        _pick(popup, "Subtle")
        popup = _popover(
            panel,
            "Subtle",
            dim=True,
            dim_enabled=False,
            arrows=False,
            arrows_enabled=False,
        )
        QTest.keyClick(popup, Qt.Key.Key_Escape)
        QApplication.processEvents()

        # Caption kept its own Unknown words + arrows + dim choices.
        popup = _popover(
            caption,
            "Unknown words",
            dim=True,
            dim_enabled=True,
            arrows=True,
            arrows_enabled=True,
        )
        QTest.keyClick(popup, Qt.Key.Key_Escape)
        QApplication.processEvents()


def test_withdrawing_learning_reverts_to_plain_and_hides_learning_rows() -> None:
    store = MemorySettingsStore({"word_links": WordLinks.OFF.value})
    with _running(store) as built:
        caption = built.windows.windows[APP]
        _open(built, caption)
        popup = _popover(caption, "Follow Settings")
        _pick(popup, "Unknown words")

        spy = QSignalSpy(caption.local_view.changed)
        caption.local_view.set_learning_available(False)
        assert spy.count() == 1
        _view(caption, "Plain", learning=False)

        # Re-granting restores Learning choices cleanly.
        caption.local_view.set_learning_available(True)
        popup = _popover(caption, "Plain")
        QTest.keyClick(popup, Qt.Key.Key_Escape)
        QApplication.processEvents()
        assert spy.count() == 1
