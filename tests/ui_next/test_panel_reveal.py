"""Exercise the dock through the caption button and the real playback controls."""

from contextlib import ExitStack
from unittest.mock import patch

import pytest
from PySide6.QtCore import QAbstractAnimation, QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyle, QStyleOptionButton
from tests.ui_next import test_recording_playback_everywhere as playback
from tests.ui_next import test_side_panel as panels
from tests.ui_next.made_up import finished_updates, tab_stops
from tests.ui_next.test_side_panel_narrow_playback import _live_app

from polyglotic_desktop.core.listening.sources import WHOLE_SYSTEM
from polyglotic_desktop.ui_next.caption import canvas
from polyglotic_desktop.ui_next.kit import style
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.views.placement import Rect

recorded_panel = playback.recorded_panel
session = panels.session
LEFT = Qt.MouseButton.LeftButton
STOPPED = QAbstractAnimation.State.Stopped


def _open(caption):
    caption.show_band(True)
    QTest.mouseClick(caption.buttons["transcript"], LEFT)
    panel = (caption.host or caption).findChild(SidePanel)
    assert panel is not None and panel.isVisible()
    return panel


def _screen(widget):
    return QRect(widget.mapToGlobal(QPoint()), widget.size())


def _sample(host):
    # Grab the whole translucent window so the clipped page and gutter are included.
    image = host.grab().toImage()
    ratio = image.devicePixelRatio()
    return lambda x, y: image.pixelColor(int((x + 0.5) * ratio), int((y + 0.5) * ratio))


def _settled(panel):
    assert panel.dock_reveal.state() == STOPPED
    assert panel.mask().isEmpty()
    assert panel.graphicsEffect() is None


