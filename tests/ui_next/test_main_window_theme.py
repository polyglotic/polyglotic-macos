"""Restyle the sidebar and visible page immediately and defer hidden pages."""

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtCore import QEvent, QEventLoop, QObject, QTimer
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.kit.controls import label
from polyglotic_desktop.ui_next.main_window import MainWindow
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LookView,
)

LIGHT = style.Theme(
    {"BG": "#fafafa", "TEXT": "#111111", "SURFACE": "#ffffff", "BORDER": "#dddddd"},
    "Literata",
    dark=False,
)
DARK = style.Theme(
    {"BG": "#101418", "TEXT": "#eeeeee", "SURFACE": "#1a2026", "BORDER": "#2a3036"},
    "Literata",
    dark=True,
)


class StyleChanges(QObject):
    """Which widgets Qt restyled (sent a StyleChange) while it watched."""

    def __init__(self) -> None:
        super().__init__()
        self.restyled: set[int] = set()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.StyleChange:
            self.restyled.add(_address(watched))
        return False


def _page(name: str) -> QWidget:
    """A page with what reads the palette where the stylesheet may not say:
    a card, a field, a list, a box to tick, a button and a scroll bar."""
    page = QScrollArea()
    page.setWidgetResizable(True)
    inside = QWidget()
    column = QVBoxLayout(inside)
    card = QWidget()
    card.setObjectName("Card")
    QVBoxLayout(card).addWidget(label(f"{name}'s card", "CardTitle"))
    column.addWidget(label(name.title(), "PageTitle"))
    column.addWidget(card)
    column.addWidget(QLineEdit(name))
    choice = QComboBox()
    choice.addItems(["one", "two"])
    column.addWidget(choice)
    column.addWidget(QCheckBox("Tick it"))
    column.addWidget(QPushButton("Do it"))
    for n in range(30):  # enough to scroll
        column.addWidget(label(f"Line {n}", "Dim"))
    page.setWidget(inside)
    return page


def _window(theme: style.Theme) -> MainWindow:
    style.use(theme)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", _page("home"))
    window.add_page("words", "Words", _page("words"), "top", 720)
    window.add_page("help", "Help", _page("help"), "foot", 720)
    window.resize(1100, 740)  # wider than a column: the margins show
    window.show()
    for key in ("words", "help", "home"):  # each shown (polished) once
        window.go_to(key)
    QApplication.processEvents()
    return window


def _close(window: MainWindow) -> None:
    window.close()
    window.deleteLater()
    QApplication.processEvents()


@pytest.fixture
def window(qapp: QApplication) -> Iterator[MainWindow]:
    found = _window(LIGHT)
    yield found
    _close(found)
    style.use(style.Theme())


def _address(each: QObject) -> int:
    """Which C++ object: Qt's own children (a scroll bar, a list's view) get
    a new Python wrapper each time they're found."""
    return int(shiboken6.getCppPointer(each)[0])


def _widgets(part: QWidget) -> set[int]:
    return {_address(part), *(_address(w) for w in part.findChildren(QWidget))}


def test_a_theme_change_restyles_only_whats_on_show(
    window: MainWindow, qapp: QApplication
) -> None:
    """The sidebar and Home now; Words and Help when next shown - a page
    not on show isn't restyled while it can't be seen."""
    changes = StyleChanges()
    qapp.installEventFilter(changes)
    try:
        window.set_theme(DARK)
        qapp.processEvents()
        assert _widgets(window.pages["home"]) <= changes.restyled
        assert _widgets(window.sidebar) <= changes.restyled
        for key in ("words", "help"):
            assert not _widgets(window.pages[key]) & changes.restyled, key
        window.go_to("words")
        qapp.processEvents()
        assert _widgets(window.pages["words"]) <= changes.restyled
        assert not _widgets(window.pages["help"]) & changes.restyled
    finally:
        qapp.removeEventFilter(changes)
    for part in [window.sidebar, *window.pages.values()]:
        if part is not window.pages["help"]:
            assert part.styleSheet() == window.sheet == style.stylesheet(DARK)


def test_a_page_shown_after_a_theme_change_looks_as_if_built_in_it(
    window: MainWindow, qapp: QApplication
) -> None:
    """Restyled late, every page looks as in a window built in the theme -
    the margins beside a column too (the window paints them)."""
    window.set_theme(DARK)
    built_dark = _window(DARK)
    try:
        for key in ("words", "help", "home"):
            window.go_to(key)
            built_dark.go_to(key)
            qapp.processEvents()
            assert window.grab().toImage() == built_dark.grab().toImage(), key
    finally:
        _close(built_dark)
        style.use(DARK)


