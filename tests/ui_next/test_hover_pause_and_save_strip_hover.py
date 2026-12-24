"""Regression tests for live transcript hover pause and Save Strip hover blocking."""

from __future__ import annotations

from contextlib import closing
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QTimeZone
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import chinese_tools
from tests.ui_next.made_up import finished_updates
from tests.ui_next.test_lookup_card import find as find_in_caption_window
from tests.ui_next.test_lookup_card import mouse as caption_mouse
from tests.ui_next.test_save_strip import (
    _live_history,
    _open_side_panel,
    _session_header,
)
from tests.ui_next.test_transcript_lookup import click_list, find, mouse
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ports.history import SessionLine
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.lookup_card import LookupCard
from polyglotic_desktop.ui_next.render.caption_layout import (
    cursor_x,
    painted_char_under,
)
from polyglotic_desktop.ui_next.render.caption_selection import Marked, marked_from_hit
from polyglotic_desktop.ui_next.render.caption_surface import PAD
from polyglotic_desktop.ui_next.save_strip_hosts import (
    open_session_page_strip,
    open_side_panel_strip,
    open_transcript_window_strip,
)
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect

AREA = Rect(0, 0, 1920, 1040)


def _snapshot(canvas: CaptionLineCanvas[Any]) -> list[tuple[int, float]]:
    return [(line.key, round(rect.top(), 2)) for line, rect in canvas.placed]


def _any_visible_word(
    canvas: CaptionLineCanvas[Any], *, from_top: bool = False
) -> tuple[Marked, QPointF]:
    learner = canvas.learner
    assert learner is not None
    entries = canvas.drawn if from_top else reversed(canvas.drawn)
    for _line, laid, at in entries:
        for row in laid.rows:
            for offset in range(len(row.row.text)):
                text_line = row.layout.lineForTextPosition(offset)
                if not text_line.isValid():
                    continue
                x = at.x() + cursor_x(text_line, offset) + 3
                y = at.y() + row.top + text_line.y() + text_line.height() / 2
                point = QPointF(x, y)
                if not (
                    0 <= point.x() < canvas.width()
                    and PAD <= point.y() < canvas.height() - PAD
                ):
                    continue
                word = marked_from_hit(learner, painted_char_under(canvas.drawn, point))
                if word is not None:
                    return word, point
    raise AssertionError(
        f"no visible dictionary word in canvas: size={canvas.size()}, "
        f"visible={canvas.isVisible()}, drawn={len(canvas.drawn)}, lines={len(canvas.lines)}"
    )


def _send_mouse(
    widget: QWidget,
    kind: QEvent.Type,
    pos: QPointF,
    *,
    button: Qt.MouseButton | None = None,
) -> None:
    if button is None:
        button = (
            Qt.MouseButton.NoButton
            if kind == QEvent.Type.MouseMove
            else Qt.MouseButton.LeftButton
        )
    buttons = (
        button if kind == QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton
    )
    event = QMouseEvent(
        kind,
        pos,
        widget.mapToGlobal(pos),
        button,
        buttons,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, event)


def _wheel(widget: QWidget, notches: int) -> None:
    center = QPointF(widget.rect().center())
    event = QWheelEvent(
        center,
        widget.mapToGlobal(center),
        QPoint(0, 0),
        QPoint(0, notches * 120),
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase,
        False,
    )
    QApplication.sendEvent(widget, event)


def _setup_live_hosts(
    qapp: QApplication, *, count: int = 20
) -> tuple[CaptionWindows, Transcripts, LookupCard]:
    tools = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    windows.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
    transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
    windows.set_captioned([("app", APP)])
    for update in finished_updates(count):
        windows.apply(update)
        transcripts.apply(update)
    windows.windows["app"].set_spoken_language(None)
    assert windows.card is not None
    qapp.processEvents()
    return windows, transcripts, windows.card


