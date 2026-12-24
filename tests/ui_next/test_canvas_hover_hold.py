"""Caption holds and repaint requests with a clock and an in-memory paint surface."""

import sys
from collections.abc import Callable
from dataclasses import dataclass
from importlib.util import find_spec, module_from_spec
from itertools import pairwise
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest
from tests.ui_next.test_caption_viewport import FakeLaid, FakeRow, _line

from polyglotic_desktop import ui_next
from polyglotic_desktop.ui_next import caption, kit, render
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.scroll import Anchor, Scroll


def _load(name: str) -> ModuleType:
    # Load private copies so the stand-ins never replace the suite's real widgets.
    spec = find_spec(f"{ui_next.__name__}.{name}")
    assert spec and spec.loader
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Widget:
    def __init__(self, parent: object) -> None:
        self.setAttribute = Mock()
        self.update = Mock()
        self.height = lambda: 208
        self.width = lambda: 400
        self.font = Mock()
        self.size = lambda: (400, 208)
        self.rect = lambda: "whole"
        self.isVisible = lambda: True
        self.mapToGlobal = Mock(return_value=SimpleNamespace(y=lambda: 0))


def _rect(*args: Any) -> MagicMock:
    rect = MagicMock()
    if len(args) == 4:
        _, top, _, height = args
        rect.topLeft.return_value = SimpleNamespace(y=lambda: top)
        rect.height.return_value = height
        rect.top.return_value = top
        rect.bottom.return_value = top + height
    else:
        rect.contains.return_value = args == ("whole",)
    return rect


@pytest.fixture
def widgets() -> tuple[ModuleType, ModuleType]:
    with pytest.MonkeyPatch.context() as stub:
        core, gui = MagicMock(QObject=object, QBasicTimer=_Widget), MagicMock()
        core.QRectF.side_effect = _rect
        core.QPointF.side_effect = lambda x, y: SimpleNamespace(
            x=lambda: x, y=lambda: y
        )
        gui.QRegion.side_effect = lambda rect: rect
        stub.setitem(sys.modules, "PySide6.QtCore", core)
        stub.setitem(sys.modules, "PySide6.QtGui", gui)
        stub.setitem(sys.modules, "PySide6.QtWidgets", MagicMock(QWidget=_Widget))
        for name in (
            "caption.panel_paint",
            "render.caption_layout",
            "render.caption_marks",
            "render.caption_paint",
            "render.caption_selection",
            "selection_reading",
            "render.live_pill",
        ):
            stub.setitem(sys.modules, f"{ui_next.__name__}.{name}", MagicMock())
        for package, name in (
            (render, "caption_selection"),
            (kit, "style"),
            (caption, "gestures"),
            (caption, "panel_paint"),
        ):
            stub.setitem(vars(package), name, MagicMock())
        stub.setitem(vars(ui_next), "canvas_host", _load("canvas_host"))
        stub.setitem(vars(caption), "canvas_layout", _load("caption.canvas_layout"))
        stub.setitem(vars(caption), "canvas_paint", _load("caption.canvas_paint"))
        canvas = _load("caption.canvas")
        canvas.style.px.side_effect = int
        return canvas, _load("caption.scrolling")


@dataclass(frozen=True)
class _Row(FakeRow):
    @property
    def layout(self) -> SimpleNamespace:
        return SimpleNamespace(
            lineCount=lambda: 1,
            lineAt=lambda _: SimpleNamespace(y=lambda: 0),
            boundingRect=lambda: SimpleNamespace(
                top=lambda: 0, bottom=lambda: 30, height=lambda: 30
            ),
        )


