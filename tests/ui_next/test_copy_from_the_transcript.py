"""Copying from a transcript window: a drag across lines and within them selects what
was said and its translation as they show; Shift-click extends; Ctrl+C and the
right-click menu copy it; a click without a drag still looks the word up. Offscreen,
with made-up captions and the sample dictionary."""

import logging
from collections.abc import Iterator

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QKeyEvent, QMouseEvent
from PySide6.QtWidgets import QApplication
from tests.ui_next.test_lookup_card import tools
from tests.ui_next.test_transcript_lookup import both, card, find, listed, mouse

from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit.line_actions import LineActionKey
from polyglotic_desktop.ui_next.render.caption_layout import cursor_x
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.transcript import selected_text

__all__ = ["both"]  # the fixture, shared

UNTOUCHED = "what was on the clipboard before"


@pytest.fixture
def shown(both: tuple[CaptionWindows, Transcripts]) -> Iterator[CaptionLineCanvas]:
    QGuiApplication.clipboard().setText(UNTOUCHED)
    yield listed(both[1])


def drag(shown: CaptionLineCanvas, start: QPointF, end: QPointF) -> None:
    mouse(shown, QEvent.Type.MouseButtonPress, start)
    mouse(shown, QEvent.Type.MouseMove, (start + end) / 2)
    mouse(shown, QEvent.Type.MouseMove, end)
    mouse(shown, QEvent.Type.MouseButtonRelease, end)


def press_copy(shown: CaptionLineCanvas) -> None:
    event = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier, "\x03"
    )
    QApplication.sendEvent(shown, event)


def shift_click(shown: CaptionLineCanvas, pos: QPointF) -> None:
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        shown.mapToGlobal(pos),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ShiftModifier,
    )
    shown.mousePressEvent(event)


# -- the text (the view) -----------------------------------------------------------------


def test_the_text_between_two_places_is_each_row_on_its_own_line(
    shown: CaptionLineCanvas,
) -> None:
    lines = shown.transcript.lines
    first, second = lines[-2], lines[-1]
    start = (first.key, 0, 1)
    end = (second.key, 0, 2)
    orig_rows = [row.text for row in first.rows if row.kind is first.rows[0].kind]
    expected = "\n".join([orig_rows[0][1:], *orig_rows[1:], second.rows[0].text[:2]])
    assert selected_text(lines, start, end) == expected
    assert selected_text(lines, end, start) == expected  # either way round
    assert selected_text(lines, start, start) == ""


def test_a_search_s_lines_are_what_s_copied(shown: CaptionLineCanvas) -> None:
    """Only the lines listed: those between that a search hides aren't."""
    lines = shown.transcript.lines
    shown_lines = (lines[-3], lines[-1])
    start, end = (lines[-3].key, 0, 0), (lines[-1].key, 0, 1)
    orig_rows = [
        row.text for row in lines[-3].rows if row.kind is lines[-3].rows[0].kind
    ]
    expected = "\n".join([*orig_rows, lines[-1].rows[0].text[:1]])
    assert selected_text(shown_lines, start, end) == expected


# -- in the window ----------------------------------------------------------------------


def test_a_drag_across_lines_selects_them_and_ctrl_c_copies_it(
    shown: CaptionLineCanvas,
) -> None:
    _, start = find(shown, "电脑")
    _, end = find(shown, "游戏")
    drag(shown, start, end)
    said = shown.selectedText()
    assert said and "\n" in said
    assert shown.hasSelectedText()
    press_copy(shown)
    assert QGuiApplication.clipboard().text() == said


def test_a_drag_within_a_line_selects_part_of_it(shown: CaptionLineCanvas) -> None:
    word, start = find(shown, "电脑")
    end = QPointF(start.x() + 1, start.y())
    for line, laid, at in shown.drawn:
        if line.key != word.key:
            continue
        row = next(r for r in laid.rows if r.index == word.row)
        text_line = row.layout.lineForTextPosition(word.end)
        end = QPointF(at.x() + cursor_x(text_line, word.end), start.y())
    drag(shown, QPointF(start.x() - 4, start.y()), end)
    assert shown.selectedText() == "电脑"


def test_synthetic_selection_ctrl_c_and_right_click_copy_without_actions(
    both: tuple[CaptionWindows, Transcripts], shown: CaptionLineCanvas
) -> None:
    """Both copy entry points copy only the real drag selection.

    Selecting transcript text must not fall through to the retired sentence
    actions: it neither opens a lookup nor writes to Saved.
    """
    windows, _ = both
    first, _ = find(shown, "电脑")
    last, _ = find(shown, "游戏")

    def edge(word, offset: int) -> QPointF:
        line, laid, at = next(item for item in shown.drawn if item[0].key == word.key)
        del line
        row = next(row for row in laid.rows if row.index == word.row)
        text_line = row.layout.lineForTextPosition(offset)
        return QPointF(
            at.x() + cursor_x(text_line, offset),
            at.y() + row.top + text_line.y() + text_line.height() / 2,
        )

    start, end = edge(first, first.start), edge(last, last.end)
    expected = "电脑又卡了，\n我得重新启动。\n这个游戏"

    vocabulary = tools(windows).vocabulary
    shared = card(windows)
    assert vocabulary.sentences == [] and not shared.pinned

    drag(shown, start, end)
    assert shown.selectedText() == expected
    press_copy(shown)
    assert QGuiApplication.clipboard().text() == expected
    assert vocabulary.sentences == [] and not shared.pinned

    QGuiApplication.clipboard().setText(UNTOUCHED)
    drag(shown, start, end)
    menu = shown.menu_at(start.y())
    assert menu is not None
    assert [action.text() for action in menu.actions()] == ["Copy", "Select all"]
    menu.actions()[0].trigger()
    assert QGuiApplication.clipboard().text() == expected
    assert vocabulary.sentences == [] and not shared.pinned
    menu.deleteLater()


