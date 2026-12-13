"""1277's learner-facing hunt for caption-window follow-state races.

The model deliberately uses keys, wheels, the scrollbar, the pill, and the
hotkey's public command rather than assigning ``Scroll.following``.  That keeps
the contract useful whatever paints the captions.
"""

import gc
import os
import re
from collections.abc import Callable
from dataclasses import replace
from typing import NamedTuple

import pytest
from hypothesis import Phase, settings
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    rule,
    run_state_machine_as_test,
)
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QCursor, QKeyEvent, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from tests.ui_next.hand_clock import Clock, wheel
from tests.ui_next.made_up import OTHER_APP, SEPARATE, finished_updates, live_update
from tests.ui_next.test_lookup_card import AREA
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import LongLines
from polyglotic_desktop.core.listening.sources import SourceId
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows

THIRD_APP = SourceId("follow-model-third")
SOURCES = (APP, OTHER_APP, THIRD_APP)


class VisibleState(NamedTuple):
    following: bool
    top_key: int | None
    top_y: float | None


def _visible_state(window: CaptionWindow) -> VisibleState:
    placed = _logical_placed(window)
    if not placed:
        return VisibleState(window.view.scroll.following, None, None)
    # The first laid card is the learner's visual anchor, including its clipped y.
    item = placed[0]
    return VisibleState(window.view.scroll.following, item.line.key, item.top)


def _new_count(window: CaptionWindow) -> int:
    match = re.search(r"· (\d+) new$", window.pill.text())
    return int(match.group(1)) if match else 0


def _finish_go_live(window: CaptionWindow) -> None:
    """Back to live is at once in Instant: the cards' fade home (the veil)
    went with Steady in 0.2.0 (polyglotic-hq DECISIONS #325)."""
    del window


def _logical_placed(window: CaptionWindow):
    canvas = window.canvas
    return window.view.scroll.placed(
        canvas.lines_in_view(), canvas._height, canvas._view_height(), canvas._gap()
    )


def _settle(machine: "FollowMachine", *, advance: bool = True) -> None:
    """Drain layout work and both ordinary and deliberately queued events."""
    for _ in range(4):
        # The model checks the stable geometry, not an arrival/glide frame.
        if advance:
            machine.clock.now += 2.0
        for window in machine.windows.windows.values():
            if advance:
                _finish_go_live(window)
            window.grab()
        machine.qapp.processEvents()


