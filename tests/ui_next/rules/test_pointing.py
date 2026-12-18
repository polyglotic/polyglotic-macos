"""The pointing family's rules, exercised on real offscreen windows.

These tests distinguish points on glyphs from gaps and chrome, and exercise
the complete press/move/release path.  Each rule also has a deliberately
planted fault which demonstrates that its pin can fail.
"""

from unittest.mock import patch

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QCursor, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.sandbox.test_caption_selection_journeys import SAID, drag, last_two, point
from tests.ui_next.test_lookup_card import (
    card,
    find,
    keys,
    mouse,
    problem,
    window,
    windows,
)
from tools.scene_replay import drive, plants, properties, streams
from tools.scene_replay.rulebook import breaks, pins

from polyglotic_desktop.ui_next.caption.interactions import visible_save_strip
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.resize_handle import CURSORS
from polyglotic_desktop.ui_next.views.placement import Edge

__all__ = ["keys", "problem", "windows"]


@pins("pointing.only-ink-is-a-word")
def test_a_word_hits_but_the_gap_beside_it_does_not(windows: CaptionWindows) -> None:
    shown = window(windows)
    word, at = find(shown, "电脑")
    assert shown._marked_at(at) == word
    assert shown._marked_at(QPointF(shown.width() - 40, at.y())) is None


@breaks("pointing.only-ink-is-a-word")
def test_a_planted_wordless_hit_test_is_seen(windows: CaptionWindows) -> None:
    shown = window(windows)
    _, at = find(shown, "电脑")
    with patch.object(shown.canvas, "hit", return_value=None):
        assert shown._marked_at(at) is None


