"""The caption window keeps up with the transcript beside it.

The same fast speech - live captions growing, translations arriving late,
two captions joined - goes through the app's own listener into a caption
window and its Side panel's transcript, floating beside the window and in
Study under Show both. While the window follows the newest caption it shows
each caption the transcript has within `LIVE_ROW_CLEAR_SEC`: it never sits
seconds behind. At rest nothing it shows reaches past its foot, and no
caption is drawn over the listening mark.
"""

from collections.abc import Iterator
from contextlib import closing, contextmanager

import pytest
from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimerEvent,
)
from PySide6.QtGui import QPaintEvent, QRegion, qGray
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QSplitter, QWidget
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.hand_clock import Clock
from tests.ui_next.made_up import OTHER_APP
from tests.ui_next.test_caption_window import areas
from tests.ui_next.test_side_panel import LEFT, RIGHT, Session
from tools.recorded_captions import APP as BROWSER
from tools.recorded_captions import EN, MIC, clause, finished, live
from tools.scene_replay.drive import glyphs

from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM, SourceLabel
from polyglotic_desktop.main import (
    Interface,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui_next.caption.canvas import PAD
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.render.caption_layout import LaidLine
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.views.arrivals import FRAME_MS, LIVE_ROW_CLEAR_SEC
from polyglotic_desktop.ui_next.views.caption_window import (
    ORIGINAL_ONLY,
    CaptionLook,
    WindowChoices,
)
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Line
from polyglotic_desktop.ui_next.views.side_panel import PanelTranscript


def _parent_id(view: CaptionLines | PanelTranscript, line: Line) -> str:
    if isinstance(view, PanelTranscript):
        origin = view.origin_transcript(line.key)
        if origin is None:
            return str(line.caption_id)
        found = next(
            (
                item
                for item in reversed(origin.all_lines)
                if item.caption_id == line.caption_id
            ),
            None,
        )
        return _parent_id(origin.captions, found) if found else str(line.caption_id)
    parents = view.parent_captions_of([line])
    return str(parents[0].caption_id if parents else line.caption_id)


APP = "system"
FRAME = 1 / 60
TAIL_SEC = 4.0
"""Seconds played after the last update: every glide and fade has ended."""
FOOT_SLACK_PX = 2.0
"""Px a row's ink may reach past the foot: the paint's rounding."""


def _speech() -> list[tuple[float, CaptionUpdate]]:
    """Fast made-up speech: a caption every quarter second or so, live
    revisions, finished captions whose translations come later, and the
    second and third captions joined after both are on screen."""
    said = [
        "我们今天去公园。",
        "公园里有很多花。",
        "下午我们回家。",
        "晚上一起看电影。",
        "电影很有意思。",
        "明天还想再去。",
        "你也一起来吧。",
        "好的，明天见。",
    ]
    meant = [
        "We are going to the park today.",
        "There are many flowers in the park.",
        "In the afternoon we go home.",
        "In the evening we watch a film together.",
        "The film is very interesting.",
        "I want to go again tomorrow.",
        "You come along too.",
        "Fine, see you tomorrow.",
    ]
    events: list[tuple[float, CaptionUpdate]] = []
    at = 0.0
    for n, (text, translation) in enumerate(zip(said, meant, strict=True)):
        cid = f"s{n}"
        events.append((at, live(cid, clause(text[:2]), source=WHOLE_SYSTEM)))
        events.append(
            (at + 0.1, live(cid, clause(text[:-1], translation), source=WHOLE_SYSTEM))
        )
        events.append((at + 0.2, finished(cid, clause(text), source=WHOLE_SYSTEM)))
        events.append(
            (at + 0.45, finished(cid, clause(text, translation), source=WHOLE_SYSTEM))
        )
        at += 0.3
        if n == 2:
            joined = finished(
                "s12",
                clause(said[1], meant[1]),
                clause(said[2], meant[2]),
                source=WHOLE_SYSTEM,
                replaces=("s1", "s2"),
            )
            events.append((at + 0.5, joined))
    return sorted(events, key=lambda event: event[0])


@contextmanager
def _interface(store: MemorySettingsStore) -> Iterator[tuple[Interface, QtListener]]:
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    built.windows.set_captioned([(APP, WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    listener = QtListener(desktop, None)
    built.hub.window.resize(1100, 680)
    built.hub.window.show()
    QApplication.processEvents()
    try:
        yield built, listener
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def store(qapp: QApplication) -> MemorySettingsStore:
    return MemorySettingsStore({"whole_system": True, "history_enabled": False})


def _side_by_side(built: Interface, where: str) -> tuple[CaptionWindow, SidePanel]:
    caption = built.windows.windows[APP]
    if where == "study":
        window = built.hub.window
        window.live_strips[0].click()
        QApplication.processEvents()
        split = window.findChild(QSplitter, "study.divider")
        assert split is not None
        panel = split.findChild(SidePanel)
    else:
        caption.controls["transcript"].trigger()
        QApplication.processEvents()
        panel = caption.findChild(SidePanel)
    assert panel is not None and panel.isVisible() and caption.isVisible()
    panel.tabs["transcript"].click()
    QApplication.processEvents()
    return caption, panel


def _shown(caption: CaptionWindow) -> dict[str, list[QRectF]]:
    """Each caption the window shows, by caption id: its rows' ink, those
    drawn at all and inside the window's text area."""
    canvas = caption.canvas
    foot = canvas.height() - PAD
    found: dict[str, list[QRectF]] = {}
    for line, laid, rect in canvas.placed:
        for row in laid.rows:
            if row.opacity <= 0 or not row.layout.lineCount():
                continue
            ink = row.layout.lineAt(0).naturalTextRect()
            box = ink.translated(rect.x(), rect.y() + row.top)
            if box.bottom() > canvas.clear_top and box.top() < foot:
                found.setdefault(_parent_id(caption.view, line), []).append(box)
    return found


def _glyph_ink(caption: CaptionWindow) -> dict[str, list[QRectF]]:
    """Each caption's actual painted glyph boxes inside the window's text area."""
    canvas = caption.canvas
    foot = canvas.height() - PAD
    found: dict[str, list[QRectF]] = {}
    for line, laid, rect in canvas.placed:
        for row in laid.rows:
            if row.opacity <= 0 or not row.layout.lineCount():
                continue
            for _, _, glyph_box in glyphs(row.layout):
                box = glyph_box.translated(rect.x(), rect.y() + row.top)
                if box.bottom() > canvas.clear_top and box.top() < foot:
                    found.setdefault(_parent_id(caption.view, line), []).append(box)
    return found


@pytest.mark.parametrize("where", ["floating", "study"])
def test_the_caption_window_keeps_up_with_the_transcript(
    store: MemorySettingsStore, where: str
) -> None:
    with _interface(store) as (built, listener):
        caption, panel = _side_by_side(built, where)
        start = caption.clock()
        now = start

        def clock() -> float:
            return now

        caption.clock = clock
        events = _speech()
        last = events[-1][0]
        newest_since: dict[str, float] = {}
        behind: list[str] = []
        clipped: list[str] = []
        over_mark: list[str] = []
        marked = rested = 0
        for n in range(round((last + TAIL_SEC) / FRAME)):
            now = start + n * FRAME
            while events and events[0][0] <= n * FRAME + 1e-9:
                listener.caption_updated(events.pop(0)[1])
            if events:
                built.windows.heard([WHOLE_SYSTEM])
            caption._tick()
            caption.canvas.repaint()
            QApplication.processEvents()
            shown = _shown(caption)
            lines = panel.canvas.lines
            if lines:
                newest = _parent_id(panel.canvas.transcript.captions, lines[-1])
                since = newest_since.setdefault(newest, now)
                late = now - since > LIVE_ROW_CLEAR_SEC.value
                if caption.view.scroll.following and late and newest not in shown:
                    behind.append(f"{newest} {now - since:.2f} s after the transcript")
            foot_edge = caption.canvas.height() - PAD
            clip = QRectF(
                0,
                caption.canvas.clear_top,
                caption.canvas.width(),
                max(0.0, foot_edge - caption.canvas.clear_top),
            )
            mark = caption.canvas.mark_rect
            if mark is not None:
                marked += 1
                dots = QRectF(mark.adjusted(2, 2, -2, -2))
                for cid, boxes in shown.items():
                    if any(
                        not box.intersected(clip).isEmpty()
                        and box.intersected(clip).intersects(dots)
                        for box in boxes
                    ):
                        over_mark.append(f"{cid} dots at {now - start:.2f} s")
                if not caption.canvas.arriving:
                    for cid, boxes in shown.items():
                        if any(box.intersects(dots) for box in boxes):
                            over_mark.append(f"{cid} box at {now - start:.2f} s")
                    for cid, boxes in _glyph_ink(caption).items():
                        if any(box.intersects(QRectF(mark)) for box in boxes):
                            over_mark.append(f"{cid} ink at {now - start:.2f} s")
            if not caption.canvas.arriving and shown:
                rested += 1
                foot = foot_edge + FOOT_SLACK_PX
                room = foot - caption.canvas.clear_top
                for cid, boxes in shown.items():
                    tall = max(b.bottom() for b in boxes) - min(b.top() for b in boxes)
                    if tall <= room and any(b.bottom() > foot for b in boxes):
                        clipped.append(f"{cid} at {now - start:.2f} s")
        assert newest_since, "the transcript showed nothing"
        assert "s12" in newest_since or any(
            _parent_id(panel.canvas.transcript.captions, line) == "s12"
            for line in panel.canvas.lines
        ), "the join never reached the transcript"
        assert marked and rested, "neither the mark nor a resting page was judged"
        assert behind == []
        assert clipped == []
        assert over_mark == []


def _ink(widget: QWidget, laid: LaidLine, at: QPointF, word: str) -> QPoint:
    """Pick a stroke inside the first glyph, independent of character hit testing."""
    row = next(r for r in laid.rows if r.row.text.startswith(word))
    glyph = next(rect for index, _, rect in glyphs(row.layout) if index == 0)
    box = glyph.translated(at.x(), at.y() + row.top).toRect()
    assert widget.rect().contains(box)
    image = widget.grab().toImage()
    scale = image.devicePixelRatio()
    points = [
        QPoint(x, y)
        for y in range(box.top() + 1, box.bottom())
        for x in range(box.left() + 1, box.right())
    ]
    values = [qGray(image.pixel(p * scale)) for p in points]
    assert max(values) > min(values)
    # Aim at the more contrasting stroke on either theme.
    background = qGray(image.pixel((box.topLeft() - QPoint(1, 0)) * scale))
    return max(points, key=lambda p: abs(qGray(image.pixel(p * scale)) - background))


def test_painted_hits_follow_each_view(qapp: QApplication) -> None:
    with closing(Session(qapp)) as session:
        caption = session.left
        (caption.host or caption).setGeometry(80, 80, 1100, 720)
        clock = Clock()
        clock.now = caption.clock()
        caption.clock = clock
        session.feed(
            finished("browser", clause("电脑", "computer")),
            finished("video", clause("游戏", "game"), source=OTHER_APP),
            *(
                finished(f"more{i}", clause("明天"), source=OTHER_APP)
                for i in range(24)
            ),
        )
        assert session.transcripts.transcripts[LEFT].all_lines[0].key == (
            session.transcripts.transcripts[RIGHT].all_lines[0].key
        )
        caption.set_spoken_language(None)
        session.right.set_spoken_language(None)
        panel = session.open()
        click = Qt.MouseButton.LeftButton
        QTest.mouseClick(panel.tabs["transcript"], click)
        QTest.mouseClick(panel.source_chips[OTHER_APP], click)
        canvas = panel.canvas
        qapp.processEvents()
        QTest.keyClick(canvas, Qt.Key.Key_Home)
        panel.resize(panel.width() + 80, panel.height() - 40)
        qapp.processEvents()
        canvas.repaint()
        held = canvas.transcript.scroll.anchor
        assert held is not None and caption.view.scroll.following
        video, layout, at = canvas.drawn[0]
        assert (video.caption_id, video.source) == ("video", OTHER_APP)
        point = _ink(canvas, layout, at, "游戏")
        session.feed(
            live("draft", clause("明天"), clause("游戏")),
            live("draft", clause("明天", "tomorrow"), clause("游戏")),
            live("tail", clause("电脑", "computer"), clause("明天"), source=OTHER_APP),
        )
        qapp.processEvents()
        clock.now += TAIL_SEC
        caption.canvas.repaint()
        session.feed(
            finished(
                "pair",
                clause("电脑", "computer"),
                clause("明天", "tomorrow"),
                replaces=("browser", "draft"),
            ),
            finished(
                "video-pair",
                clause("明天", "tomorrow"),
                clause("电脑", "computer"),
                source=OTHER_APP,
                replaces=("more23", "tail"),
            ),
        )
        clock.now += TAIL_SEC
        qapp.processEvents()
        canvas.repaint()
        assert canvas.transcript.scroll.anchor == held and caption.view.scroll.following
        assert _parent_id(canvas.transcript.captions, canvas.lines[-1]) == "video-pair"
        assert canvas.drawn[0][2] == at
        assert _ink(canvas, canvas.drawn[0][1], at, "游戏") == point
        QTest.mouseClick(canvas, click, pos=point)
        card = session.windows.card
        assert card is not None and card.pinned and card.holds_source(canvas)
        assert card.request is not None
        assert (card.request.word, card.request.key[0]) == ("游戏", video.key)
        card.close_card()
        caption.canvas.repaint()
        session.feed(finished("next", clause("游戏", "game")))
        clock.now += 0.08
        caption.canvas.repaint()
        assert caption.canvas.arriving and caption.canvas.glide.px
        line, layout, rect = next(
            item
            for item in caption.canvas.placed
            if _parent_id(caption.view, item[0]) == "pair"
        )
        assert line.source == BROWSER and line.replaces
        point = _ink(caption.canvas, layout, rect.topLeft(), "电脑")
        QTest.mouseClick(caption, click, pos=caption.canvas.mapTo(caption, point))
        assert card.pinned and card.holds_source(caption) and card.request is not None
        assert (card.request.word, card.request.key[0]) == ("电脑", line.key)
        assert canvas.transcript.scroll.anchor == held


class _Paints(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.regions: list[QRegion] = []

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if isinstance(event, QPaintEvent):
            self.regions.append(QRegion(event.region()))
        return False


def test_unfinished_paint_keeps_last_hits(qapp: QApplication) -> None:
    clock = Clock()
    window = CaptionWindow(
        "browser",
        BROWSER,
        WindowChoices(translate_into=ORIGINAL_ONLY, opacity=1.0),
        SourceLabel("Browser", "#4dd0e1"),
        CaptionLook(
            background="#000000", opacity=1.0, show_language=False, show_source=False
        ),
        mic=MIC,
        areas=areas,
    )
    canvas = window.canvas
    paints = _Paints()

    def dispatch() -> None:
        # Only deliver posted updates. A later timer must not rescue a missed repair.
        QApplication.sendPostedEvents(canvas, QEvent.Type.UpdateLater.value)
        QApplication.sendPostedEvents(window, QEvent.Type.UpdateRequest.value)

    def tick() -> None:
        timer = window._layout.tick_timer
        assert (
            timer.isActive()
            and timer.interval() == FRAME_MS
            and not timer.isSingleShot()
        )
        QApplication.sendEvent(timer, QTimerEvent(timer.timerId()))
        dispatch()

    try:
        window.clock = clock
        window.setGeometry(40, 60, 700, 360)
        window.show()
        assert window.receive(finished("first", clause("MMMMMMMM"), language=EN))
        qapp.processEvents()
        clock.now += TAIL_SEC
        if window._layout.tick_timer.isActive():
            tick()
        assert window.receive(finished("second", clause("I"), language=EN))
        clock.now += 0.05
        tick()
        assert window.arriving
        _, laid, rect = canvas.placed[0]
        row = laid.rows[0]
        last = next(box for index, _, box in glyphs(row.layout) if index == 7)
        point = last.translated(rect.x(), rect.y() + row.top).center()
        before = canvas.hit(point)
        assert before and before[0].caption_id == "first" and before[3] == 7
        full = QRegion(canvas.rect())
        damaged = full.subtracted(
            QRegion(QRect(point.toPoint().x(), point.toPoint().y(), 1, 1))
        )
        assert damaged.boundingRect() == canvas.rect()
        canvas.installEventFilter(paints)
        clock.now += 0.25
        canvas.update(damaged)
        dispatch()
        assert paints.regions == [damaged]
        assert canvas.hit(point) == before
        assert canvas.placed[0][2] == rect
        dispatch()
        assert paints.regions == [damaged, full]
        delta = canvas.placed[0][2].top() - rect.top()
        assert delta < 0
        after = canvas.hit(point + QPointF(0, delta))
        assert after and after[0].caption_id == "first" and after[3] == 7
        assert after[2].y() < before[2].y()
        dispatch()
        assert paints.regions == [damaged, full]
    finally:
        canvas.removeEventFilter(paints)
        window.close()
        window.deleteLater()
