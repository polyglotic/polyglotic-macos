"""Regression tests for 2954 (2908 Unit 10 polish nits and UI lab Call rename)."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
import shiboken6
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QFocusEvent, QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui_next.test_caption_window import window_of
from tests.ui_next.test_glyphs import drawn
from tests.ui_next.test_joined_window import THREE, Store, areas
from tests.ui_next.test_side_panel import Session
from tools.recorded_captions import APP, MIC, clause, finished
from tools.ui_lab import checks, first_run, goldens, pages, study

from polyglotic_desktop.core.learning.first_known import Before, QuickMarks
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next import explain
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.glyphs import Glyph
from polyglotic_desktop.ui_next.learning_page import LearningPage
from polyglotic_desktop.ui_next.settings_page import SettingsPage
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.learning import (
    PackLine,
    cards,
)
from polyglotic_desktop.ui_next.views.panels import LookView
from tools import parity_evidence

MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def _cleanup() -> Iterator[None]:
    yield
    while MADE:
        widget = MADE.pop()
        if shiboken6.isValid(widget):
            widget.close()
            shiboken6.delete(widget)


def _tab_focus(widget: QWidget) -> None:
    QApplication.sendEvent(
        widget, QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason)
    )


def _focus_out(widget: QWidget) -> None:
    QApplication.sendEvent(
        widget, QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.TabFocusReason)
    )


def _tip_note(widget: QWidget) -> explain._Note | None:
    return widget.findChild(
        explain._Note, "explain.note", Qt.FindChildOption.FindDirectChildrenOnly
    )


def test_nit5_side_panel_you_heading_keeps_bold_blue_mark(qapp: QApplication) -> None:
    """Nit 5: mic lines labelled 'You' in SidePanel keep bold blue heading marks."""
    session = Session(qapp)
    try:
        session.left.set_show_mic(True)
        session.feed(
            finished("app-1", clause("欢迎光临。", "Welcome."), source=APP),
            finished("you-1", clause("谢谢。", "Thanks."), source=MIC),
        )
        panel = session.open()
        panel.tabs["transcript"].click()
        qapp.processEvents()

        you_lines = [line for line in panel.canvas.lines if line.by_you]
        assert len(you_lines) == 1
        you_line = you_lines[0]
        assert you_line.label == "You"

        heading = panel.canvas._heading(you_line)
        assert heading.you is not None
        assert heading.layout.text()[heading.you[0] : heading.you[1]] == "You"
        marks = panel.canvas._heading_marks(heading)
        assert len(marks) == 1
        assert marks[0].start == heading.you[0]
        assert marks[0].length == len("You")
        assert marks[0].format.fontWeight() == QFont.Weight.DemiBold
        expected_color = panel.canvas.colors.readable(
            panel.canvas._vivid(panel.canvas.you.color)
        )
        assert marks[0].format.foreground().color() == expected_color
    finally:
        session.close()


@pytest.mark.row(84)
def test_nit6_joined_window_shows_one_kept_notice_not_per_column(
    qapp: QApplication,
) -> None:
    """Nit 6: a joined window shows one kept_notice on joined_window, not per column."""
    two = THREE[:2]
    windows = CaptionWindows(Store({"targets": ["en"]}), MIC, areas)
    try:
        windows.set_labels(
            {
                two[0][1]: SourceLabel("Browser", "#6acbe9"),
                two[1][1]: SourceLabel("Video", "#c98ad8"),
            },
            "You",
        )
        windows.set_captioned(two)
        windows.join()
        qapp.processEvents()

        joined = windows.joined_window
        assert joined is not None and joined.isVisible()

        opened: list[bool] = []
        assert windows.show_kept_notice(lambda: opened.append(True))
        qapp.processEvents()

        assert joined.kept_notice.isVisible()
        assert not any(column.kept_notice.isVisible() for column in joined.columns)
        assert not joined.bar.isVisible()
        assert not any(column.band.isVisible() for column in joined.columns)

        QTest.mouseClick(joined.kept_change, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert not joined.kept_notice.isVisible()
        assert opened == [True]

        assert windows.show_kept_notice(lambda: opened.append(True))
        qapp.processEvents()
        assert joined.kept_notice.isVisible()
        QTest.mouseClick(joined.kept_ok, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert not joined.kept_notice.isVisible()
        assert opened == [True]
    finally:
        windows.close()


def test_nit7_caption_bar_side_panel_uses_dedicated_panel_glyph(
    qapp: QApplication,
) -> None:
    """Nit 7: Side panel button uses Glyph.SIDE_PANEL rather than Glyph.LOOK."""
    window = window_of(qapp)
    try:
        assert window.controls["transcript"].glyph is Glyph.SIDE_PANEL
        assert drawn(Glyph.SIDE_PANEL, 16) != drawn(Glyph.LOOK, 16)
    finally:
        window.close()


def test_nit10_settings_hotkeys_and_languages_controls_expose_accessible_focus_tips(
    qapp: QApplication,
) -> None:
    """Nit 10: controls use explain.tip_control for screen readers and Tab focus."""
    settings = SettingsPage([("de", "Deutsch")], look=LookView(CaptionLook()))
    settings.resize(900, 700)
    MADE.append(settings)
    settings.show()
    settings.show_section("keyboard_shortcuts")
    qapp.processEvents()

    first_clear = next(iter(settings.hotkeys_card.lines.values())).clear
    for button in (
        settings.dictation_key_reset,
        first_clear,
        settings.hotkeys_card.reset,
    ):
        assert button.toolTip()
        assert button.accessibleDescription() == button.toolTip()
        _tab_focus(button)
        note = _tip_note(button)
        assert note is not None and note.isVisible()
        assert button.toolTip() in note.text()
        QTest.keyClick(button, Qt.Key.Key_Escape)
        assert not note.isVisible()
        _tab_focus(button)
        assert note.isVisible()
        _focus_out(button)
        assert not note.isVisible()

    page = LearningPage()
    page.resize(900, 700)
    MADE.append(page)
    languages = LearningLanguages("zh", ("ja",))
    made_cards = cards(
        languages,
        ("zh",),
        lambda _code: None,
        pack_line=lambda code: (
            PackLine(
                installed_version="2026.12.01",
                installed_size=10_000_000,
                recorded_size=5_000_000,
                credits="Open dictionary credits",
            )
            if code == "ja"
            else None
        ),
        quick_of=lambda code: (
            (QuickMarks(undo_to=Before(None)), 1000)
            if code == "zh"
            else (QuickMarks(), 0)
        ),
        recorded_of=lambda code: (
            (5_000_000, "Open dictionary credits") if code == "zh" else (0, "")
        ),
    )
    page.show_learning(languages, made_cards, "zh")
    page.show()
    qapp.processEvents()

    zh = page.card("zh")
    ja = page.card("ja")
    assert zh is not None and ja is not None
    assert zh.gives.accessibleDescription() == zh.gives.toolTip()
    assert zh.recorded is not None
    assert zh.recorded.accessibleDescription() == zh.recorded.toolTip()
    assert ja.stop is not None
    assert ja.stop.accessibleDescription() == ja.stop.toolTip()
    assert zh.readings is not None
    assert zh.readings.accessibleDescription() == zh.readings.toolTip()

    assert zh.bulk is not None
    zh.bulk.setChecked(True)
    qapp.processEvents()
    assert zh.undo_known is not None
    assert zh.undo_known.accessibleDescription() == zh.undo_known.toolTip()

    for button in (ja.stop, zh.readings, zh.undo_known):
        _tab_focus(button)
        note = _tip_note(button)
        assert note is not None and note.isVisible()
        assert button.toolTip() in note.text()
        _focus_out(button)
        assert not note.isVisible()


def test_nit11_first_run_level_states_removed_and_row66_states_exist() -> None:
    """Nit 11: stale first_run_level states are gone and row 66 matches UI lab."""
    assert not any("first_run_level" in state.name for state in first_run.STATES)
    assert not any("first_run_level" in waiver.state for waiver in checks.WAIVERS)
    assert not list(goldens.GOLDENS.glob("*first_run_level*.png"))

    registered = {state.name.removeprefix("ui_next.") for state in pages.STATES}
    for state in parity_evidence.RELEASE_STATES[66]:
        assert state in registered, state
        assert (goldens.GOLDENS / f"ui_next.{state}.png").is_file(), state


def test_do2_ui_lab_study_uses_no_call_sample_source() -> None:
    """Do #2: UI lab study sample source never mentions Call (RULES #34)."""
    source_text = study.__file__
    assert source_text is not None
    from pathlib import Path

    content = Path(source_text).read_text(encoding="utf-8")
    assert '"Call"' not in content
    assert "'Call'" not in content
    assert '"Video"' in content