def test_transcript_window_hover_pauses_live_updates_and_catches_up(
    qapp: QApplication,
) -> None:
    windows, transcripts, shared = _setup_live_hosts(qapp)
    try:
        transcripts.show("app")
        window = transcripts.shown["app"]
        window.resize(900, 420)
        qapp.processEvents()
        window.list.repaint()
        canvas = window.list

        word, point = find(canvas, "电脑")
        mouse(canvas, QEvent.Type.MouseMove, point)
        assert canvas.hovered == word
        before = _snapshot(canvas)
        assert before

        arrivals = finished_updates(3, start=40)
        for update in arrivals:
            windows.apply(update)
            transcripts.apply(update)
        qapp.processEvents()
        canvas.repaint()

        assert window.transcript.all_lines[-1].caption_id == arrivals[-1].caption_id
        assert _snapshot(canvas) == before
        assert not window.transcript.scroll.following
        assert window.pill.isVisible() and "3 new" in window.pill.text()

        QApplication.sendEvent(canvas, QEvent(QEvent.Type.Leave))
        assert canvas._state.hover_hold.pending
        assert not window.transcript.scroll.following

        canvas._state.flush_hover_hold()
        assert not canvas._state.hover_hold.pending
        qapp.processEvents()
        canvas.repaint()

        assert window.transcript.scroll.following
        assert window.pill.isHidden()
        assert canvas.drawn[-1][0].caption_id == arrivals[-1].caption_id
        assert not shared.isVisible()
    finally:
        transcripts.close()
        windows.close()


def test_transcript_pinned_lookup_card_holds_live_until_closed(
    qapp: QApplication,
) -> None:
    windows, transcripts, shared = _setup_live_hosts(qapp)
    try:
        transcripts.show("app")
        window = transcripts.shown["app"]
        window.resize(900, 420)
        qapp.processEvents()
        window.list.repaint()
        canvas = window.list

        _, point = find(canvas, "游戏")
        mouse(canvas, QEvent.Type.MouseMove, point)
        click_list(canvas, point)
        assert shared.pinned and shared.origin is canvas
        before = _snapshot(canvas)

        # Moving the cursor off the canvas onto the pinned card must keep holding.
        QApplication.sendEvent(canvas, QEvent(QEvent.Type.Leave))
        assert not canvas._state.hover_hold.pending

        arrivals = finished_updates(2, start=60)
        for update in arrivals:
            windows.apply(update)
            transcripts.apply(update)
        qapp.processEvents()
        canvas.repaint()

        assert _snapshot(canvas) == before
        assert not window.transcript.scroll.following

        shared.close_card()
        assert canvas._state.hover_hold.pending
        canvas._state.flush_hover_hold()
        assert not canvas._state.hover_hold.pending
        qapp.processEvents()
        canvas.repaint()

        assert window.transcript.scroll.following
        assert window.pill.isHidden()
        assert canvas.drawn[-1][0].caption_id == arrivals[-1].caption_id
    finally:
        transcripts.close()
        windows.close()


def test_side_panel_transcript_hover_pauses_live_and_preserves_manual_scroll(
    qapp: QApplication,
) -> None:
    windows, transcripts, _shared = _setup_live_hosts(qapp)
    try:
        cap = windows.windows["app"]
        cap.resize(820, 480)
        cap.show()
        panel = _open_side_panel(qapp, cap)
        panel.select_tab("transcript")
        qapp.processEvents()
        panel.canvas.repaint()
        canvas = panel.canvas

        _, point = find(canvas, "电脑")
        mouse(canvas, QEvent.Type.MouseMove, point)
        before = _snapshot(canvas)
        assert before

        arrivals = finished_updates(3, start=80)
        for update in arrivals:
            windows.apply(update)
            transcripts.apply(update)
        qapp.processEvents()
        panel.refresh()
        canvas.repaint()

        assert _snapshot(canvas) == before
        assert not panel.model.scroll.following
        assert panel.live.isVisible() and "3 new" in panel.live.text()

        QApplication.sendEvent(canvas, QEvent(QEvent.Type.Leave))
        assert canvas._state.hover_hold.pending
        canvas._state.flush_hover_hold()
        assert not canvas._state.hover_hold.pending
        qapp.processEvents()
        canvas.repaint()

        assert panel.model.scroll.following
        assert panel.live.isHidden()
        assert canvas.drawn[-1][0].caption_id == arrivals[-1].caption_id

        # Scrolling up manually while hovered must stay scrolled back on leave.
        _, point = find(canvas, "电脑")
        mouse(canvas, QEvent.Type.MouseMove, point)
        _wheel(canvas, 3)
        qapp.processEvents()
        canvas.repaint()
        anchor_after_scroll = panel.model.scroll.anchor
        assert anchor_after_scroll is not None

        QApplication.sendEvent(canvas, QEvent(QEvent.Type.Leave))
        assert not canvas._state.hover_hold.pending
        assert panel.model.scroll.anchor == anchor_after_scroll
        assert not panel.model.scroll.following and panel.live.isVisible()

        panel.live.click()
        qapp.processEvents()
        assert panel.model.scroll.following and panel.live.isHidden()
    finally:
        transcripts.close()
        windows.close()