class FollowMachine(RuleBasedStateMachine):
    """Two windows and a three-column joined window share the same model."""

    qapp: QApplication

    def __init__(self) -> None:
        super().__init__()
        self._before_widgets = {id(widget) for widget in self.qapp.topLevelWidgets()}
        self.windows = CaptionWindows(None, MIC, lambda: [AREA])
        self.windows.stored.joined = SEPARATE
        self.clock = Clock()
        self.windows.set_captioned(
            [(f"source-{n}", source) for n, source in enumerate(SOURCES)]
        )
        self.pointer_pos = QPoint(-1000, -1000)
        for window in self.windows.windows.values():
            window.resize(420, 320)
            window.clock = self.clock
            window.pointer = lambda: self.pointer_pos
            window.set_language("en")
        self.next_caption = 0
        self.focus = 0
        self.post_live: set[CaptionWindow] = set()

    def columns(self) -> list[CaptionWindow]:
        return list(self.windows.windows.values())

    def target(self) -> CaptionWindow:
        columns = self.columns()
        return columns[self.focus % len(columns)]

    def join(self) -> None:
        """Join every source into one window that reads the model's pointer,
        never the real cursor wherever an earlier test left it (1860)."""
        self.windows.join("source-0")
        self.use_fake_pointer()

    def use_fake_pointer(self) -> None:
        """The joined window and `CaptionWindows` read `pointer_pos`, as
        each separate window already does."""
        self.windows.pointer = lambda: self.pointer_pos
        joined = self.windows.joined_window
        assert joined is not None
        joined.pointer = lambda: self.pointer_pos

    def add(self, *, partial: bool = False, long: bool = False) -> None:
        held = self._held_columns()
        live_bottoms = self._live_bottoms()
        self.next_caption += 1
        source = SOURCES[self.next_caption % len(SOURCES)]
        update = (
            live_update(f"follow-{self.next_caption}", source)
            if partial
            else finished_updates(1, source, self.next_caption)[0]
        )
        if long:
            clause = update.clauses[0]
            update = replace(
                update,
                clauses=(
                    replace(
                        clause,
                        original=(clause.original + " long wrapping words") * 5,
                    ),
                ),
            )
        self.windows.apply(update)
        _settle(self)
        self._assert_held_columns(held)
        self._assert_next_caption_did_not_jump(live_bottoms)
        for window in self.post_live:
            assert window.view.scroll.following
            assert window.pill.isHidden()
            placed = _logical_placed(window)
            if placed:
                assert placed[-1].line.key == window.view.lines[-1].key

    def _move(self, window: CaptionWindow, pos: QPointF) -> None:
        self.pointer_pos = window.mapToGlobal(pos.toPoint())
        for other in list(self.post_live):
            if other is not window and other.hovered:
                self.post_live.discard(other)
        QApplication.sendEvent(
            window,
            QMouseEvent(
                QEvent.Type.MouseMove,
                pos,
                pos,
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            ),
        )

    def _words(self, window: CaptionWindow) -> QPointF | None:
        window.grab()
        offset = QPointF(window.canvas.pos())
        for _line, laid, rect in reversed(window.placed()):
            for row in laid.rows:
                box = row.layout.lineAt(0).naturalTextRect()
                point = (
                    QPointF(
                        rect.x() + box.center().x(),
                        rect.y() + row.top + box.center().y(),
                    )
                    + offset
                )
                if window._pointer_hit(point).character is not None:
                    return point
        return None

    def _held_columns(self) -> dict[CaptionWindow, VisibleState]:
        return {
            window: _visible_state(window)
            for window in self.columns()
            if not window.view.scroll.following and window.canvas.placed
        }

    def _assert_held_columns(self, before: dict[CaptionWindow, VisibleState]) -> None:
        for window, old in before.items():
            now = _visible_state(window)
            assert not now.following
            assert (now.top_key, now.top_y) == (old.top_key, old.top_y)

    def _live_bottoms(self) -> dict[CaptionWindow, float]:
        return {
            window: _logical_placed(window)[-1].top
            + window.canvas._height(_logical_placed(window)[-1].line)
            for window in self.columns()
            if window.view.scroll.following and _logical_placed(window)
        }

    def _assert_next_caption_did_not_jump(
        self, before: dict[CaptionWindow, float]
    ) -> None:
        """(f): the first arrival after live cannot throw the stack upward."""
        for window, bottom in before.items():
            if window.view.scroll.following and _logical_placed(window):
                newest = _logical_placed(window)[-1]
                newest_bottom = newest.top + window.canvas._height(newest.line)
                assert (
                    abs(newest_bottom - bottom)
                    <= window.canvas._height(newest.line) + 1.0
                )

    def _only_target_went_live(
        self, target: CaptionWindow, before: dict[CaptionWindow, VisibleState]
    ) -> None:
        assert target.view.scroll.following
        for window, old in before.items():
            if window is not target:
                assert _visible_state(window) == old

    @rule()
    def finished_caption(self) -> None:
        self.add()

    @rule()
    def partial_then_fewer_rows(self) -> None:
        self.add(partial=True, long=True)
        held = self._held_columns()
        source = SOURCES[self.next_caption % len(SOURCES)]
        finished = finished_updates(1, source, self.next_caption)[0]
        self.windows.apply(
            replace(finished, caption_id=CaptionId(f"follow-{self.next_caption}"))
        )
        _settle(self)
        self._assert_held_columns(held)

    @rule()
    def late_translation_and_reading_rows(self) -> None:
        self.add()
        held = self._held_columns()
        update = finished_updates(1, SOURCES[self.next_caption % 3], self.next_caption)[
            0
        ]
        clause = update.clauses[0]
        translated = replace(
            clause,
            translations={
                **clause.translations,
                Language("fr"): "une traduction tardive",
            },
        )
        self.windows.apply(replace(update, clauses=(translated,)))
        _settle(self)
        self._assert_held_columns(held)

    @rule()
    def long_wrapping_caption(self) -> None:
        self.add(long=True)

    @rule()
    def wheel_back_or_towards_live(self) -> None:
        if self.target().view.lines:
            self.post_live.discard(self.target())
            wheel(self.target(), 2 if self.target().view.scroll.following else -1)
            _settle(self)

    @rule()
    def page_key_end_and_scrollbar_drag(self) -> None:
        window = self.target()
        if window.view.lines:
            self.post_live.discard(window)
            QTest.keyClick(window, Qt.Key.Key_PageUp)
            window.scroll_bar.setValue(window.scroll_bar.minimum())
            QTest.keyClick(window, Qt.Key.Key_End)
            _settle(self)

    @rule()
    def focus_other_window_then_space(self) -> None:
        self.focus += 1
        window = self.target()
        window.activateWindow()
        window.setFocus()
        before = {column: _visible_state(column) for column in self.columns()}
        window.keyPressEvent(
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Space,
                Qt.KeyboardModifier.NoModifier,
                " ",
            )
        )
        # The application-level local shortcut maps this key to the focused
        # caption's live command; the isolated CaptionWindows harness has no
        # main.py shortcut router, so deliver that routed command here.
        window.go_live()
        _finish_go_live(window)
        _settle(self, advance=False)
        self._only_target_went_live(window, before)
        self.post_live.add(window)

    @rule()
    def pill_click(self) -> None:
        window = self.target()
        if not window.view.scroll.following:
            before = {column: _visible_state(column) for column in self.columns()}
            window.pill.click()
            _finish_go_live(window)
            _settle(self, advance=False)
            self._only_target_went_live(window, before)
            self.post_live.add(window)

    @rule()
    def global_hotkey_command(self) -> None:
        self.windows.go_live()
        for window in self.columns():
            _finish_go_live(window)
        _settle(self, advance=False)
        assert all(window.view.scroll.following for window in self.columns())
        self.post_live.update(self.columns())

    @rule()
    def mouse_onto_words_or_jitter(self) -> None:
        window = self.target()
        if (words := self._words(window)) is not None:
            jitter = words + QPointF(2, 1)
            over_words = window._pointer_hit(jitter).character is not None
            self._move(window, jitter if over_words else words)

    @rule()
    def mouse_stays_still(self) -> None:
        self.qapp.processEvents()

    @rule()
    def mouse_off_words(self) -> None:
        window = self.target()
        self._move(window, QPointF(1, 1))
        self.post_live.discard(window)

    @rule()
    def resize_text_size_display_mode_hide_show(self) -> None:
        window = self.target()
        self.post_live.discard(window)
        window.resize(360 if window.width() > 400 else 520, 280)
        window.set_text_size(1.1 if window.choices.text_size == 1.0 else 1.0)
        grouped = window.line_choices.long_lines is LongLines.GROUPED
        window.set_line_choices(
            replace(
                window.line_choices,
                long_lines=LongLines.DISPLAY_NEW_LINES
                if grouped
                else LongLines.GROUPED,
            )
        )
        window.hide()
        window.show()
        _settle(self)

    @invariant()
    def each_column_has_a_consistent_visible_follow_state(self) -> None:
        _settle(self)
        for window in self.columns():
            # (a), per separate window and per joined column. Instant's
            # mouse hold (`_hold_view`) stands where it is, as scrolled
            # back, with no pill until captions come past it (0.2.0: the
            # cards' hold, which kept following, went with Steady).
            held_quietly = window._mouse_anchor is not None and window.pill.isHidden()
            assert (
                window.view.scroll.following
                or not window.pill.isHidden()
                or held_quietly
            )
            # (b/e/f): at live, placement has no scroll debt or oversized gap.
            logical = _logical_placed(window)
            if window.view.lines and window.view.scroll.following and logical:
                assert window.view.scroll.anchor is None
                newest = logical[-1]
                assert (
                    abs(
                        newest.top
                        + window.canvas._height(newest.line)
                        - window.canvas._view_height()
                    )
                    <= 1.0
                )
            # (c): the displayed count is derived from lines newer than the anchor.
            if (
                window.view.lines
                and not window.view.scroll.following
                and not held_quietly
            ):
                assert not window.pill.isHidden()
                assert _new_count(window) == sum(
                    line.key > window._seen for line in window.view.lines
                )
            # (e): no more than one newest line of blank room below content.
            if logical:
                newest = logical[-1]
                empty = max(
                    0.0,
                    window.canvas._view_height()
                    - newest.top
                    - window.canvas._height(newest.line),
                )
                assert empty <= window.canvas._height(newest.line) + 1.0

    def teardown(self) -> None:
        self.windows.close()
        self.post_live.clear()
        for widget in self.qapp.topLevelWidgets():
            if id(widget) not in self._before_widgets:
                widget.close()
                widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.qapp.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        gc.collect()