def test_a_page_has_its_stylesheet_from_its_first_show_and_looks_the_same(
    qapp: QApplication,
) -> None:
    """At the start only the page on show has the stylesheet: each page with one of
    its own, polished when the window was first shown, cost the start about 30 ms
    (decision 0149). Each other page gets it when first shown, and looks as it did
    with it from the start."""
    style.use(LIGHT)
    late = MainWindow(QAction("Quit"))
    early = MainWindow(QAction("Quit"))
    try:
        for window in (late, early):
            window.add_page("home", "Home", _page("home"))
            window.add_page("words", "Words", _page("words"), "top", 720)
            window.add_page("help", "Help", _page("help"), "foot", 720)
            window.resize(1100, 740)
        for page in early.pages.values():
            page.setStyleSheet(early.sheet)
        for window in (late, early):
            window.show()
        qapp.processEvents()
        assert late.pages["home"].styleSheet() == late.sheet
        assert late.pages["words"].styleSheet() == ""
        assert late.pages["help"].styleSheet() == ""
        for key in ("words", "help", "home"):
            late.go_to(key)
            early.go_to(key)
            qapp.processEvents()
            assert late.pages[key].styleSheet() == late.sheet
            assert late.grab().toImage() == early.grab().toImage(), key
    finally:
        _close(late)
        _close(early)
        style.use(style.Theme())


def test_pages_styled_ahead_one_a_turn_and_their_first_show_restyles_nothing(
    qapp: QApplication,
) -> None:
    """Decision 0158: `main` styles the pages not on show a second after the start,
    one page per turn of the event loop. Words' first show had taken 20 ms more
    restyling itself at 10,000 words met (decision 0149). Then a first show restyles
    nothing, and looks as it did."""
    style.use(LIGHT)
    ahead = MainWindow(QAction("Quit"))
    late = MainWindow(QAction("Quit"))
    changes = StyleChanges()
    try:
        for window in (ahead, late):
            window.add_page("home", "Home", _page("home"))
            window.add_page("words", "Words", _page("words"), "top", 720)
            window.add_page("help", "Help", _page("help"), "foot", 720)
            window.resize(1100, 740)
            window.show()
        qapp.processEvents()
        ahead.style_ahead()  # one page now, the next on the next turn
        assert [
            ahead.pages[k].styleSheet() == ahead.sheet for k in ("words", "help")
        ] == [
            True,
            False,
        ]
        qapp.processEvents()
        assert ahead.pages["help"].styleSheet() == ahead.sheet
        qapp.installEventFilter(changes)
        for key in ("words", "help"):
            ahead.go_to(key)
            late.go_to(key)
            qapp.processEvents()
            assert not _widgets(ahead.pages[key]) & changes.restyled, key
            assert ahead.grab().toImage() == late.grab().toImage(), key
    finally:
        qapp.removeEventFilter(changes)
        _close(ahead)
        _close(late)
        style.use(style.Theme())


def test_pages_prepare_after_their_own_style_turn_and_only_while_hidden(
    qapp: QApplication,
) -> None:
    """Post-start preparation is neither startup work nor part of restyling."""

    class Prepared(QWidget):
        def __init__(self) -> None:
            super().__init__()
            self.prepared = 0

        def prepare_ahead(self) -> None:
            self.prepared += 1

    window = MainWindow(QAction("Quit"))
    shown, settings = Prepared(), Prepared()
    try:
        window.add_page("home", "Home", shown)
        window.add_page("settings", "Settings", settings)
        window.show()
        qapp.processEvents()

        assert settings.prepared == shown.prepared == 0
        window.style_ahead()
        # Settings has been restyled synchronously, but preparation owns the
        # following event-loop turn.  The page on show is never prepared.
        assert settings.styleSheet() == window.sheet
        assert settings.prepared == shown.prepared == 0
        qapp.processEvents()
        assert settings.prepared == 1
        assert shown.prepared == 0

        window.style_ahead()
        qapp.processEvents()
        assert settings.prepared == 1
    finally:
        _close(window)


def test_the_margins_beside_a_column_are_the_themes_background(
    window: MainWindow, qapp: QApplication
) -> None:
    window.go_to("words")  # a column 720 px wide: margins either side
    for theme in (DARK, LIGHT):
        window.set_theme(theme)
        qapp.processEvents()
        image = window.grab().toImage()
        right = window.stack.geometry().right() - 2
        assert image.pixelColor(right, 300) == QColor(theme["BG"])