def test_transcript_save_strip_takes_over_hover_pause_and_resumes_live(
    qapp: QApplication,
) -> None:
    windows, transcripts, _shared = _setup_live_hosts(qapp)
    try:
        transcripts.show("app")
        window = transcripts.shown["app"]
        window.resize(900, 460)
        qapp.processEvents()
        window.list.repaint()
        canvas = window.list

        _, point = find(canvas, "电脑")
        mouse(canvas, QEvent.Type.MouseMove, point)
        assert not window.transcript.scroll.following

        last_key = window.transcript.all_lines[-1].key
        strip = open_transcript_window_strip(window, line_key=last_key)
        assert strip is not None and strip.isVisible()
        assert not canvas._state.hover_hold.pending

        (newer,) = finished_updates(1, start=100)
        windows.apply(newer)
        transcripts.apply(newer)
        qapp.processEvents()
        assert not window.transcript.scroll.following

        strip.cancel_button.click()
        qapp.processEvents()
        canvas.repaint()

        assert window.save_strip is None
        assert window.transcript.scroll.following
        assert canvas.drawn[-1][0].caption_id == newer.caption_id
    finally:
        transcripts.close()
        windows.close()


def test_caption_window_save_strip_suppresses_and_clears_background_hover(
    qapp: QApplication,
) -> None:
    windows, transcripts, shared = _setup_live_hosts(qapp, count=8)
    try:
        win = windows.windows["app"]
        win.setGeometry(120, 120, 760, 440)
        win.show()
        qapp.processEvents()
        win.canvas.repaint()

        word, point = find_in_caption_window(win, "电脑")
        caption_mouse(win, "move", point, held=False)
        assert win.canvas.hovered == word
        shared._hover.timeout.emit()
        assert shared.isVisible()

        strip = win.open_save_strip(win._finished_lines()[-1].key)
        qapp.processEvents()
        assert strip is not None and strip.isVisible()
        assert win.canvas.hovered is None
        assert win.line_actions.isHidden()
        assert not shared.isVisible() and shared._pending is None

        # Moving over or around the open Save Strip must not hover background words.
        caption_mouse(win, "move", point, held=False)
        assert win.canvas.hovered is None
        assert not shared.isVisible() and not shared._hover.isActive()
        assert win.line_actions.isHidden()

        win._pointer.track_passive_pointer(point)
        assert win.canvas.hovered is None
        assert not shared.isVisible() and not shared._hover.isActive()

        strip.cancel_button.click()
        qapp.processEvents()
        assert win.save_strip is None

        caption_mouse(win, "move", point, held=False)
        assert win.canvas.hovered == word
        assert shared._hover.isActive()
        shared._hover.timeout.emit()
        assert shared.isVisible()
    finally:
        transcripts.close()
        windows.close()


@pytest.mark.parametrize("surface", ["transcript_window", "side_panel"])
def test_transcript_save_strip_suppresses_background_hover(
    qapp: QApplication, surface: str
) -> None:
    windows, transcripts, shared = _setup_live_hosts(qapp, count=10)
    try:
        if surface == "transcript_window":
            transcripts.show("app")
            host: Any = transcripts.shown["app"]
            host.resize(900, 680)
            qapp.processEvents()
            canvas: CaptionLineCanvas[Any] = host.list
            open_strip = lambda key: open_transcript_window_strip(host, line_key=key)
        else:
            cap = windows.windows["app"]
            cap.resize(840, 760)
            cap.show()
            host = _open_side_panel(qapp, cap)
            host.select_tab("transcript")
            qapp.processEvents()
            canvas = host.canvas
            open_strip = lambda key: open_side_panel_strip(host, line_key=key)

        canvas.repaint()
        word, point = _any_visible_word(canvas)
        mouse(canvas, QEvent.Type.MouseMove, point)
        assert canvas.hovered == word
        shared._hover.timeout.emit()
        assert shared.isVisible()

        line_key = canvas.drawn[-1][0].key
        strip = open_strip(line_key)
        qapp.processEvents()
        canvas.repaint()
        assert strip is not None and strip.isVisible()
        assert canvas.hovered is None
        assert canvas.hovered_line is None
        assert not shared.isVisible() and shared._pending is None

        _, open_point = _any_visible_word(canvas)
        mouse(canvas, QEvent.Type.MouseMove, open_point)
        assert canvas.hovered is None
        assert canvas.hovered_line is None
        assert not shared.isVisible() and not shared._hover.isActive()
        assert canvas._actions.pill is None or not canvas._actions.pill.isVisible()

        strip.cancel_button.click()
        qapp.processEvents()
        canvas.repaint()
        assert host.save_strip is None

        word_after, point_after = _any_visible_word(canvas)
        mouse(canvas, QEvent.Type.MouseMove, point_after)
        assert canvas.hovered == word_after
        assert shared._hover.isActive()
        shared._hover.timeout.emit()
        assert shared.isVisible()
    finally:
        transcripts.close()
        windows.close()


