"""Learner journeys for selecting captions in the live and transcript windows.

The captions are synthetic, but they enter through the normal arrival port. Gestures
and Copy travel through Qt's user-input path and the assertions read the real clipboard.
"""

import logging

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_copy_from_the_transcript import press_copy
from tests.ui_next.test_lookup_card import (
    Keys,
    card,
    find,
    keys,
    problem,
    windows,
)
from tests.ui_next.test_transcript_lookup import (
    both,
    double_click,
    listed,
    pinned_lookups,
)
from tests.ui_next.test_transcript_lookup import (
    find as find_in_transcript,
)
from tests.ui_next.test_transcript_lookup import (
    mouse as transcript_mouse,
)

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.caption_window import CaptionWindow, drag_distance
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.render.caption_layout import cursor_x
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.transcripts import Transcripts

__all__ = ["both", "keys", "problem", "windows"]  # imported pytest fixtures

UNTOUCHED = "clipboard sentinel"
ORIGINAL = RowKind.ORIGINAL
TRANSLATION = RowKind.TRANSLATION
SAID, MEANT = ORIGINAL, TRANSLATION


def point(shown: CaptionWindow, caption: int, side: RowKind, character: int) -> QPointF:
    """Point inside a displayed character, derived from the drawn text layout."""
    for line, laid, block in shown.canvas.placed:
        if line.key != caption:
            continue
        for row in laid.rows:
            if row.row.kind is not side or not (
                row.start <= character < row.start + len(row.row.text)
            ):
                continue
            local = character - row.start
            text_line = row.layout.lineForTextPosition(local)
            return QPointF(
                block.x() + cursor_x(text_line, local) + 3,
                block.y() + row.top + text_line.y() + text_line.height() / 2,
            )
    raise LookupError((caption, side, character))


def drag(widget: CaptionWindow, start: QPointF, end: QPointF) -> None:
    QTest.mousePress(widget, Qt.MouseButton.LeftButton, pos=start.toPoint())
    QTest.mouseMove(widget, ((start + end) / 2).toPoint())
    QTest.mouseMove(widget, end.toPoint())
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, pos=end.toPoint())


def ctrl_c(widget: QWidget) -> None:
    QTest.keyClick(widget, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)


def last_two(shown: CaptionWindow):
    lines = [line for line, _, _ in shown.canvas.placed]
    return lines[-2], lines[-1]


def test_caption_drag_copies_the_wrapped_bilingual_partial_range(
    windows: CaptionWindows, caplog: pytest.LogCaptureFixture
) -> None:
    """A deliberate cross-caption gesture copies exactly what is highlighted."""
    caplog.set_level(logging.DEBUG)
    shown = windows.windows["app"]
    shown.resize(260, 600)  # supported responsive layout; forces visible wrapping
    QApplication.processEvents()
    shown.canvas.repaint()
    first, second = last_two(shown)
    first_layout = next(
        laid for line, laid, _ in shown.canvas.placed if line.key == first.key
    )
    assert any(row.visual_line > 0 for row in first_layout.rows)

    # Partial endpoints span wrapped original text, its translation, and the next
    # original. The opposite direction complements the transcript journey below.
    start = point(shown, first.key, ORIGINAL, 1)
    end = point(shown, second.key, ORIGINAL, 2)
    drag(shown, start, end)
    expected = (
        "的电脑又卡了，我得重新启动。\n"
        "My computer froze again, I have to restart it.\n"
        "这个游"
    )
    assert shown.held.text() == expected
    assert shown.held.watching
    assert not card(windows).pinned  # dragging is selection, not lookup

    QGuiApplication.clipboard().setText(UNTOUCHED)
    ctrl_c(shown)
    assert QGuiApplication.clipboard().text() == expected
    assert expected not in caplog.text
    assert "我的电脑又卡了" not in caplog.text