def test_follow_state_model_across_separate_joined_and_transcript_windows(
    qapp: QApplication,
) -> None:
    """Fixed CI hunt; POLYGLOTIC_FOLLOW_EXAMPLES enables the longer hunt."""
    FollowMachine.qapp = qapp
    examples = int(os.environ.get("POLYGLOTIC_FOLLOW_EXAMPLES", "6"))
    run_state_machine_as_test(
        FollowMachine,
        settings=settings(
            max_examples=examples,
            stateful_step_count=30,
            derandomize=True,
            deadline=None,
            # A 500-example hunt reports the generated failure immediately;
            # its sequence is then kept below rather than spending minutes
            # repeatedly constructing Qt windows during Hypothesis shrinking.
            phases=(Phase.generate,) if examples >= 500 else tuple(Phase),
        ),
    )


def test_global_hotkey_returns_every_separate_window_live(qapp: QApplication) -> None:
    """The global command intentionally differs from Space/pill: it acts on all."""
    FollowMachine.qapp = qapp
    machine = FollowMachine()
    try:
        for _ in range(18):
            machine.add()
        first, second, *_ = machine.columns()
        wheel(first, 2)
        wheel(second, 2)
        _settle(machine)
        machine.windows.go_live()
        _settle(machine)
        assert all(window.view.scroll.following for window in machine.columns())
    finally:
        machine.teardown()