def test_session_page_save_strip_suppresses_background_hover(
    qapp: QApplication,
) -> None:
    sid = "hover-check"
    tools = chinese_tools()
    shared = LookupCard(tools)
    rows = [
        SessionLine(
            session_id=sid,
            number=1,
            at="2026-12-18T10:00:00+00:00",
            source_id="app",
            by_you=False,
            spoken_language="zh",
            original="我的电脑坏了",
            translation="My computer broke.",
            start_ms=0,
            end_ms=1500,
        ),
        SessionLine(
            session_id=sid,
            number=2,
            at="2026-12-18T10:00:03+00:00",
            source_id="app",
            by_you=False,
            spoken_language="zh",
            original="这个游戏很好玩",
            translation="This game is fun.",
            start_ms=2000,
            end_ms=3500,
        ),
    ]
    with (
        closing(_live_history(sid, rows)) as history,
        closing(
            SessionPage(
                history,
                _session_header(sid),
                learner=tools,
                card=shared,
                zone=QTimeZone(b"UTC"),
            )
        ) as page,
    ):
        try:
            page.resize(980, 840)
            page.show()
            qapp.processEvents()
            page.transcript.repaint()
            canvas = page.transcript

            word, point = _any_visible_word(canvas)
            _send_mouse(canvas, QEvent.Type.MouseMove, point)
            assert canvas.hovered == word
            shared._hover.timeout.emit()
            assert shared.isVisible()

            strip = open_session_page_strip(page, line_key=1)
            qapp.processEvents()
            canvas.repaint()
            assert strip is not None and strip.isVisible()
            assert canvas.hovered is None
            assert canvas.hovered_line is None
            assert not shared.isVisible() and shared._pending is None

            _, open_point = _any_visible_word(canvas)
            _send_mouse(canvas, QEvent.Type.MouseMove, open_point)
            assert canvas.hovered is None
            assert canvas.hovered_line is None
            assert not shared.isVisible() and not shared._hover.isActive()

            strip.cancel_button.click()
            qapp.processEvents()
            canvas.repaint()
            assert page.save_strip is None

            word_after, point_after = _any_visible_word(canvas)
            _send_mouse(canvas, QEvent.Type.MouseMove, point_after)
            assert canvas.hovered == word_after
            assert shared._hover.isActive()
            shared._hover.timeout.emit()
            assert shared.isVisible()
        finally:
            shared.close_card()
            shared.close()


def test_action_pill_hover_holds_live_transcript(qapp: QApplication) -> None:
    windows, transcripts, _shared = _setup_live_hosts(qapp)
    try:
        transcripts.show("app")
        window = transcripts.shown["app"]
        window.resize(900, 420)
        qapp.processEvents()
        canvas = window.list
        canvas.repaint()

        line, rect = canvas.placed[-1]
        blank_on_line = QPointF(rect.right() - 2, rect.center().y())
        assert painted_char_under(canvas.drawn, blank_on_line) is None
        _send_mouse(canvas, QEvent.Type.MouseMove, blank_on_line)
        assert canvas.hovered_line == line.key
        assert canvas._actions.pill is not None and canvas._actions.pill.isVisible()
        assert window.transcript.scroll.following

        QApplication.sendEvent(canvas._actions.pill, QEvent(QEvent.Type.Enter))
        assert not window.transcript.scroll.following
        before = _snapshot(canvas)

        arrivals = finished_updates(2, start=120)
        for update in arrivals:
            windows.apply(update)
            transcripts.apply(update)
        qapp.processEvents()
        canvas.repaint()

        assert _snapshot(canvas) == before
        assert window.pill.isVisible() and "2 new" in window.pill.text()

        QApplication.sendEvent(canvas, QEvent(QEvent.Type.Leave))
        assert canvas._state.hover_hold.pending
        canvas._state.flush_hover_hold()
        qapp.processEvents()
        canvas.repaint()

        assert window.transcript.scroll.following
        assert canvas.drawn[-1][0].caption_id == arrivals[-1].caption_id
    finally:
        transcripts.close()
        windows.close()