@pytest.mark.parametrize("left", [False, True])
def test_open_from_each_seam_and_cancel(qapp, recorded_panel, left):
    panel, _, _ = recorded_panel
    host = panel.window()
    QTest.mouseClick(panel.close_button, LEFT)
    host.setGeometry(1200 if left else 40, 100, 680, 500)
    before = _screen(host.canvas)
    with patch.object(canvas, "reduced_motion", return_value=False):
        assert _open(host) is panel
        _settled(panel)
        QTest.mouseClick(panel.tabs["transcript"], LEFT)
        playback.wait(
            lambda: (
                panel.recording.player is not None
                and panel.recording.player.isVisible()
            )
        )
        qapp.processEvents()
        player = panel.recording.player
        point = player.play.mapTo(host, player.play.rect().center())
        assert host.childAt(point) is player.play
        positions = _screen(panel), _screen(player.play), _screen(player.timeline)
        dock = panel.geometry()
        assert _screen(panel).top() == 105 and _screen(panel).bottom() == 594
        assert (
            (_screen(panel).right() + 1 == before.left())
            if left
            else (_screen(panel).left() == before.right() + 1)
        )
        seam, direction = (dock.right(), -1) if left else (dock.left(), 1)
        y = dock.center().y()
        sample = _sample(host)
        assert sample(seam, y).alpha() > 180
        assert sample(seam + direction * dock.width() // 2, y).alpha() > 180
        assert sample(seam + direction * (dock.width() - 8), y).alpha() > 180
        assert _screen(host.canvas) == before
        assert (
            _screen(panel),
            _screen(player.play),
            _screen(player.timeline),
        ) == positions
        _settled(panel)

        host.hide()
        host.show()
        _settled(panel)

        for action in ("resize", "host_resize", "reverse", "close"):
            QTest.mouseClick(panel.close_button, LEFT)
            _open(host)
            _settled(panel)
            if action == "resize":
                host.set_panel_width(320)
            elif action == "host_resize":
                host.resize(host.width(), host.height() + 10)
            elif action == "reverse":
                x = 40 if left else 1200
                host._set_place(Rect(x, 100, 680, host.height()))
                assert _screen(host.canvas) == QRect(x, 100, 680, host.height())
                assert (panel.x() == 0) is not left
            else:
                QTest.mouseClick(panel.close_button, LEFT)
                assert panel.isHidden()
            _settled(panel)


def test_popout_cancels_reveal(qapp, history_file):
    # The full Study host reopens the same history through independent readers.
    with (
        _live_app(history_file) as (built, listener),
        patch.object(canvas, "reduced_motion", return_value=False),
    ):
        listener.caption_updated(finished_updates(1, WHOLE_SYSTEM)[0])
        qapp.processEvents()
        caption = built.windows.windows["system"]
        caption.setGeometry(40, 100, 640, 500)
        panel = _open(caption)
        _settled(panel)
        QTest.mouseClick(panel.popout_button, LEFT)
        qapp.processEvents()
        assert not panel.docked_glass and panel.isVisible()
        _settled(panel)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_reduced_motion_opens_settled(qapp, session, theme):
    windows = session.windows
    windows.set_look(windows.look.with_panel(theme, app_dark=style.current().dark))
    windows.join()
    host = windows.joined_window
    assert host is not None
    host.setGeometry(40, 100, 1240, 500)
    host.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    previous = next(
        k for k, v in style.APP_TEXT_SIZES.items() if v == style.app_text_size()
    )
    with (
        patch.object(canvas, "reduced_motion", return_value=True),
        ExitStack() as cleanup,
    ):
        cleanup.callback(style.use_app_text_size, previous)
        for width, scale in ((360, "normal"), (320, "larger")):
            style.use_app_text_size(scale)
            windows.restyle()
            session.transcripts.restyle()
            host.set_panel_width(width)
            panel = _open(session.left)
            _settled(panel)
            sample = _sample(host)
            dock = panel.geometry()
            assert dock.width() == width
            assert (dock.top(), dock.bottom()) == (5, 494)
            assert sample(dock.right() - 12, 250).alpha() > 180
            assert sample(dock.right(), 5).alpha() == 0
            assert sample(dock.left(), 5).alpha() == 0
            assert sample(dock.left(), 250) != sample(dock.left() + 1, 250)
            assert sample(dock.left() - 3, 250).alpha() < 100
            for x in (100, dock.left() + 20):
                assert sample(x, 3).alpha() < 100
                assert sample(x, 7).alpha() > 100
                assert sample(x, 492).alpha() > 100
                assert sample(x, 496).alpha() < 100
            QTest.mouseClick(panel.close_button, LEFT)


@pytest.mark.parametrize("width", [320, 360])
@pytest.mark.parametrize("rtl", [False, True])
def test_live_transport_beside_volume(qapp, recorded_panel, width, rtl):
    panel, player, speaker = recorded_panel
    panel.window().set_panel_width(width)
    if rtl:
        panel.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
    panel.set_live_keys("Space")
    qapp.processEvents()
    assert panel.live.isHidden() and panel.live.parentWidget() is player
    assert player._transport_stretch is not None
    assert (
        player._transport_stretch.sizeHint().height() >= panel.live.sizeHint().height()
    )
    idle = player.play.text()
    y = _screen(player.play).top()
    QTest.mouseClick(player.play, LEFT)
    qapp.processEvents()
    assert player.play.text() != idle
    assert _screen(player.play).top() == y
    speaker.clock.now += 0.1
    playback.wait(lambda: player.timeline.value() > 0)
    assert _screen(player.play).top() == y
    QTest.keyClick(panel.canvas, Qt.Key.Key_PageDown)
    qapp.processEvents()
    assert not panel.model.scroll.following and panel.live.isVisible()
    assert _screen(player.play).top() == y
    QTest.keyClick(player.play, Qt.Key.Key_Space)
    qapp.processEvents()
    assert _screen(player.play).top() == y
    paused = player.timeline.value()
    assert player.play.text() == idle and 0 < paused < 200
    speaker.clock.now += 1
    QTest.qWait(60)
    assert player.timeline.value() == paused
    assert panel.live.isVisible() and panel.live.words.text()
    pill, play, step = map(_screen, (panel.live, player.play, player.next_caption))
    assert play.top() == y and pill.top() <= play.center().y() <= pill.bottom()
    assert _screen(player).contains(pill)
    if rtl:
        assert pill.right() < step.left() < play.left()
    else:
        assert pill.left() > step.right() > play.right()
    assert player.timeline.width() >= 104
    assert player.mute.isVisible() and player.volume.isVisible()
    assert _screen(player.mute).top() > _screen(player.timeline).bottom()
    QTest.mouseClick(player.mute, LEFT)
    assert player.volume.value() == 0
    QTest.mouseClick(panel.live, LEFT)
    qapp.processEvents()
    assert panel.model.scroll.following and panel.live.isHidden()
    assert _screen(player.play).top() == y


def _play_contents(play):
    # A cached button hint can mask a growing border until Play changes to Pause.
    option = QStyleOptionButton()
    play.initStyleOption(option)
    return play.style().subElementRect(
        QStyle.SubElement.SE_PushButtonContents, option, play
    )


def _transport_rows(player):
    bar = _screen(player)
    rows = {"player": (bar.top(), bar.height())}
    for control in (
        player.previous_caption,
        player.play,
        player.next_caption,
        player.timeline,
        player.speed,
        player.mute,
        player.volume,
    ):
        name = control.objectName() or control.accessibleName()
        rect = _screen(control)
        assert control.isVisible() and bar.contains(rect), name
        rows[name] = rect.top(), rect.height()
    return rows


@pytest.mark.parametrize("width", [320, 360])
@pytest.mark.parametrize("rtl", [False, True])
@pytest.mark.parametrize("glass", [True, False])
def test_transport_stable_through_focus_and_follow(
    qapp, recorded_panel, width, rtl, glass
):
    panel, player, speaker = recorded_panel
    host = panel.window()
    host.set_panel_width(width)
    panel.set_in_study(not glass)
    direction = Qt.LayoutDirection
    panel.setLayoutDirection(direction.RightToLeft if rtl else direction.LeftToRight)
    panel.set_live_keys("Space")
    host.activateWindow()
    qapp.processEvents()
    assert panel.width() == width and panel.docked_glass is glass
    dock, rows = _screen(panel), _transport_rows(player)
    play, live = player.play, panel.live

    def check(stage, *, following):
        qapp.processEvents()
        current = panel.recording.player
        assert current is not None and current.isVisible(), stage
        assert _screen(panel) == dock, stage
        assert dock.contains(_screen(current)), stage
        assert _transport_rows(current) == rows, stage
        assert current.timeline.width() >= 104, stage
        assert panel.model.scroll.following is following, stage
        assert live.parentWidget() is current and live.isVisible() != following, stage
        if not following:
            assert live.words.text() and _screen(current).contains(_screen(live)), stage
            assert not _screen(live).intersects(_screen(current.next_caption)), stage

    stops = tab_stops(host)
    prior = stops[stops.index(play) - 1]
    prior.setFocus()
    check("before Tab", following=True)
    assert prior.hasFocus()
    button, contents = _screen(play), _play_contents(play)
    edge = _sample(play)(0, play.height() // 2)
    QTest.keyClick(prior, Qt.Key.Key_Tab)
    check("keyboard focus", following=True)
    assert play.hasFocus() and _screen(play) == button
    assert _play_contents(play) == contents
    assert _sample(play)(0, play.height() // 2) != edge
    panel.canvas.setFocus()
    check("focus left Play", following=True)
    assert panel.canvas.hasFocus()

    # Scroll first so starting playback cannot be what makes the pill appear.
    QTest.keyClick(panel.canvas, Qt.Key.Key_PageUp)
    check("scroll while idle", following=False)
    play.setFocus(Qt.FocusReason.TabFocusReason)
    check("focus beside pill", following=False)
    assert play.hasFocus()
    idle = play.text()
    QTest.keyClick(play, Qt.Key.Key_Space)
    check("play", following=False)
    assert play.text() != idle and speaker.clips
    speaker.clock.now += 0.1
    playback.wait(lambda: player.timeline.value() > 0)
    check("mid-block", following=False)
    QTest.keyClick(play, Qt.Key.Key_Space)
    check("pause", following=False)
    paused = player.timeline.value()
    assert play.text() == idle and 0 < paused < 200
    speaker.clock.now += 1
    check("paused clock", following=False)
    assert player.timeline.value() == paused
    QTest.mouseClick(live, LEFT)
    check("back to live", following=True)

    QTest.mouseClick(panel.tabs["saved"], LEFT)
    qapp.processEvents()
    assert _screen(panel) == dock and panel.recording.player is None
    assert live.parentWidget() is panel and panel.footer.indexOf(live) >= 0
    QTest.mouseClick(panel.tabs["transcript"], LEFT)
    playback.wait(
        lambda: (
            panel.recording.player is not None and panel.recording.player.isVisible()
        )
    )
    check("reattached", following=True)


@pytest.mark.parametrize("joined", [False, True])
def test_open_dock_reflows_only_when_the_local_caption_changes(session, joined):
    if not joined:
        session.windows.separate()
    host = session.left.host or session.left
    panel = session.open()
    assert panel.window() is host
    columns = (session.left, session.right) if joined else (session.left,)
    width = 1200 if joined else 680
    resizes = []

    class ResizeLog(QObject):
        def eventFilter(self, watched, event):
            if event.type() == QEvent.Type.Resize:
                resizes.append((event.oldSize(), event.size()))
            return False

    with patch.object(host, "_areas", return_value=[Rect(0, 0, width + 520, 800)]):
        host.set_panel_width(360)
        host._set_place(Rect(40, 100, width, 405))
        log = ResizeLog()
        host.installEventFilter(log)
        for x, y, h, count in (
            (40, 100, 405, 0),
            (40, 285, 220, 1),
            (40, 285, 220, 0),
            (40, 100, 405, 1),
            (480, 100, 405, 1),
            (480, 100, 405, 0),
            (40, 100, 405, 1),
        ):
            resizes.clear()
            host._set_place(Rect(x, y, width, h))
            dock_x = x + width if x == 40 else x - 360
            assert _screen(panel) == QRect(dock_x, 100, 360, 400)
            assert _screen(host) == QRect(min(x, dock_x), 100, width + 360, 405)
            canvases = [_screen(column.canvas) for column in columns]
            assert canvases[0].left() == x and canvases[-1].right() == x + width - 1
            assert [(c.y(), c.height()) for c in canvases] == [(y, h)] * len(columns)
            assert resizes == [(host.size(), host.size())] * count
        host.removeEventFilter(log)
