"""The three shared panels as widgets, offscreen: one widget class bound to one view,
in any container; a change made in one shows in every other within the click budget,
and reaches the caption windows."""

import pytest
from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from tests.budget_judge import sampled, within
from tests.ui_next.made_up import finished_updates

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.core.listening.sources import MIC, SourceId
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.panels import (
    LanguagesPanel,
    ReadingLinesPanel,
    WordLinksPanel,
)
from polyglotic_desktop.ui_next.views.caption_window import ORIGINAL_ONLY, CaptionLook
from polyglotic_desktop.ui_next.views.panels import (
    LanguagesView,
    LookView,
    SessionLanguages,
    WindowLanguage,
    WindowLanguageView,
)
from polyglotic_desktop.ui_next.views.placement import Rect


def test_a_change_in_one_panel_shows_in_the_other(qapp: QApplication) -> None:
    view = LanguagesView(SessionLanguages(in_use=("en",)))
    home, rail = LanguagesPanel(view), LanguagesPanel(view)
    home.spoken.choose("yue")
    assert rail.spoken.value() == "yue" and view.value.spoken == "yue"
    home.second["en"].setCurrentIndex(home.second["en"].findData("ja"))
    assert rail.second["en"].currentData() == "ja"
    assert not hasattr(rail, "hints")  # Names and slang retired
    home.deleteLater()
    rail.deleteLater()


def test_second_language_rows_follow_the_languages_in_use(qapp: QApplication) -> None:
    view = LanguagesView(SessionLanguages())
    panel = LanguagesPanel(view)
    assert panel.second == {}
    view.follow(SessionLanguages(in_use=("en", "ja")))
    assert list(panel.second) == ["en", "ja"]
    kept = panel.second["en"]
    view.follow(SessionLanguages(in_use=("en", "ja"), lyrics=True))
    assert panel.second["en"] is kept  # not rebuilt for another change


def test_second_language_boxes_are_reached_under_spoken_language(
    qapp: QApplication,
) -> None:
    """The boxes are made after the panel; Tab still reaches them directly
    after the Mandarin choices now the live-translation switch is gone."""
    from tests.ui_next.made_up import tab_stops

    view = LanguagesView(SessionLanguages(in_use=("en", "ja")))
    panel = LanguagesPanel(view)
    panel.show()
    qapp.processEvents()
    stops = tab_stops(panel)
    spoken = stops.index(panel.spoken.chip)
    # then Show Mandarin in's two choices
    assert stops[spoken + 1 : spoken + 3] == panel.mandarin_script.buttons
    assert stops[spoken + 3 : spoken + 5] == [panel.second["en"], panel.second["ja"]]
    panel.close()


def test_this_window_only_in_a_transcripts_rail(qapp: QApplication) -> None:
    session = LanguagesView(SessionLanguages())
    assert LanguagesPanel(session).translate_into is None  # Home: the line instead
    own = WindowLanguageView(WindowLanguage("Discord", "en"))
    panel = LanguagesPanel(session, own)
    assert panel.translate_into is not None and panel.show_mic is not None
    # the window's two rows under their heading; the session's rows under theirs, so
    # they don't read as this window's
    sections = [
        s.text() for s in panel.findChildren(QLabel) if s.objectName() == "SectionLabel"
    ]
    assert sections == ["THIS WINDOW - DISCORD", "EVERY CAPTION WINDOW"]
    assert not [
        s
        for s in LanguagesPanel(session).findChildren(QLabel)
        if s.objectName() == "SectionLabel"
    ]
    panel.translate_into.setCurrentIndex(panel.translate_into.findData(ORIGINAL_ONLY))
    panel.show_mic.click()
    assert own.value == WindowLanguage("Discord", ORIGINAL_ONLY, True)
    own.follow(WindowLanguage("Discord", "ja", False))
    assert panel.translate_into.currentData() == "ja"
    assert not panel.show_mic.isChecked()


def test_a_panel_that_goes_is_no_longer_told(qapp: QApplication) -> None:
    view = LanguagesView(SessionLanguages())
    panel = LanguagesPanel(view)
    assert len(view._listeners) == 1
    panel.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qapp.processEvents()
    assert view._listeners == []
    view.set_spoken("ja")  # nothing left to refresh


@pytest.mark.timing
def test_a_change_reaches_every_panel_and_window_within_a_click(
    qapp: QApplication,
) -> None:
    windows = CaptionWindows(None, MIC, lambda: [Rect(0, 0, 1920, 1040)])
    sources = [SourceId(f"app-{n}") for n in (1, 2, 3)]
    windows.set_captioned([(f"app{n}", s) for n, s in enumerate(sources)])
    for source in sources:
        for update in finished_updates(150, source=source):
            windows.apply(update)
    view = LookView(windows.look, on_change=windows.set_look)
    home, rail = WordLinksPanel(view), WordLinksPanel(view)
    home.show()
    rail.show()
    qapp.processEvents()
    links = [WordLinks.OFF, WordLinks.HOVER]

    def change() -> None:
        home.word_links.choose(links[view.value.word_links is WordLinks.OFF])

    # Warm the path and pause garbage collection to reduce timing noise.
    within(budgets.CLICK, lambda: sampled(qapp, [change] * 7))
    assert rail.word_links.value() == view.value.word_links
    assert all(w.look == view.value for w in windows.windows.values())
    home.close()
    rail.close()
    windows.close()