def test_caption_selection_survives_change_then_real_inputs_clear_it(
    windows: CaptionWindows, keys: Keys
) -> None:
    """Arrival/resize preserve the range; Escape, outside click and deactivation clear."""
    shown = windows.windows["app"]
    first, second = last_two(shown)
    start = point(shown, first.key, ORIGINAL, 1)
    end = point(shown, second.key, ORIGINAL, 2)

    def select() -> str:
        drag(shown, start, end)
        assert shown.held.selection is not None
        return shown.held.text()

    selected = select()
    for update in finished_updates(2, start=40):
        windows.apply(update)
    shown.leaveEvent(None)
    shown.resize(700, 440)
    QApplication.processEvents()
    shown.canvas.repaint()
    assert shown.held.text() == selected

    QTest.keyClick(shown, Qt.Key.Key_Escape)
    assert shown.held.selection is None
    select()
    QTest.mouseClick(
        shown,
        Qt.MouseButton.LeftButton,
        pos=QPointF(shown.width() - 30, shown.height() / 2).toPoint(),
    )
    assert shown.held.selection is None

    select()
    keys.held.add("mouse")
    # The input adapter reports a click outside every app window: the supported
    # deactivation route used while a game or another application owns focus.
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            "polyglotic_desktop.ui_next.render.caption_selection.QCursor.pos",
            lambda: shown.geometry().bottomRight() + QPointF(300, 300).toPoint(),
        )
        shown.held._look_at_keys()
    assert shown.held.selection is None


def test_caption_click_double_click_and_window_drag_remain_distinct(
    windows: CaptionWindows, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ordinary click looks up, double-click selects once, and blank chrome moves."""
    shown = windows.windows["app"]
    shared = card(windows)
    told = pinned_lookups(shared, monkeypatch)
    _, word = find(shown, "游戏的")

    QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=word.toPoint())
    assert shared.pinned and shared.model.word == "游戏"
    assert shown.held.selection is None

    double_click(shown, word)
    assert shown.held.text() == "游戏"
    assert told == [True, True]  # one lookup for each deliberate gesture

    blank = QPointF(shown.width() - 35, shown.height() / 2)
    QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=blank.toPoint())
    assert shown._drag is not None and shown._selecting is None
    QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=blank.toPoint())

    # Movement below the drag threshold is still the normal click route.
    _, another = find(shown, "电脑")
    QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=another.toPoint())
    QTest.mouseMove(
        shown,
        (another + QPointF(drag_distance() - 2, 0)).toPoint(),
    )
    QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=another.toPoint())
    assert shared.pinned and shared.model.word == "电脑"


def test_caption_strip_keeps_double_click_off_the_last_painted_word(
    windows: CaptionWindows,
) -> None:
    shown = windows.windows["app"]
    _, word = find(shown, "游戏的")
    # Deliver a click after the strip covers a word and before the canvas paints again.
    shown.band.move(0, round(word.y()) - shown.band.height() // 2)
    shown.band.show()
    assert shown.band.geometry().contains(word.toPoint())
    assert shown.canvas.hit(word) is not None
    QApplication.sendEvent(
        shown,
        QMouseEvent(
            QEvent.Type.MouseButtonDblClick,
            word,
            shown.mapToGlobal(word),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    assert not shown.hasSelectedText()
    assert shown._drag is not None and not shown._drag.edges
    QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=word.toPoint())


def test_transcript_reverse_drag_copies_exact_text_without_logging_or_lookup(
    both: tuple[CaptionWindows, Transcripts],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The transcript's real reverse drag and keyboard Copy agree on the range."""
    caplog.set_level(logging.DEBUG)
    windows_, transcripts = both
    shown: CaptionLineCanvas = listed(transcripts)
    _, early = find_in_transcript(shown, "电脑")
    _, late = find_in_transcript(shown, "游戏")

    # Reverse direction complements the forward live-caption gesture.
    transcript_mouse(shown, QEvent.Type.MouseButtonPress, late)
    transcript_mouse(shown, QEvent.Type.MouseMove, (late + early) / 2)
    transcript_mouse(shown, QEvent.Type.MouseMove, early)
    transcript_mouse(shown, QEvent.Type.MouseButtonRelease, early)
    selected = shown.selectedText()
    assert selected == (
        "电脑又卡了，\nMy computer froze again,\n我得重新启动。\n"
        "I have to restart it.\n这个"
    )
    assert "\n" in selected and not card(windows_).pinned

    QGuiApplication.clipboard().setText(UNTOUCHED)
    press_copy(shown)
    assert QGuiApplication.clipboard().text() == selected
    assert selected not in caplog.text
    assert "电脑" not in caplog.text and "游戏" not in caplog.text

    # A subsequent real click clears selection and retains lookup behavior.
    transcript_mouse(shown, QEvent.Type.MouseButtonPress, late)
    transcript_mouse(shown, QEvent.Type.MouseButtonRelease, late)
    assert card(windows_).pinned and not shown.hasSelectedText()
