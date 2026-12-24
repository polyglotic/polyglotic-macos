"""Panel surfaces, theme changes and row hover through the visible windows."""

from contextlib import closing
from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPoint, QTimeZone
from PySide6.QtWidgets import QAbstractButton, QApplication, QWidget
from tests.ui_next.history_seed import chinese_video, history_archive, review_lines
from tests.ui_next.made_up import OTHER_APP, at_one_moment, finished_updates
from tests.ui_next.test_caption_line_action_order import NOW, _send_hover, _theme
from tests.ui_next.test_hover_copy_save import _confirm_strip
from tests.ui_next.test_light_mode_caption_polish import _light_look, _render
from tests.ui_next.test_side_panel import Session
from tests.ui_next.test_transcript_window import DISCORD, made_up

from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.kit.toast import hide_toast
from polyglotic_desktop.ui_next.session_page import SessionPage
from polyglotic_desktop.ui_next.transcript_canvas import CaptionLineCanvas
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.contrast import _mix, contrast
from polyglotic_desktop.ui_next.views.transcript import TranscriptChoices


def _leave(widget: QWidget) -> None:
    QApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))
    QApplication.processEvents()


def test_light_panel_is_continuous_except_for_hover_and_save(
    qapp: QApplication,
) -> None:
    with closing(Session(qapp)) as session:
        session.windows.separate()
        look = _light_look()
        session.windows.set_look(look)
        window = session.left
        at_one_moment(window)
        window.resize(900, 480)
        session.feed(*finished_updates(2))
        _leave(window)
        canvas = window.canvas
        plain = _render(canvas)
        (_, _, first), (_, _, second) = canvas.placed
        assert first.bottom() < second.top()
        x = round(first.left()) - 2
        y = round(first.center().y())
        end = round(second.center().y())
        base = plain.pixelColor(x, y)
        assert base.alpha() >= round(0.95 * 255)
        assert all(plain.pixelColor(x, row) == base for row in range(y, end + 1))
        assert plain.pixelColor(x, y) == plain.pixelColor(x, 80)

        _send_hover(window, first.center())
        qapp.processEvents()
        hovered = _render(canvas)
        hover = hovered.pixelColor(x, y)
        assert hovered.pixelColor(x, end) == base
        assert window.line_save_button.isVisible()
        window.line_save_button.click()
        _confirm_strip(window)
        hide_toast()
        _leave(window)
        saved = _render(canvas).pixelColor(x, y)
        assert len({c.name() for c in (base, hover, saved)}) == 3
        for fill in (base, hover, saved):
            bg = _mix("#000000", fill.name(), fill.alphaF())
            assert contrast(look.original, bg) >= 4.5
            assert contrast(look.translation, bg) >= 4.5


def _buttons(widget: QWidget) -> list[object]:
    return [
        button.geometry()
        for button in widget.findChildren(QAbstractButton)
        if button.isVisible()
    ]


def _geometry(window: CaptionWindow) -> tuple[object, ...]:
    window.canvas.repaint()
    buttons = _buttons(window.band)
    assert buttons and window.canvas.placed
    return (
        window.band.geometry(),
        buttons,
        window.band_bottom(),
        window.scroll_bar.geometry(),
        window.canvas.clear_top,
        [(line.key, rect) for line, _, rect in window.canvas.placed],
    )


