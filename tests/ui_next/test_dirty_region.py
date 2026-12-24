"""Observe delivered caption paints on the private offscreen raster surface."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import pytest
from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    Qt,
    QTimerEvent,
)
from PySide6.QtGui import QImage, QMouseEvent, QPaintEvent, QRegion, qGray
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import chinese_tools
from tests.ui_next.hand_clock import Clock
from tests.ui_next.made_up import EN, ZH, withdrawn
from tests.ui_next.region_trace import (
    Rect,
    Region,
    Turn,
    check_idle,
    check_repair,
    covers,
)
from tests.ui_next.test_caption_window import areas
from tests.ui_next.test_lookup_card import find
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import (
    CaptionKind,
    CaptionUpdate,
    Clause,
)
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_layout import cursor_x
from polyglotic_desktop.ui_next.views.arrivals import FRAME_MS
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
    WindowChoices,
)

# The long first word keeps its final letter clear of the arriving short word.
FIRST = CaptionUpdate(
    CaptionId("first"), APP, CaptionKind.FINISHED, (Clause("MMMMMMMM"),), EN
)
SECOND = CaptionUpdate(
    CaptionId("second"), APP, CaptionKind.FINISHED, (Clause("I"),), EN
)
LETTER = 7
SETTLE = 5.0  # seconds on the hand clock, beyond both the glide and contrast fade
FIRST_FRAME = 0.05  # seconds after the short word arrives
ADVANCE = 0.25  # seconds between two moving frames
type Point = tuple[int, int]
type Pixels = dict[Point, int]
type Hit = tuple[CaptionId, int, float, int] | None


def _rect(box: QRect) -> Rect:
    return box.x(), box.y(), box.width(), box.height()


def _tiles(region: QRegion) -> Region:
    """Export exactly a rectangle or a rectangle minus one rectangular island."""
    bounds = region.boundingRect()
    missing = QRegion(bounds).subtracted(region)
    if missing.isEmpty():
        return (_rect(bounds),)
    hole = missing.boundingRect()
    assert missing == QRegion(hole), "unexpected delivered clip"
    x, y, w, h = _rect(bounds)
    a, b, c, d = _rect(hole)
    return (
        (x, y, w, b - y),
        (x, b, a - x, d),
        (a + c, b, x + w - a - c, d),
        (x, b + d, w, y + h - b - d),
    )


def _dispatch(window: CaptionWindow) -> None:
    # Deliver only posted paint work. A due animation timer cannot rescue the test.
    QCoreApplication.sendPostedEvents(window.canvas, QEvent.Type.UpdateLater.value)
    QCoreApplication.sendPostedEvents(window, QEvent.Type.UpdateRequest.value)


class _Observer(QObject):
    def __init__(self, window: CaptionWindow) -> None:
        super().__init__()
        self.window = window
        self.queued = self.requests = 0
        self.paints: list[QRegion] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self.window.canvas:
            if event.type() == QEvent.Type.UpdateLater:
                self.queued += 1
            elif isinstance(event, QPaintEvent) and len(self.paints) < 2:
                # A second paint already fails the single-paint and idle checks.
                self.paints.append(QRegion(event.region()))
        elif event.type() == QEvent.Type.UpdateRequest:
            self.requests += 1
        return False

    def turn(self, expected: QRegion | None = None) -> Turn:
        _dispatch(self.window)
        if expected is not None:
            assert self.paints == [expected], (
                f"clip lost or coalesced: expected {expected}, delivered {self.paints}"
            )
        result = Turn(self.queued, self.requests, tuple(map(_tiles, self.paints)))
        self.queued = self.requests = 0
        self.paints.clear()
        return result

    def idle(self) -> tuple[Turn, Turn]:
        return self.turn(), self.turn()


@contextmanager
def _scene(
    qapp: QApplication, first: CaptionUpdate = FIRST
) -> Iterator[tuple[CaptionWindow, Clock, _Observer]]:
    assert qapp.platformName() == "offscreen"
    clock = Clock()
    learner = chinese_tools()
    card = LookupCard(learner)
    window = CaptionWindow(
        "app",
        APP,
        WindowChoices(translate_into=ORIGINAL_ONLY, opacity=1.0),
        SourceLabel("Test", "#4dd0e1"),
        CaptionLook(
            background="#000000", opacity=1.0, show_language=False, show_source=False
        ),
        mic=MIC,
        areas=areas,
        learner=learner,
        card=card,
    )
    observer = _Observer(window)
    try:
        window.clock = clock
        window.setGeometry(40, 60, 700, 360)
        window.show()
        assert window.receive(first)
        qapp.processEvents()
        assert window.sliding and window.canvas.isVisible()
        _dispatch(window)
        window.installEventFilter(observer)
        window.canvas.installEventFilter(observer)
        _settle(window, clock, observer)
        # Start every scenario with the first caption fully visible after its fade.
        window.canvas.update()
        observer.turn(QRegion(window.canvas.rect()))
        check_idle(observer.idle())
        yield window, clock, observer
    finally:
        window.canvas.removeEventFilter(observer)
        window.removeEventFilter(observer)
        window.close()
        card.close()
        window.deleteLater()
        card.deleteLater()


def _tick(window: CaptionWindow) -> None:
    timer = window._layout.tick_timer
    assert (
        timer.isActive() and timer.interval() == FRAME_MS and not timer.isSingleShot()
    )
    QCoreApplication.sendEvent(timer, QTimerEvent(timer.timerId()))


def _settle(window: CaptionWindow, clock: Clock, events: _Observer) -> None:
    clock.now += SETTLE
    # The first caption can already be still when the window is exposed.
    if window._layout.tick_timer.isActive():
        _tick(window)
    events.turn()
    assert not window._layout.tick_timer.isActive() and not window.arriving
    check_idle(events.idle())


def _arrivals(window: CaptionWindow, clock: Clock, events: _Observer) -> None:
    start = _row(window)
    assert window.receive(SECOND)
    clock.now += FIRST_FRAME
    _tick(window)
    events.turn(QRegion(window.canvas.rect()))
    assert window.arriving and window._layout.tick_timer.isActive()
    assert _row(window).top <= start.top
    check_idle(events.idle())


@dataclass(frozen=True)
class _Row:
    key: int
    top: float
    extent: QRect
    letter: QRect


def _row(window: CaptionWindow) -> _Row:
    [(line, laid, rect)] = [
        item for item in window.canvas.placed if item[0].caption_id == FIRST.caption_id
    ]
    (row,) = laid.rows
    assert row.layout.lineCount() == 1
    text = row.layout.lineAt(0)
    top = rect.top() + row.top
    box = text.naturalTextRect().translated(rect.left(), top)
    extent = box.toAlignedRect()
    box.setLeft(rect.left() + cursor_x(text, LETTER))
    box.setRight(rect.left() + cursor_x(text, LETTER + 1))
    return _Row(line.key, top, extent, box.toAlignedRect())


def _pixels(window: CaptionWindow, area: QRect) -> Pixels:
    """Read the existing offscreen backing pixels. No widget render or capture."""
    canvas = window.canvas
    assert canvas.rect().contains(area)
    origin = canvas.mapTo(window, QPoint())
    store = window.backingStore()
    # An empty region clears nothing. Keep the device inside its valid lifetime.
    store.beginPaint(QRegion())
    try:
        device = store.paintDevice()
        assert isinstance(device, QImage), "need an offscreen raster backing store"
        assert device.devicePixelRatio() == 1 and device.rect().contains(
            area.translated(origin)
        )
        return {
            (x, y): device.pixel(x + origin.x(), y + origin.y())
            for y in range(area.top(), area.bottom() + 1)
            for x in range(area.left(), area.right() + 1)
        }
    finally:
        store.endPaint()


def _probe(row: _Row, other: _Row, ink: Pixels, blank: Pixels) -> Point:
    """Pick a strong stroke inside the last M and beyond the other row's extent."""
    for point in ink:
        if (
            row.letter.contains(*point)
            and not other.extent.contains(*point)
            and qGray(ink[point]) > 127
            and qGray(blank[point]) == 0
        ):
            return point
    pytest.fail("no exclusive black-to-white stroke at this clock sample")