def test_press_on_word_holds_live_transcript(qapp: QApplication) -> None:
    windows, transcripts, shared = _setup_live_hosts(qapp)
    try:
        transcripts.show("app")
        window = transcripts.shown["app"]
        window.resize(900, 420)
        qapp.processEvents()
        canvas = window.list
        canvas.repaint()

        assert window.transcript.scroll.following
        _, point = _any_visible_word(canvas)
        before = _snapshot(canvas)

        _send_mouse(canvas, QEvent.Type.MouseButtonPress, point)
        assert not window.transcript.scroll.following

        arrivals = finished_updates(2, start=140)
        for update in arrivals:
            windows.apply(update)
            transcripts.apply(update)
        qapp.processEvents()
        canvas.repaint()

        assert _snapshot(canvas) == before
        assert not window.transcript.scroll.following

        _send_mouse(canvas, QEvent.Type.MouseButtonRelease, point)
        shared.close_card()
        QApplication.sendEvent(canvas, QEvent(QEvent.Type.Leave))
        assert canvas._state.hover_hold.pending
        canvas._state.flush_hover_hold()
        qapp.processEvents()
        canvas.repaint()

        assert window.transcript.scroll.following
        assert canvas.drawn[-1][0].caption_id == arrivals[-1].caption_id
    finally:
        transcripts.close()
        windows.close()


def test_scrollbar_drag_cancels_hover_hold(qapp: QApplication) -> None:
    windows, transcripts, _shared = _setup_live_hosts(qapp, count=30)
    try:
        transcripts.show("app")
        window = transcripts.shown["app"]
        window.resize(900, 420)
        qapp.processEvents()
        canvas = window.list
        canvas.repaint()

        _, point = _any_visible_word(canvas)
        _send_mouse(canvas, QEvent.Type.MouseMove, point)
        assert not window.transcript.scroll.following

        assert canvas.bar.isVisible() and canvas.bar.maximum() > 0
        canvas.bar.setSliderDown(True)
        canvas.bar.setValue(0)
        canvas.bar.setSliderDown(False)
        qapp.processEvents()
        canvas.repaint()

        anchor_after_drag = window.transcript.scroll.anchor
        assert anchor_after_drag is not None
        assert anchor_after_drag.key == canvas.lines[0].key

        QApplication.sendEvent(canvas, QEvent(QEvent.Type.Leave))
        assert not canvas._state.hover_hold.pending
        assert window.transcript.scroll.anchor == anchor_after_drag
        assert not window.transcript.scroll.following

        window.go_live()
        qapp.processEvents()
        assert window.transcript.scroll.following
    finally:
        transcripts.close()
        windows.close()


def test_transcript_save_strip_keeps_saved_line_visible_from_hover_hold(
    qapp: QApplication,
) -> None:
    windows, transcripts, _shared = _setup_live_hosts(qapp, count=20)
    try:
        transcripts.show("app")
        window = transcripts.shown["app"]
        window.resize(900, 460)
        qapp.processEvents()
        canvas = window.list
        canvas.repaint()

        assert len(canvas.drawn) >= 3
        top_key = next(line.key for line, rect in canvas.placed if rect.bottom() > PAD)
        last_key = window.transcript.all_lines[-1].key
        assert top_key != last_key

        _, top_word_point = _any_visible_word(canvas, from_top=True)
        _send_mouse(canvas, QEvent.Type.MouseMove, top_word_point)
        assert not window.transcript.scroll.following
        assert window.transcript.scroll.anchor is not None
        assert window.transcript.scroll.anchor.key == top_key

        strip = open_transcript_window_strip(window, line_key=last_key)
        qapp.processEvents()
        canvas.repaint()

        assert strip is not None and strip.isVisible()
        assert any(line.key == last_key for line, _ in canvas.placed)
        assert any(line.key == last_key for line, _, _ in canvas.drawn)

        (newer,) = finished_updates(1, start=160)
        windows.apply(newer)
        transcripts.apply(newer)
        qapp.processEvents()
        assert not window.transcript.scroll.following

        strip.cancel_button.click()
        qapp.processEvents()
        canvas.repaint()

        assert window.save_strip is None
        assert window.transcript.scroll.following
        assert canvas.drawn[-1][0].caption_id == newer.caption_id
    finally:
        transcripts.close()
        windows.close()