def test_every_choice_is_a_tab_stop_one_at_a_time(qapp: QApplication) -> None:
    from PySide6.QtCore import Qt

    from polyglotic_desktop.ui_next.kit.controls import Segmented

    choices = Segmented([("a", "A"), ("b", "B"), ("c", "C")], "a")
    choices.show()
    qapp.processEvents()
    tab = Qt.FocusPolicy.TabFocus
    assert all(b.focusPolicy() & tab == tab for b in choices.buttons)
    choices.buttons[2].click()
    choices.buttons[2].click()  # the chosen one stays chosen
    assert choices.value() == "c"
    assert [b.isChecked() for b in choices.buttons] == [False, False, True]
    choices.close()


def test_no_window_flashes_while_a_panel_is_built(qapp: QApplication) -> None:
    """A label shown before it has a parent is a top-level window for a moment: on
    Windows' platform a flash on the screen, which may take the focus. Building a
    panel shows no window."""
    from PySide6.QtCore import QObject

    from polyglotic_desktop.ui_next.kit.controls import Row, SwitchRow

    class Windows(QObject):
        def __init__(self) -> None:
            super().__init__()
            self.shown: list[str] = []

        def eventFilter(self, watched: QObject, event: QEvent) -> bool:
            if (
                event.type() == QEvent.Type.Show
                and isinstance(watched, QWidget)
                and watched.isWindow()
            ):
                self.shown.append(type(watched).__name__)
            return False

    seen = Windows()
    qapp.installEventFilter(seen)
    try:
        built = [
            LanguagesPanel(LanguagesView(SessionLanguages(in_use=("en",)))),
            LanguagesPanel(
                LanguagesView(SessionLanguages()),
                WindowLanguageView(WindowLanguage("Discord")),
            ),
            LanguagesPanel(LanguagesView(SessionLanguages()), speech=True),
            WordLinksPanel(LookView(CaptionLook()), notes=True),
            Row("A setting", "What it does", QWidget()),
            SwitchRow("On or off", "What it does", "a.switch"),
        ]
        qapp.processEvents()
    finally:
        qapp.removeEventFilter(seen)
    assert seen.shown == []
    for each in built:
        each.deleteLater()


def test_arrows_is_offered_again_and_a_saved_arrows_shows_as_arrows(
    qapp: QApplication,
) -> None:
    """Arrows draws its curves again."""
    view = LookView(CaptionLook(word_links=WordLinks.ARROWS), on_change=lambda _: None)
    panel = WordLinksPanel(view)
    assert [b.text() for b in panel.word_links.buttons] == [
        "Off",
        "On hover",
        "Underline",
        "Arrows",
    ]
    assert panel.word_links.value() is WordLinks.ARROWS
    view.set_word_links(WordLinks.COLOURS)
    assert panel.word_links.value() is WordLinks.COLOURS


def test_one_sentence_at_most_under_a_control_in_a_rail_the_rest_on_hover(
    qapp: QApplication,
) -> None:
    """The Look window had nine paragraphs under its controls. In a transcript's
    narrow rail every line is said on hover and to a screen reader; Common words only
    kept its line until it moved to Learning as word introductions."""
    from polyglotic_desktop.ui_next.kit.controls import Row, SwitchRow

    view = LookView(CaptionLook())
    panels = [WordLinksPanel(view), ReadingLinesPanel(view)]
    rows: list[Row | SwitchRow] = []
    for panel in panels:
        panel.show()
        rows += [*panel.findChildren(Row), *panel.findChildren(SwitchRow)]
    shown = [row.detail.text() for row in rows if row.detail.isVisible()]
    assert shown == []
    assert all(row.toolTip() for row in rows)
    for panel in panels:
        panel.close()


def test_in_settings_every_setting_has_its_line_under_its_name(
    qapp: QApplication,
) -> None:
    """In Settings' readings and links each setting's line is under its name -
    tooltips need a mouse and a wait - and its control says it to a screen reader, not
    again on hover."""
    from polyglotic_desktop.ui_next.kit.controls import Row, SwitchRow

    view = LookView(CaptionLook())
    panels = [WordLinksPanel(view, notes=True)]
    for panel in panels:
        panel.show()
        rows: list[Row | SwitchRow] = [
            *panel.findChildren(Row),
            *panel.findChildren(SwitchRow),
        ]
        assert rows
        for row in rows:
            assert row.detail.isVisible() and row.detail.text(), row
            assert row.toolTip() == ""
            control = row.control if isinstance(row, Row) else row.switch
            assert control.toolTip() == ""
            assert control.accessibleDescription() == row.detail.text()
        panel.close()


def test_switch_row_detail_has_bottom_breathing_room(qapp: object) -> None:
    from polyglotic_desktop.ui_next.kit.controls import SwitchRow

    row = SwitchRow("Lyrics", "Only send speech.", "languages.lyrics")
    assert row.detail.contentsMargins().bottom() == 0
    assert row.detail._bottom_room >= 4
    base_hfw = row.detail.heightForWidth(300) - row.detail._bottom_room
    assert row.detail.heightForWidth(300) >= base_hfw + 4
    empty = SwitchRow("Lyrics", "", "languages.lyrics")
    assert empty.detail.contentsMargins().bottom() == 0
    assert empty.detail._bottom_room == 0