def _hits(window: CaptionWindow, points: tuple[Point, Point]) -> tuple[Hit, ...]:
    card = window.card
    assert card is not None and not card.isVisible() and card.request is None
    assert not card.holds_source(window) and not window._hover_hold.active
    assert window.canvas._paint.last_paint_failure == float("-inf")
    return tuple(
        (hit[0].caption_id, hit[0].key, hit[2].y(), hit[3])
        if (hit := window.canvas.hit(QPointF(x + 0.5, y + 0.5)))
        else None
        for x, y in points
    )


@pytest.mark.parametrize("clip", ["old", "new", "strip"])
def test_partial_region_repairs_moved_rows(qapp: QApplication, clip: str) -> None:
    # Independent clean pass. No full redraw is requested on the measured pass.
    with _scene(qapp) as (window, clock, events):
        _arrivals(window, clock, events)
        old = _row(window)
        clock.now += ADVANCE
        window.canvas.update()
        events.turn(QRegion(window.canvas.rect()))
        new = _row(window)
        assert new.key == old.key and new.top < old.top and window.arriving
        area = old.extent.united(new.extent).adjusted(-1, -1, 1, 1)
        clean = _pixels(window, area)

    with _scene(qapp) as (window, clock, events):
        _arrivals(window, clock, events)
        assert _row(window) == old
        before = _pixels(window, area)
        was = _probe(old, new, before, clean)
        now = _probe(new, old, clean, before)
        points = was, now
        previous = ((FIRST.caption_id, old.key, old.top, LETTER), None)
        target = (None, (FIRST.caption_id, new.key, new.top, LETTER))
        assert _hits(window, points) == previous

        canvas = window.canvas
        whole = canvas.rect()
        if clip == "strip":
            requested = QRegion(0, now[1], whole.width(), 1)
        else:
            hole = QRect(*(was if clip == "old" else now), 1, 1)
            assert whole.contains(hole, True)
            requested = QRegion(whole).subtracted(QRegion(hole))
            assert requested.boundingRect() == whole
        clock.now += ADVANCE
        canvas.update(requested)
        partial = events.turn(requested)
        (region,) = partial.paints
        assert covers(region, _rect(old.extent)) == (clip == "new")
        assert covers(region, _rect(new.extent)) == (clip == "old")
        held = _row(window)
        pending_hits = _hits(window, points)
        clipped = _pixels(window, area)
        correction = events.turn()
        repaired = _pixels(window, area)
        final_hits = _hits(window, points)
        idle = events.idle()

        # Report both kinds of evidence even on the uncorrected revision.
        changed = sum(clipped[p] != before[p] for p in before)
        stale = sum(repaired[p] != clean[p] for p in clean)
        samples = [
            tuple(qGray(frame[p]) for p in points)
            for frame in (before, clipped, repaired, clean)
        ]
        print(
            f"{clip} extents={_rect(old.extent)}->{_rect(new.extent)}, probes={points}, "
            f"gray(before,partial,repair,clean)={samples}, "
            f"partial changed pixels={changed}, hits={pending_hits}->{final_hits}, "
            f"partial={partial}, correction={correction}, idle={idle}, "
            f"remaining pixel differences={stale}"
        )
        assert clipped[was] == before[was] and clipped[now] == before[now]
        assert changed == 0 and held == old and pending_hits == previous
        check_repair(_rect(whole), partial, correction, idle)
        assert _row(window) == new and final_hits == target
        assert repaired[was] == clean[was] and repaired[now] == clean[now]
        assert stale == 0
        assert window._layout.tick_timer.isActive()
        _settle(window, clock, events)
        assert _row(window).top <= new.top