def test_a_question_over_the_window_is_in_its_theme(
    window: MainWindow, qapp: QApplication
) -> None:
    """A dialog the window opens (main's questions, the level picker) has
    its stylesheet, as when it was the window's - and a change of theme
    while it's open reaches it."""
    window.set_theme(DARK)
    box = QMessageBox(QMessageBox.Icon.Question, "Remove it?", "Words.", parent=window)
    seen: list[str] = []

    def look() -> None:
        seen.append(box.styleSheet())
        window.set_theme(LIGHT)
        seen.append(box.styleSheet())
        box.reject()

    QTimer.singleShot(0, look)
    box.exec()
    assert seen == [style.stylesheet(DARK), style.stylesheet(LIGHT)]
    box.deleteLater()


def _with_settings(theme: style.Theme, *, expand: str = "") -> MainWindow:
    """A window with Home and the real Settings page, on Settings."""
    style.use(theme)
    window = MainWindow(QAction("Quit"))
    window.add_page("home", "Home", _page("home"))
    settings = SettingsPage(look=LookView(CaptionLook()))
    if expand:
        settings.show_section(expand)
    window.add_page("settings", "Settings", settings, "foot")
    window.resize(1100, 740)
    window.show()
    window.go_to("settings")
    QApplication.processEvents()
    return window


def test_a_theme_change_on_settings_looks_as_built_in_the_theme(
    qapp: QApplication,
) -> None:
    """Changing the theme should match a fresh window in that theme on
    both the Settings overview and the caption details page."""
    window = _with_settings(LIGHT)
    built_dark = _with_settings(DARK)
    try:
        settings = window.pages["settings"]
        dark = built_dark.pages["settings"]
        assert isinstance(settings, SettingsPage) and isinstance(dark, SettingsPage)
        window.set_theme(DARK)
        qapp.processEvents()
        for key in ("", "captions"):
            for each in (settings, dark):
                if key:
                    each.show_section(key)
                else:
                    each.show_rows()
                if (focus := each.window().focusWidget()) is not None:
                    focus.clearFocus()
            # Restyling queues button measurements, which resize the scroll thumb.
            # Drain the events they post too, as the UI lab does before a grab.
            for _ in range(2):
                qapp.sendPostedEvents()
                qapp.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 50)
            assert window.grab().toImage() == built_dark.grab().toImage(), key
    finally:
        _close(built_dark)
        _close(window)
        style.use(style.Theme())


def test_settings_search_icon_follows_the_window_theme(qapp: QApplication) -> None:
    dark = style.Theme(
        {**DARK.tokens, "TEXT_DIM": "#d1d6df"}, DARK.heading_family, dark=True
    )
    window = _with_settings(LIGHT)
    built_dark = _with_settings(dark)
    try:
        # Compare the real line-edit action against one built in the new theme.
        icon = window.findChild(QAction, "settings.search_icon")
        expected = built_dark.findChild(QAction, "settings.search_icon")
        assert icon is not None and expected is not None
        before = icon.icon().pixmap(16).toImage()
        window.set_theme(dark)
        qapp.processEvents()
        after = icon.icon().pixmap(16).toImage()
        assert after != before
        assert after == expected.icon().pixmap(16).toImage()
    finally:
        _close(built_dark)
        _close(window)
        style.use(style.Theme())


def test_settings_dialog_and_column_follow_the_window(qapp: QApplication) -> None:
    """With no stylesheet on the page itself, its notices dialog still has
    the window's, and its column still grows with the text size."""
    window = _with_settings(LIGHT)
    try:
        settings = window.pages["settings"]
        assert isinstance(settings, SettingsPage)
        settings.set_notices("Some notices.")
        settings.show_rows()
        seen: list[QColor] = []

        def look() -> None:
            shown = QApplication.activeModalWidget()
            assert shown is not None
            seen.append(shown.grab().toImage().pixelColor(2, 2))
            shown.close()

        QTimer.singleShot(0, look)
        settings.notices.click()
        assert seen == [QColor(LIGHT["BG"])]
        column = settings.content.parentWidget()
        assert column is not None
        before = column.maximumWidth()
        try:
            window.set_app_text_size("larger")
            qapp.processEvents()
            assert column.maximumWidth() > before
        finally:
            style.use_app_text_size("normal")
    finally:
        _close(window)
        style.use(style.Theme())