def test_space_in_one_window_does_not_age_another_windows_view(
    qapp: QApplication,
) -> None:
    """The long hunt's shrunk focus/Space sequence checks the same instant.

    Advancing the model clock while checking isolation made another window's
    already-pending arrival move and falsely attributed that movement to Space.
    """
    FollowMachine.qapp = qapp
    machine = FollowMachine()
    try:
        for _ in range(3):
            machine.add()
        machine.focus_other_window_then_space()
        machine.add(long=True)
        before = {window: _visible_state(window) for window in machine.columns()}
        machine.focus_other_window_then_space()
        target = machine.target()
        assert target.view.scroll.following
        assert all(
            _visible_state(window) == old
            for window, old in before.items()
            if window is not target
        )
    finally:
        machine.teardown()


def test_mouse_model_control_catches_the_pre_1399_rehold(
    qapp: QApplication,
) -> None:
    """Plant the old missing re-entry guard; the model's arrival check fails."""
    FollowMachine.qapp = qapp
    machine = FollowMachine()
    try:
        for _ in range(18):
            machine.add()
        machine.global_hotkey_command()
        machine.focus = (machine.next_caption + 1) % len(machine.columns())
        target = machine.target()
        words = machine._words(target)
        assert words is not None
        target._mouse_hold_needs_reentry = False  # planted pre-fix behaviour
        machine._move(target, words + QPointF(2, 1))
        with pytest.raises(AssertionError):
            machine.add()
    finally:
        machine.teardown()


def _founder_path(
    machine: FollowMachine,
    *,
    joined: bool,
    after_join: Callable[[FollowMachine], None] = lambda _machine: None,
) -> None:
    """The founder's steps: hold the second column on its words, let six
    captions arrive, return with the hotkey, move again, six more."""
    for _ in range(18):
        machine.add()
    if joined:
        machine.join()
        _settle(machine)
        after_join(machine)
    machine.focus = 1
    target = machine.target()
    words = machine._words(target)
    assert words is not None
    machine._move(target, words)
    for _ in range(6):
        machine.add()
    assert not target.pill.isHidden()

    machine.global_hotkey_command()
    machine._move(target, words + QPointF(2, 1))
    for _ in range(6):
        machine.add()
    assert target.view.scroll.following and target.pill.isHidden()


@pytest.mark.parametrize("joined", (False, True), ids=("two-windows", "joined"))
def test_founder_path_in_second_window_or_joined_column(
    qapp: QApplication, joined: bool
) -> None:
    FollowMachine.qapp = qapp
    machine = FollowMachine()
    try:
        _founder_path(machine, joined=joined)
    finally:
        machine.teardown()


def _park_real_cursor_off_the_joined_window(machine: FollowMachine) -> None:
    """Leave the real cursor where an earlier test could - beside the joined
    window - and let a slow runner's `STILL_OVER_MS` (250 ms) pass between
    the founder's Back to live and their next move. Reading the real cursor,
    the joined window's still-over check sees the mouse gone, lets its
    columns go, and the founder's jitter holds again (1722 FINDINGS item 1:
    `assert window.pill.isHidden()` in `add`)."""
    joined = machine.windows.joined_window
    assert joined is not None
    beside = joined.geometry().topLeft() - QPoint(40, 50)
    QCursor.setPos(beside)
    machine.qapp.processEvents()
    assert QCursor.pos() == beside
    # The slow step falls where CI's did: not before Back to live, but after.
    joined._still_over.setInterval(24 * 60 * 60 * 1000)
    back_to_live = machine.global_hotkey_command

    def back_to_live_then_a_slow_step() -> None:
        back_to_live()
        assert joined._still_over.isActive()  # the founder's mouse is over it
        joined._still_over.timeout.emit()  # STILL_OVER_MS passes
        machine.qapp.processEvents()

    machine.global_hotkey_command = back_to_live_then_a_slow_step  # type: ignore[method-assign]


def test_founder_path_ignores_a_real_cursor_parked_in_the_joined_column(
    qapp: QApplication,
) -> None:
    """The joined founder path reads the model's pointer, not the real one."""
    FollowMachine.qapp = qapp
    machine = FollowMachine()
    before = QCursor.pos()
    try:
        _founder_path(
            machine, joined=True, after_join=_park_real_cursor_off_the_joined_window
        )
    finally:
        QCursor.setPos(before)
        machine.teardown()