@pins("pointing.hover-lights-one-word")
def test_hover_lights_exactly_the_word_under_the_pointer(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    word, at = find(shown, "电脑")
    mouse(shown, "move", at, held=False)
    assert shown.canvas.hovered == word
    mouse(shown, "move", QPointF(shown.width() - 40, at.y()), held=False)
    assert shown.canvas.hovered is None


@breaks("pointing.hover-lights-one-word")
def test_a_hover_that_keeps_the_previous_word_is_seen(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    word, at = find(shown, "电脑")
    mouse(shown, "move", at, held=False)
    with patch.object(shown, "_hover"):
        mouse(shown, "move", QPointF(shown.width() - 40, at.y()), held=False)
    assert shown.canvas.hovered == word


@pins("pointing.a-drag-selects-across-rows")
def test_a_drag_selects_in_reading_order_across_caption_rows(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    first, second = last_two(shown)
    drag(shown, point(shown, first.key, SAID, 0), point(shown, second.key, SAID, 1))
    selected = shown.held.selection
    assert selected is not None
    assert shown.held.text().splitlines() == [
        "我的电脑又卡了，我得重新启动。",
        "My computer froze again, I have to restart it.",
        "这个",
    ]


@breaks("pointing.a-drag-selects-across-rows")
def test_a_planted_click_instead_of_a_drag_is_seen(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    first, _ = last_two(shown)
    at = point(shown, first.key, SAID, 0)
    mouse(shown, "press", at)
    mouse(shown, "release", at)
    assert shown.held.selection is None


@pins("pointing.click-looks-up-drag-selects")
def test_click_looks_up_the_word_while_drag_selects_the_phrase(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    _, at = find(shown, "电脑")
    mouse(shown, "press", at)
    mouse(shown, "release", at)
    assert card(windows).pinned
    _, end = find(shown, "很漂亮")
    drag(shown, at, end)
    assert shown.held.selection is not None


@breaks("pointing.click-looks-up-drag-selects")
def test_a_planted_missing_release_does_not_look_up(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    _, at = find(shown, "电脑")
    mouse(shown, "press", at)
    assert not card(windows).pinned


@pins("pointing.blank-moves-edge-resizes")
def test_blank_space_moves_the_window_and_its_edge_resizes_it(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    shown.setGeometry(100, 100, 700, 300)
    blank = QPoint(shown.width() - 40, shown.height() // 2)
    QTest.mouseMove(shown, blank)
    assert shown.cursor().shape() == Qt.CursorShape.ArrowCursor
    QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=blank)
    assert shown._drag is not None and not shown._drag.edges
    assert shown.cursor().shape() == Qt.CursorShape.SizeAllCursor
    QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=blank)
    assert shown.cursor().shape() == Qt.CursorShape.ArrowCursor
    edge = QPointF(shown.width() - 1, shown.height() - 1)
    mouse(shown, "press", edge)
    assert shown._drag is not None and shown._drag.edges
    mouse(shown, "release", edge)


@pytest.mark.parametrize(
    "gesture",
    ["within", "across", "outside", "gap", "click", "move", "resize"],
)
@pins("pointing.completed-gestures-restore-the-pointer")
def test_every_gesture_restores_pointer_hit_testing(
    windows: CaptionWindows, gesture: str
) -> None:
    """A completed gesture clears selection hover and cursor state."""
    shown = window(windows)
    QApplication.processEvents()
    shown.canvas.repaint()

    first, second = last_two(shown)
    start = point(shown, first.key, SAID, 0) + QPointF(shown.canvas.pos())
    same = point(shown, first.key, SAID, 3) + QPointF(shown.canvas.pos())
    across = point(shown, second.key, SAID, 1) + QPointF(shown.canvas.pos())
    gap = QPointF(shown.canvas.x() + shown.canvas.width() - 40, shown.height() / 2)
    edge = QPointF(shown.width() - 1, shown.height() - 1)

    released = same
    released_word = None
    if gesture == "within":
        QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=start.toPoint())
        QTest.mouseMove(shown, same.toPoint())
        QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=same.toPoint())
        released_word = shown._marked_at(same)
    elif gesture == "across":
        QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=start.toPoint())
        QTest.mouseMove(shown, across.toPoint())
        QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=across.toPoint())
        released = across
        released_word = shown._marked_at(across)
    elif gesture == "outside":
        outside = QPoint(-20, shown.height() + 20)
        QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=start.toPoint())
        QTest.mouseMove(shown, outside)
        QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=outside)
        released = QPointF(outside)
    elif gesture == "click":
        QTest.mouseClick(shown, Qt.MouseButton.LeftButton, pos=start.toPoint())
        released = start
        released_word = shown._marked_at(start)
    else:
        origin = edge if gesture == "resize" else gap
        delta = QPointF(-8, -8) if gesture == "resize" else QPointF(8, 8)
        released = origin + delta
        QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=origin.toPoint())
        QTest.mouseMove(shown, released.toPoint())
        QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=released.toPoint())

    # This is the release re-hit-test itself: no corrective mouse move first.
    # QTest delivers standalone Qt widget events here; native/host-owned moves
    # are deliberately not claimed by this offscreen test.
    if visible_save_strip(shown) is not None:
        assert shown.canvas.hovered is None
        assert shown.cursor().shape() == Qt.CursorShape.ArrowCursor
        shown.close_save_strip()
    elif released_word is not None:
        assert shown.canvas.hovered == released_word
        assert shown.cursor().shape() == Qt.CursorShape.PointingHandCursor
    elif shown.rect().contains(released.toPoint()):
        assert shown.canvas.hovered is None
        expected_cursor = (
            CURSORS[Edge.RIGHT | Edge.BOTTOM]
            if gesture == "resize"
            else Qt.CursorShape.ArrowCursor
        )
        assert shown.cursor().shape() == expected_cursor
    else:
        assert shown.canvas.hovered is None
        assert shown.cursor().shape() == Qt.CursorShape.ArrowCursor

    # A subsequent background and edge press prove neither move nor resize
    # ownership remained stuck after release.
    background = QPointF(
        shown.canvas.x() + shown.canvas.width() - 40, shown.height() / 2
    )
    QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=background.toPoint())
    assert shown._drag is not None and not shown._drag.edges
    QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=background.toPoint())
    next_edge = QPointF(shown.width() - 1, shown.height() - 1)
    QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=next_edge.toPoint())
    assert shown._drag is not None and shown._drag.edges
    QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=next_edge.toPoint())

    # Recompute after a move/resize. Hover must track the glyph at the pointer,
    # and only the edge may retain its resize cursor.
    expected, word = find(shown, "电脑")
    word += QPointF(shown.canvas.pos())
    QTest.mouseMove(shown, word.toPoint())
    assert shown.canvas.hovered == expected
    assert shown.cursor().shape() == Qt.CursorShape.PointingHandCursor
    ordinary = QPoint(shown.canvas.x() + shown.canvas.width() - 40, shown.height() // 2)
    QTest.mouseMove(shown, ordinary)
    assert shown.cursor().shape() == Qt.CursorShape.ArrowCursor
    bottom_right = QPoint(shown.width() - 1, shown.height() - 1)
    QTest.mouseMove(shown, bottom_right)
    assert shown.cursor().shape() == CURSORS[Edge.RIGHT | Edge.BOTTOM]


@breaks("movement.words-never-fall")
def test_joined_narrow_replay_isolated_from_preceding_test_state(
    neutral_cursor_position: QPoint, windows: CaptionWindows
) -> None:
    """A parked cursor lets the joined replay see the planted fall."""
    assert QCursor.pos() == neutral_cursor_position
    test_every_gesture_restores_pointer_hit_testing(windows, "move")
    QCursor.setPos(neutral_cursor_position)

    clean = list(
        drive.play(
            streams.load("rules/revised-shorter"),
            drive.Setup.named("joined+narrow"),
        )
    )
    assert properties.never_fall(clean) == []

    with plants.planted("fall"):
        planted = list(
            drive.play(
                streams.load("rules/revised-shorter"),
                drive.Setup.named("joined+narrow"),
            )
        )
    broken = properties.never_fall(planted)
    assert broken, "a planted 3 px fall after a pointer move went unseen"
    assert "fell" in broken[0].what


@breaks("pointing.completed-gestures-restore-the-pointer")
def test_a_planted_stale_release_cursor_is_seen(windows: CaptionWindows) -> None:
    """The old release path leaves no hover beneath its pointing cursor."""
    shown = window(windows)
    first, _ = last_two(shown)
    start = point(shown, first.key, SAID, 0)
    end = point(shown, first.key, SAID, 3)
    QTest.mousePress(shown, Qt.MouseButton.LeftButton, pos=start.toPoint())
    QTest.mouseMove(shown, end.toPoint())
    with patch.object(shown, "_restore_pointer_after_gesture"):
        QTest.mouseRelease(shown, Qt.MouseButton.LeftButton, pos=end.toPoint())
    assert shown.canvas.hovered is None
    assert shown.cursor().shape() == Qt.CursorShape.IBeamCursor


@breaks("pointing.blank-moves-edge-resizes")
def test_a_planted_locked_window_takes_neither_drag(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    shown.set_locked(True)
    mouse(shown, "press", QPointF(shown.width() - 1, shown.height() - 1))
    assert shown._drag is None


@pins("pointing.a-pointer-move-cannot-continue-a-lost-drag")
def test_a_pointer_move_with_no_button_ends_a_lost_drag(
    windows: CaptionWindows,
) -> None:
    shown = window(windows)
    corner = QPointF(shown.width() - 1, shown.height() - 1)
    mouse(shown, "press", corner)
    event = QMouseEvent(
        QMouseEvent.Type.MouseMove,
        corner + QPointF(100, 100),
        shown.mapToGlobal((corner + QPointF(100, 100)).toPoint()),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    shown.mouseMoveEvent(event)
    assert shown._drag is None


@breaks("pointing.a-pointer-move-cannot-continue-a-lost-drag")
def test_the_old_lost_drag_fault_is_seen(windows: CaptionWindows) -> None:
    shown = window(windows)
    corner = QPointF(shown.width() - 1, shown.height() - 1)
    mouse(shown, "press", corner)
    with patch.object(CaptionWindow, "mouseReleaseEvent"):
        event = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            corner,
            shown.mapToGlobal(corner.toPoint()),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        shown.mouseMoveEvent(event)
    assert shown._drag is not None