def test_a_drag_doesn_t_look_the_word_up_and_a_click_does(
    both: tuple[CaptionWindows, Transcripts], shown: CaptionLineCanvas
) -> None:
    shared = card(both[0])
    _, start = find(shown, "电脑")
    _, end = find(shown, "游戏")
    drag(shown, start, end)
    assert not shared.pinned
    mouse(shown, QEvent.Type.MouseButtonPress, end)
    mouse(shown, QEvent.Type.MouseButtonRelease, end)
    assert shared.pinned  # a click: as before
    assert not shown.hasSelectedText()  # and it clears the selection


def test_shift_click_extends_the_selection(shown: CaptionLineCanvas) -> None:
    _, start = find(shown, "电脑")
    _, end = find(shown, "游戏")
    drag(shown, start, QPointF(start.x() + 12, start.y()))
    before = shown.selectedText()
    shift_click(shown, end)
    mouse(shown, QEvent.Type.MouseButtonRelease, end)
    assert len(shown.selectedText()) > len(before)
    assert shown.selectedText().startswith(before[:1])


def test_the_right_click_menu_copies_the_selection_or_offers_the_line_s(
    shown: CaptionLineCanvas,
) -> None:
    _, start = find(shown, "电脑")
    menu = shown.menu_at(start.y())
    assert menu is not None
    assert [a.text() for a in menu.actions()][:5] == [
        "Copy",
        "Copy what was said",
        "Copy the translation",
        "Edit",
        "Save caption",
    ]
    menu.deleteLater()
    _, end = find(shown, "游戏")
    drag(shown, start, end)
    menu = shown.menu_at(start.y())
    assert menu is not None
    assert [a.text() for a in menu.actions()] == [
        "Copy",
        "Select all",
    ]
    menu.actions()[0].trigger()
    assert QGuiApplication.clipboard().text() == shown.selectedText()
    menu.actions()[1].trigger()
    lines = shown.transcript.lines
    assert shown.selectedText().startswith(lines[0].rows[0].text)
    assert shown.selectedText().endswith(lines[-1].rows[-1].text)
    menu.deleteLater()


def test_ctrl_c_is_the_transcript_s_with_a_card_pinned(
    both: tuple[CaptionWindows, Transcripts],
    shown: CaptionLineCanvas,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A pinned card's Ctrl+C copies the card - but not over text selected where the
    keyboard is."""
    shared = card(both[0])
    _, word = find(shown, "游戏")
    mouse(shown, QEvent.Type.MouseButtonPress, word)
    mouse(shown, QEvent.Type.MouseButtonRelease, word)
    assert shared.pinned
    _, start = find(shown, "电脑")
    drag(shown, start, word)
    monkeypatch.setattr(QApplication, "focusWidget", staticmethod(lambda: shown))
    press_copy(shown)
    assert QGuiApplication.clipboard().text() == shown.selectedText()


def test_nothing_copied_is_logged(
    shown: CaptionLineCanvas, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    _, start = find(shown, "电脑")
    _, end = find(shown, "游戏")
    drag(shown, start, end)
    press_copy(shown)
    assert "电脑" not in caplog.text and "游戏" not in caplog.text


def test_without_speaker_play_is_offered_only_when_line_has_a_recording(
    shown: CaptionLineCanvas,
) -> None:
    """A wired recorded_listen callback alone must not offer Read aloud."""
    assert shown.line_speaker is None and shown.recorded_listen is not None
    word, start = find(shown, "电脑")
    mouse(shown, QEvent.Type.MouseMove, start)
    assert shown._actions.pill is not None
    listen_button = shown._actions.pill.buttons[LineActionKey.LISTEN]
    assert not listen_button.isEnabled()

    shown.has_recorded_line = lambda line: line.key == word.key
    menu = shown.menu_at(start.y())
    assert menu is not None
    assert [a.text() for a in menu.actions()][:6] == [
        "Play the recording",
        "Copy",
        "Copy what was said",
        "Copy the translation",
        "Edit",
        "Save caption",
    ]
    menu.deleteLater()
    shown._actions.place_line_actions()
    assert listen_button.isEnabled()
    assert listen_button.accessibleName() == "Play the recording"
