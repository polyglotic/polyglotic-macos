"""Where a search result or a Change lands in Settings: its row lit in the
theme's marker for a moment, then let go (2890; PARITY row 64, the mock's
`.srow.flash`), and Settings' search and a result opened in time."""

from collections.abc import Iterator
from functools import partial

import pytest
import shiboken6
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction, QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QWidget
from tests.budget_judge import Sampled, sampled, within

from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui_next import settings_page, style
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView

SEARCH = Budget("settings_first_search", 30.0, "Settings' first search: results")
"""The brief's "search 30 ms" (2890), from a page never searched."""
RESULT_OPENED = Budget(
    "settings_result_opened", 30.0, "A Settings result opened: landed and lit"
)
"""Within search's 30 ms: Enter on a result opens its group, lands, lights."""

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


def new_page() -> SettingsPage:
    page = SettingsPage([("de", "Deutsch")], look=LookView(CaptionLook()))
    page.resize(900, 700)
    MADE.append(page)
    return page


def in_window(qapp: QApplication, page: SettingsPage) -> SettingsPage:
    """`page` as `main` holds it, so the window's stylesheet dresses it."""
    window = MainWindow(QAction("Quit"))
    MADE.append(window)
    window.add_page("home", "Home", QWidget())
    window.add_page("settings", "Settings", page, "foot")
    window.resize(1100, 740)
    window.show()
    window.go_to("settings")
    qapp.processEvents()
    return page


def field_of(page: SettingsPage) -> QLineEdit:
    field = page.findChild(QLineEdit, "settings.search")
    assert field is not None
    return field


def lit(row: QWidget) -> bool:
    return bool(row.property("lit"))


def background(row: QWidget) -> QColor:
    """The row's colour at its right, middle: inside its border, outside
    its control (which ends `INSET` in)."""
    window = row.window()
    point = row.mapTo(window, QPoint(row.width() - 5, row.height() // 2))
    picture = window.grab().toImage()
    scale = picture.devicePixelRatio()
    return picture.pixelColor(round(point.x() * scale), round(point.y() * scale))


@pytest.mark.row(64)
def test_a_search_result_lights_the_row_it_lands_on_then_lets_it_go(
    qapp: QApplication,
) -> None:
    page = in_window(qapp, new_page())
    row = page.rows["keep_sessions"]
    assert not lit(row)
    field = field_of(page)
    field.setFocus()
    QTest.keyClicks(field, "keep sessions")
    QTest.keyClick(field, Qt.Key.Key_Return)
    qapp.processEvents()
    assert page.keep_for.isVisible()
    assert lit(row)
    marker = QColor(style.current()["MARKER"])
    flashed = background(row)
    timer = page._unlight
    assert timer.isActive()
    assert timer.interval() == round(settings_page.ARRIVED_LIT_SEC.value * 1000)
    timer.timeout.emit()
    assert not lit(row)
    settled = background(row)
    assert flashed != settled
    for channel in (QColor.red, QColor.green, QColor.blue):
        expected = 0.75 * channel(settled) + 0.25 * channel(marker)
        assert channel(flashed) == pytest.approx(expected, abs=1)


@pytest.mark.row(64)
def test_a_change_route_lights_its_row_and_unlights_the_last(
    qapp: QApplication,
) -> None:
    """`show_section` is every Change's way in (`main.open_caption_settings`):
    a control in a row lights its row; the next landing unlights it."""
    page = in_window(qapp, new_page())
    page.show_section("keep_sessions")
    keep = page.rows["keep_sessions"]
    assert lit(keep)
    page.show_section("app_language")
    assert not lit(keep) and lit(page.rows["app_language"])
    page.show_section("start_at_sign_in")
    assert not lit(page.rows["app_language"])
    details = page.findChild(QWidget, "settings.app_details")
    assert details is not None and lit(details)


@pytest.mark.row(64)
def test_a_landing_while_hidden_lights_when_shown(qapp: QApplication) -> None:
    page = new_page()
    page.show_section("keep_sessions")
    assert not lit(page.rows["keep_sessions"])
    page.show()
    qapp.processEvents()
    assert lit(page.rows["keep_sessions"])


@pytest.mark.row(60)
@pytest.mark.timing
def test_first_search_within_30_ms(qapp: QApplication) -> None:
    def take() -> Sampled:
        fields: list[QLineEdit] = []
        for _ in range(5):
            page = new_page()
            page.show()
            fields.append(field_of(page))
        qapp.processEvents()
        return sampled(
            qapp, [partial(f.setText, "keep sessions") for f in fields], warm=False
        )

    within(SEARCH, take)


@pytest.mark.row(64)
@pytest.mark.timing
def test_a_result_opened_within_30_ms(qapp: QApplication) -> None:
    def take() -> Sampled:
        fields: list[QLineEdit] = []
        for _ in range(5):
            page = new_page()
            page.show()
            field = field_of(page)
            field.setText("keep sessions")
            fields.append(field)
        qapp.processEvents()
        return sampled(
            qapp,
            [partial(QTest.keyClick, f, Qt.Key.Key_Return) for f in fields],
            warm=False,
        )

    within(RESULT_OPENED, take)