class _Window(_Widget):
    """The canvas does its own scrolling, arrival scheduling and page projection."""

    def __init__(self, canvas: ModuleType, scrolling: ModuleType) -> None:
        self.now = 1.0
        self.isVisible = lambda: True
        self.clock = lambda: self.now
        self.size = lambda: (400, 208)
        self.pos = lambda: (0, 0)
        self.choices = SimpleNamespace(translation_size=1.0)
        self.view = SimpleNamespace(
            target=None,
            keep=150,
            lines=[],
            scroll=Scroll(),
            text_size=1.0,
            revision=0,
            retired=(),
        )
        self.opened: list[Callable[[], None]] = []
        self.card = Mock()
        self.card.holds_source.return_value = False
        self.card.opened.connect.side_effect = self.opened.append
        self.canvas = canvas.Canvas(self, self.view, motion_reduced=lambda: False)
        self.canvas.ink.panel = "#000000"
        self.canvas.ink.original.name.return_value = "#ffffff"
        self.canvas.ink.translation.name.return_value = "#ffffff"
        self.canvas.engine.style.caption_gap = 10
        self.canvas._layout.laid_line = self.layout
        self.canvas._paint.paint_frame = lambda painter, **_kw: (
            self.canvas._paint.paint_panel(
                painter, is_high_contrast=False, mark_time=None
            )
        )
        self.canvas._paint.log_paint_failure = self.fail_paint
        self._hold_timer = Mock()
        self._hold_timer.isActive.return_value = False
        self.locked = False
        self.host = self._drag = self._selecting = None
        self._scroll = scrolling.ScrollController(self)
        self._hover_hold = self._scroll.bind_hover_hold()
        self._wake = self._refresh = self._trace_follow = Mock()
        self._follow_live = self._scroll.follow_live
        self.heights: dict[int, float] = {}
        self.clip = float(PAD)
        self.mark_showing = self.hovered = False
        self.band_shown = True
        self.band_bottom = lambda: self.clip - 1
        self.notice_foot = lambda: 0.0
        self.frames = SimpleNamespace(
            age_of=lambda key, now: 0.0,
            correction_colour=Mock(return_value=None),
        )
        self.link_fades = Mock(return_value=None)
        self.word_at = Mock(return_value=None)
        self._saved_occurrences: set[object] = set()
        self.held = SimpleNamespace(selection=None)
        self.inner_sides = Mock()
        self.look = self.bar = self.source = self.label = self.capture_message = Mock()

    def fail_paint(self, error: Exception) -> None:
        raise error

    @property
    def sliding(self) -> bool:
        return self.view.scroll.following

    def layout(self, line: Line) -> FakeLaid:
        return FakeLaid(self.heights[line.key], (_Row(line.rows[0]),))

    def feed(self, *heights: float) -> None:
        self.heights = dict(enumerate(heights, 1))
        self.view.lines = [_line(key) for key in self.heights]
        self.view.revision += 1
        self.canvas.note_arrivals()

    def paint(self, region: str = "whole") -> dict[int, float]:
        bounds = "whole" if region == "hole" else region
        self.canvas.paintEvent(
            SimpleNamespace(rect=lambda: bounds, region=lambda: region)
        )
        return {line.key: rect.top() for line, _, rect in self.canvas.placed}


@pytest.fixture
def window(widgets: tuple[ModuleType, ModuleType]) -> _Window:
    window = _Window(*widgets)
    window.feed()
    window.paint()
    return window


def test_hold_anchor_latches_last_painted_block_instead_of_resting_layout(
    window: _Window, widgets: tuple[ModuleType, ModuleType]
) -> None:
    window.feed(42, 42, 42, 42)
    window.now += 1
    window.paint()
    window.feed(42, 62, 42, 42)
    window.now += 0.1
    window.clip = 52
    drawn = window.paint()
    assert 1 not in drawn and drawn[2] < window.clip < drawn[2] + 30
    assert window.canvas.arriving and 28 < drawn[2] < 48
    window.now += 0.2  # The next frame hasn't painted yet.
    window._scroll.hold_on_words(True)
    assert window.view.scroll.anchor == Anchor(2, drawn[2] - PAD)
    assert not window.canvas.arriving
    window.feed(42, 62, 42, 42, 42)
    window.now += 2
    held = window.paint()
    assert [held[k] for k in (2, 3, 4)] == [drawn[k] for k in (2, 3, 4)]
    assert 5 not in held
    window._hover_hold.let_in()
    assert window.paint()[5] == 152


def test_card_opened_before_paint_acquires_the_first_visible_frame(
    window: _Window,
) -> None:
    window.feed(30, 30)
    window.card.holds_source.return_value = True
    for receive in window.opened:
        receive()
    assert window.view.scroll.following
    window.paint()
    assert window.view.scroll.anchor == Anchor(1, 110)
    window.feed()
    assert window.view.scroll.following and not window._hover_hold.active
    assert window.paint() == {}


def test_no_anchor_without_visible_painted_words(window: _Window) -> None:
    window.feed(30, 30)
    window._hover_hold.hold()
    assert window.view.scroll.following
    window.clip = 194
    window.paint()
    window._hover_hold.hold()
    assert window.view.scroll.following


def test_a_new_revision_cannot_be_held_using_old_hit_regions(window: _Window) -> None:
    window.feed(30, 30)
    window.paint()
    window.view.lines = [_line(1, "changed")]
    window.view.revision += 1
    window.canvas.note_arrivals()
    window._hover_hold.hold()
    assert window.view.scroll.following
    window.paint()
    window._hover_hold.hold()
    assert window._hover_hold.active
    window.view.lines = [_line(1, "revised again")]
    window.view.revision += 1
    window.canvas.note_arrivals()
    window.paint()
    assert window.canvas.placed[0][0].rows[0].text == "revised again"
    window._hover_hold.let_in()
    assert window.view.scroll.following