@pytest.mark.parametrize("joined", [False, True])
def test_theme_round_trip_keeps_every_caption_rect(
    qapp: QApplication, joined: bool
) -> None:
    with closing(Session(qapp)) as session:
        if not joined:
            session.windows.separate()
        left = session.left
        host = left.host
        assert (host is not None) == joined
        for column in (left, session.right):
            at_one_moment(column)
        session.feed(*finished_updates(10), *finished_updates(10, OTHER_APP))
        (host or left).resize(1200 if joined else 780, 440)
        panel = session.open()
        panel.tabs["transcript"].click()
        frames = []
        for look in (CaptionLook(), _light_look(), CaptionLook()):
            session.windows.set_look(look)
            panel.follow_look(look)
            if host:
                host.show_bands(True)
            else:
                left.show_band(True)
            qapp.processEvents()
            panel.canvas.repaint()
            assert panel.canvas.placed
            frames.append(
                (
                    _geometry(left),
                    (host or left).notice.geometry(),
                    (_geometry(session.right), host.bar.geometry(), _buttons(host.bar))
                    if host
                    else None,
                    panel.geometry(),
                    panel.canvas.geometry(),
                    panel.canvas.bar.geometry(),
                    _buttons(panel),
                    [(line.key, rect) for line, rect in panel.canvas.placed],
                )
            )
        assert frames[0] == frames[1] == frames[2]


def _check_hover(host: QWidget, canvas: CaptionLineCanvas[Any], dark: bool) -> None:
    _leave(canvas)
    # Docked glass is painted by the host, beneath a transparent canvas.
    before = _render(host)
    assert canvas.colors.light != dark
    rows = [
        (line, rect)
        for line, rect in canvas.placed
        if rect.top() >= 10 and rect.bottom() < canvas.height()
    ]
    (target, rect), (_, other) = rows[-2:]
    assert target.key != canvas.focused_line
    x = round(rect.left()) - 2
    point = canvas.mapTo(host, QPoint(x, round(rect.center().y())))
    neighbor = canvas.mapTo(host, QPoint(x, round(other.center().y())))
    assert before.pixelColor(point).alpha() > 0
    _send_hover(canvas, rect.center())
    QApplication.processEvents()
    assert canvas.hovered_line == target.key
    after = _render(host)
    hover = after.pixelColor(point)
    assert abs(hover.lightness() - before.pixelColor(point).lightness()) >= 10
    assert after.pixelColor(neighbor) == before.pixelColor(neighbor)
    assert contrast(canvas.colors.text, hover.name()) >= 4.5
    assert contrast(canvas.colors.translation, hover.name()) >= 4.5
    _leave(canvas)
    assert canvas.hovered_line is None
    assert _render(host).pixelColor(point) == before.pixelColor(point)


@pytest.mark.parametrize("dark", [False, True])
@pytest.mark.parametrize("study", [False, True])
def test_side_panel_row_hover(qapp: QApplication, dark: bool, study: bool) -> None:
    with closing(Session(qapp)) as session:
        session.feed(*finished_updates(4))
        panel = session.open()
        panel.set_in_study(study)
        panel.set_theme(_theme(dark))
        panel.follow_look(CaptionLook() if dark else _light_look())
        panel.tabs["transcript"].click()
        # Sample the fully opened page, independently of the animation clock.
        panel.dock_reveal.setCurrentTime(panel.dock_reveal.duration())
        assert panel.graphicsEffect() is None
        _check_hover(panel, panel.canvas, dark)


@pytest.mark.parametrize("dark", [False, True])
def test_transcript_window_row_hover(qapp: QApplication, dark: bool) -> None:
    with closing(
        TranscriptWindow("Video", made_up(), DISCORD, TranscriptChoices())
    ) as window:
        window.animate = False
        window.resize(900, 600)
        window.set_theme(_theme(dark))
        window.follow_look(CaptionLook() if dark else _light_look())
        window.show()
        _check_hover(window, window.list, dark)


@pytest.mark.parametrize("dark", [False, True])
def test_history_row_hover(qapp: QApplication, dark: bool) -> None:
    with closing(history_archive()) as archive:
        header = chinese_video("hover", "Games", NOW, minutes=3, source="system")
        archive.add_session(header)
        archive.add_lines(header, review_lines(header))
        with closing(
            SessionPage(archive, header, now=NOW, zone=QTimeZone.utc())
        ) as page:
            page.resize(1040, 600)
            page.set_theme(_theme(dark))
            page.show()
            _check_hover(page, page.transcript, dark)
