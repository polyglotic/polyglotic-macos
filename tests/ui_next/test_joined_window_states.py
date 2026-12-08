"""Row 96: the joined window's everyday states, as today, through what the
learner does - the mouse over a column, a click on the window's and a
column's settings buttons, Separate in the window's popover - and what
they then see (crosswalk row 96: "The joined window's other states: As
today."). The lab's states are `tools/ui_lab/joined_window.py`'s `w1j_*`."""

from collections.abc import Callable, Iterator
from itertools import pairwise

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import SEPARATE, finished_updates

from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.ui.recorded_captions import APP, MIC
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.joined_window import JoinedWindow
from polyglotic_desktop.ui_next.settings_popover import COLUMN_ROWS, WINDOW_ROWS
from polyglotic_desktop.ui_next.views.placement import Rect

AREA = Rect(0, 0, 1920, 1040)
SECOND_APP = SourceId("app-2")
THIRD_APP = SourceId("app-3")
THREE = [("a", APP), ("b", SECOND_APP), ("c", THIRD_APP)]
WAIT_MS = 2000


def areas() -> list[Rect]:
    return [AREA]


class Store:
    """The settings port, in memory."""

    def __init__(self, values: dict[str, object] | None = None) -> None:
        self.values = dict(values or {})

    def load(self) -> dict[str, object]:
        return dict(self.values)

    def save(self, values: object) -> None:
        assert isinstance(values, dict)
        self.values = dict(values)


@pytest.fixture
def windows(qapp: QApplication) -> Iterator[CaptionWindows]:
    """Three apps' windows, joined - the shape of `test_joined_window`'s."""
    found = CaptionWindows(Store({"targets": ["en"]}), MIC, areas)
    found.stored.joined = SEPARATE  # on their own first: then joined here
    found.set_labels(
        {
            APP: SourceLabel("Discord", "#4dd0e1"),
            SECOND_APP: SourceLabel("Video Player", "#a5d66f"),
            THIRD_APP: SourceLabel("Web Browser", "#f5a97f"),
        },
        "You",
    )
    found.set_captioned(THREE)
    for source in (APP, SECOND_APP):
        for update in finished_updates(30, source):
            found.apply(update)
    found.join()
    window = joined(found)
    assert QTest.qWaitForWindowExposed(window)
    qapp.processEvents()
    yield found
    found.close()


def joined(windows: CaptionWindows) -> JoinedWindow:
    assert windows.joined_window is not None
    return windows.joined_window


def hover(column: CaptionWindow) -> None:
    """The mouse moved over the middle of `column` (offscreen, the move
    alone brings the strips: a column's move over it not hovered is its
    window's arrival, polyglotic-hq 272)."""
    QTest.mouseMove(column, QPoint(column.width() // 2, column.height() // 2))


def until(done: Callable[[], bool]) -> bool:
    """`done` within WAIT_MS of the app's own timers running (the band
    shows after `BAND_IN_MS`)."""
    for _ in range(WAIT_MS // 10):
        if done():
            return True
        QTest.qWait(10)
    return done()


def hovered(windows: CaptionWindows) -> JoinedWindow:
    window = joined(windows)
    hover(window.columns[1])
    assert until(lambda: window.band_shown)
    return window


# -- idle ------------------------------------------------------------------------------


@pytest.mark.row(96)
def test_idle_the_columns_stand_left_to_right_in_the_apps_order(
    windows: CaptionWindows,
) -> None:
    window = joined(windows)
    order = [windows.windows[key] for key, _source in THREE]
    seen = sorted(window.columns, key=lambda column: column.geometry().left())
    assert seen == order
    assert all(column.isVisible() for column in seen)
    edges = [(c.geometry().left(), c.geometry().right()) for c in seen]
    assert edges[0][0] == 0 and edges[-1][1] == window.width() - 1
    assert all(left == before[1] + 1 for before, (left, _) in pairwise(edges))
    assert not window.bar.isVisible()  # no strip until the mouse comes


# -- hovered ---------------------------------------------------------------------------


@pytest.mark.row(96)
def test_hovering_shows_every_columns_strip_and_the_windows_controls(
    windows: CaptionWindows,
) -> None:
    window = joined(windows)
    assert not window.bar.isVisible()
    hover(window.columns[1])
    assert until(window.bar.isVisible)
    assert all(column.band.isVisible() for column in window.columns)
    assert window.buttons["settings"].isVisible()
    assert window.buttons["lock"].isVisible()  # the window's lock, once
    assert not any(column.buttons["lock"].isVisible() for column in window.columns)


# -- the window's popover --------------------------------------------------------------


@pytest.mark.row(96)
def test_the_windows_settings_button_opens_its_popover_with_the_window_rows(
    windows: CaptionWindows,
) -> None:
    window = hovered(windows)
    button = window.buttons["settings"]
    assert button.objectName() == "joined_window.band.settings"
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    popover = window.popover
    assert popover is not None and popover.isVisible()
    assert tuple(popover.rows) == WINDOW_ROWS
    assert all(popover.rows[name].isVisible() for name in WINDOW_ROWS)
    assert not any(column.settings_open for column in window.columns)
    QTest.keyClick(popover, Qt.Key.Key_Escape)
    assert not popover.isVisible()


# -- a column's popover ----------------------------------------------------------------


@pytest.mark.row(96)
def test_a_columns_settings_button_opens_the_column_rows(
    windows: CaptionWindows,
) -> None:
    window = hovered(windows)
    column = window.columns[1]
    button = column.buttons["settings"]
    assert button.isVisible()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    popover = column.popover
    assert popover is not None and popover.isVisible()
    assert tuple(popover.rows) == COLUMN_ROWS
    assert not window.settings_open  # the window's stays closed
    assert [c for c in window.columns if c.settings_open] == [column]


# -- separate --------------------------------------------------------------------------


@pytest.mark.row(96)
def test_separate_from_the_window_popover_gives_each_app_its_window_back(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    window = hovered(windows)
    QTest.mouseClick(window.buttons["settings"], Qt.MouseButton.LeftButton)
    assert window.popover is not None and window.popover.isVisible()
    separate = window.popover.rows["separate"]
    assert separate.isVisible()
    QTest.mouseClick(separate, Qt.MouseButton.LeftButton)
    qapp.processEvents()
    assert windows.joined_window is None
    for key, _source in THREE:
        own = windows.windows[key]
        assert own.isWindow() and own.host is None and own.isVisible()