def test_a_shorter_revision_keeps_the_held_words_at_their_baselines(
    window: _Window,
) -> None:
    window.feed(30, 70)
    before = window.paint()
    window._hover_hold.hold()
    window.heights[2] = 30
    window.view.lines[1] = _line(2, "shorter")
    window.view.revision += 1
    window.canvas.note_arrivals()
    assert window.paint() == before
    assert window.canvas.placed[-1][1].height == 30
    window._hover_hold.let_in()
    assert window.view.scroll.following and window.paint() == before


def test_a_wheel_step_takes_over_from_the_painted_hold(
    window: _Window, widgets: tuple[ModuleType, ModuleType]
) -> None:
    window.feed(42, 42, 42, 42)
    window.paint()
    window.feed(42, 62, 42, 42)
    window.now += 0.1
    window.clip = 52
    drawn = window.paint()
    window._hover_hold.hold()
    window._hover_hold.let_go()
    window._scroll.wheel_scroll(0.25)
    manual = window.view.scroll.anchor
    assert manual == Anchor(1, drawn[2] - PAD + 12 - 52)
    window._hover_hold.let_in()
    assert window.view.scroll.anchor == manual


def test_hold_completes_an_entering_caption_without_dropping_it(
    window: _Window,
) -> None:
    window.feed(30, 30)
    window.paint()
    window.feed(30, 30, 30)
    window.now += 0.1
    assert window.paint()[3] > 164
    assert window.canvas.painted_blocks[3].opacity < 1.0
    window._hover_hold.hold()
    window.now += 5
    assert window.paint()[3] == 164
    assert window.canvas.painted_blocks[3].opacity == 1.0
    assert not window.canvas.arriving


def test_hold_on_arrival_tick_finishes_invisible_entering_caption(
    window: _Window,
) -> None:
    window.feed(30, 30)
    window.paint()
    window.feed(30, 30, 30)
    window.paint()
    assert window.canvas.painted_blocks[3].opacity == 0.0
    window._hover_hold.hold()
    window.now += 5
    assert window.paint()[3] == 164
    assert window.canvas.painted_blocks[3].opacity == 1.0


def test_hold_clips_mid_stack_growth_without_overlapping_below(
    window: _Window,
) -> None:
    window.feed(30, 30, 30)
    window.now += 5
    window.paint()
    window.feed(30, 60, 30)
    window.now += 0.05
    window.paint()
    window._hover_hold.hold()
    window.now += 5
    window.paint()
    placed = sorted(window.canvas.placed, key=lambda item: item[2].top())
    for (_, _, above), (_, _, below) in pairwise(placed):
        assert above.bottom() <= below.top()


@pytest.mark.parametrize("region", ["strip", "hole"])
def test_partial_dirty_rect_triggers_full_repaint_when_line_y_shifts(
    window: _Window, region: str
) -> None:
    window.feed(30, 30)
    window.paint()
    window.feed(30, 30, 30)
    window.now += 0.05
    before = window.paint()
    window.canvas.update.reset_mock()
    window.paint(region)
    window.canvas.update.assert_not_called()
    window.now += 0.1
    painter = window.canvas.engine.paint
    painter.reset_mock()
    partial = window.paint(region)
    window.canvas.update.assert_called_once_with()
    assert partial == before
    assert {
        call.args[1].key: call.args[3].y() for call in painter.call_args_list
    } == before
    window.paint(region)
    window.canvas.update.assert_called_once_with()
    after = window.paint()
    assert after[1] < before[1]
    window.paint(region)
    window.canvas.update.assert_called_once_with()


def test_shrinking_translation_slot_preserves_words_never_fall(window: _Window) -> None:
    canvas = window.canvas
    original = window.layout

    def reserved(line: Line) -> FakeLaid:
        if line.key != 2:
            return original(line)
        slot = canvas._layout.slots.reserve(
            2,
            [(0, "hello")],
            live=False,
            translated=False,
            newest=2,
            now=window.now,
            wait=2.5,
            shared=True,
            height=30,
            room=lambda: 40,
            reduced_motion=False,
        )
        assert slot and slot.height
        return FakeLaid(slot.height, original(line).rows)

    canvas._layout.laid_line = reserved
    window.feed(30, 30)
    window.now += 1
    before = window.paint()
    assert before == {1: 84, 2: 124}
    window.now += 1.8
    canvas._layout.close_translation_gaps()
    assert window.paint() == before
    assert 30 < canvas.placed[-1][1].height < 70
    hold = window._hover_hold
    window.card.holds_source.return_value = True
    for receive in window.opened:
        receive()
    assert hold.active and window.paint() == before
    window.now += 1
    canvas._layout.close_translation_gaps()
    canvas._layout.scroll_bar_metrics()
    assert window.paint() == before
    window.card.holds_source.return_value = False
    hold.let_in()
    assert window.view.scroll.following and window.paint() == before
    assert canvas.placed[-1][1].height == 30
    window.feed(30, 30, 30)
    window.now += 2
    assert window.paint() == {1: 84, 2: 124, 3: 164}
    assert canvas.placed[-1][2].bottom() == 194