def test_settings_first_shown_is_laid_out_at_once(qapp: QApplication) -> None:
    """With no stylesheet on the page itself, nothing told its scroll area its content
    had grown: the first frame had Look squashed into the window's height, and nothing
    scrolled until a second pass."""
    window = _with_settings(
        LIGHT, expand="keyboard_shortcuts"
    )  # one pass of events after `go_to`
    try:
        settings = window.pages["settings"]
        assert isinstance(settings, SettingsPage)
        inner = settings.widget()
        assert inner is not None
        bar = settings.verticalScrollBar()
        first = (inner.height(), bar.maximum())
        assert first[1] > 0
        for _ in range(3):  # nothing left to lay out: as it'll stay
            qapp.processEvents()
        assert (inner.height(), bar.maximum()) == first
    finally:
        _close(window)
        style.use(style.Theme())


def test_settings_restyling_skips_collapsed_bodies_until_revealed(
    qapp: QApplication,
) -> None:
    """Theme switches style only Settings' visible parts; collapsed bodies and
    the hidden finder stay untouched until opened."""
    window = _with_settings(LIGHT)
    changes = StyleChanges()
    try:
        settings = window.pages["settings"]
        assert isinstance(settings, SettingsPage)
        assert settings.styleSheet() == ""
        qapp.installEventFilter(changes)
        window.set_theme(DARK)
        qapp.processEvents()

        assert settings._heading.styleSheet() == window.sheet
        assert settings._finder.search_box.styleSheet() == window.sheet
        for section in settings._sections.values():
            assert section.header.styleSheet() == window.sheet
            assert not section.is_expanded()
            assert section.body.styleSheet() != window.sheet
            assert not _widgets(section.body) & changes.restyled

        settings.show_section("light_dark")
        qapp.processEvents()
        assert settings._sections["look"].body.styleSheet() == window.sheet
        for key, section in settings._sections.items():
            if key != "look":
                assert section.body.styleSheet() != window.sheet

        settings._finder.field.setText("theme")
        qapp.processEvents()
        assert not settings._finder.isHidden()
        assert settings._finder.styleSheet() == window.sheet
    finally:
        qapp.removeEventFilter(changes)
        _close(window)
        style.use(style.Theme())


def test_home_restyling_skips_hidden_cards_until_revealed(
    qapp: QApplication,
) -> None:
    """Theme switches style only Home's visible parts; hidden cards stay
    untouched until shown."""
    from datetime import UTC, datetime

    from tests.ui_next.test_home import home as make_home

    from polyglotic_desktop.ui_next.views.exposure import (
        HomeExposurePulse,
        MilestoneProgress,
    )
    from polyglotic_desktop.ui_next.views.home import HomeState, ListeningState, Picker

    style.use(LIGHT)
    window = MainWindow(QAction("Quit"))
    page, _ = make_home(Picker())
    window.add_page("home", "Home", page)
    window.resize(1100, 740)
    window.show()
    qapp.processEvents()
    changes = StyleChanges()
    hidden_cards = (
        page.exposure_card,
        page.alpha_notice,
        page.level_line,
        page.update_card,
        page.not_writable_card,
        page.moved,
    )
    try:
        assert page.styleSheet() == ""
        qapp.installEventFilter(changes)
        window.set_theme(DARK)
        qapp.processEvents()

        assert page.picker_card.styleSheet() == window.sheet
        for card in hidden_cards:
            assert card.isHidden()
            assert card.styleSheet() != window.sheet
            assert not _widgets(card) & changes.restyled

        page.show_level_line(True)
        page.show_update("0.3.0")
        page.show_update_not_writable(True)
        page.show_state(HomeState(connection=ListeningState.MOVED))
        page.set_exposure_pulse(
            HomeExposurePulse(
                language="zh",
                week_seconds=3600.0,
                words_heard_week=100,
                new_words_week=10,
                current_streak=3,
                milestone=MilestoneProgress(0, 10, 3600.0, 32400.0, 0.1),
            ),
            language_name="Chinese",
        )
        now = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
        page.alpha_notice.show_alpha(
            datetime(2026, 12, 31, 12, 0, tzinfo=UTC),
            datetime(2026, 12, 20, 12, 0, tzinfo=UTC),
            signed_in=False,
            plus=False,
            dismissed_until=None,
            now=now,
            end_key="2026-12-31",
        )
        qapp.processEvents()

        for card in hidden_cards:
            assert not card.isHidden()
            assert card.styleSheet() == window.sheet
    finally:
        qapp.removeEventFilter(changes)
        _close(window)
        style.use(style.Theme())
