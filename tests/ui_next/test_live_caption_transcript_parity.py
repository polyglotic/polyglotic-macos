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
from contextlib import contextmanager

import pytest
from PySide6.QtCore import QEvent, QRectF
from PySide6.QtWidgets import QApplication, QSplitter
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tools.recorded_captions import clause, finished, live
from tools.scene_replay.drive import glyphs

from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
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
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.views.arrivals import LIVE_ROW_CLEAR_SEC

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
                found.setdefault(str(line.caption_id), []).append(box)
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
                    found.setdefault(str(line.caption_id), []).append(box)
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
                newest = str(lines[-1].caption_id)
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
            str(line.caption_id) == "s12" for line in panel.canvas.lines
        ), "the join never reached the transcript"
        assert marked and rested, "neither the mark nor a resting page was judged"
        assert behind == []
        assert clipped == []
        assert over_mark == []