def test_harmless_hole_at_rest_stays_local(qapp: QApplication) -> None:
    with _scene(qapp) as (window, _, events):
        row = _row(window)
        before = _pixels(window, row.extent)
        whole = window.canvas.rect()
        hole = QRect(whole.center().x(), whole.center().y(), 1, 1)
        assert not hole.intersects(row.extent)
        region = QRegion(whole).subtracted(QRegion(hole))
        window.canvas.update(region)
        local = events.turn(region)
        assert covers(local.paints[0], _rect(row.extent))
        check_idle(events.idle())
        assert _row(window) == row and _pixels(window, row.extent) == before


def test_withdrawal_clears_old_ink_and_hits(qapp: QApplication) -> None:
    with _scene(qapp) as (window, clock, events):
        _arrivals(window, clock, events)
        _settle(window, clock, events)
        old = _row(window)
        pixels = _pixels(window, old.letter)
        point = max(pixels, key=lambda p: qGray(pixels[p]))
        assert qGray(pixels[point]) > 127
        pos = QPointF(point[0] + 0.5, point[1] + 0.5)
        hit = window.canvas.hit(pos)
        assert hit is not None and hit[0].key == old.key and hit[3] == LETTER
        assert window.receive(withdrawn(FIRST.caption_id))
        # receive already queued a full update. Local damage must not shrink it.
        whole = QRegion(window.canvas.rect())
        window.canvas.update(whole.subtracted(QRegion(QRect(*point, 1, 1))))
        events.turn(whole)
        assert [line.caption_id for line, _, _ in window.canvas.placed] == [
            SECOND.caption_id
        ]
        assert window.canvas.hit(pos) is None
        assert all(qGray(p) == 0 for p in _pixels(window, old.letter).values())
        check_idle(events.idle())


def test_stationary_word_hover_stays_local(qapp: QApplication) -> None:
    words = CaptionUpdate(
        CaptionId("words"), APP, CaptionKind.FINISHED, (Clause("电脑 游戏"),), ZH
    )
    with _scene(qapp, words) as (window, _, events):
        for word in ("电脑", "游戏"):
            expected, point = find(window, word)
            pos = window.canvas.mapTo(window, point)
            event = QMouseEvent(
                QEvent.Type.MouseMove,
                pos,
                window.mapToGlobal(pos),
                Qt.MouseButton.NoButton,
                Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier,
            )
            QCoreApplication.sendEvent(window, event)
            turn = events.turn()
            assert window.canvas.hovered == expected
            check_idle(events.idle())
        (local,) = turn.paints
        assert not covers(local, _rect(window.canvas.rect()))
        assert (
            max(y + h for _, y, _, h in local) - min(y for _, y, _, _ in local)
            < window.canvas.height() / 2
        )
