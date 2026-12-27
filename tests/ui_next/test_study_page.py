"""The live sidebar opens the same captions and Side panel in the app."""

from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter

import pytest
from PySide6.QtCore import QEvent, QLocale, QPoint, Qt
from PySide6.QtGui import QCursor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QLabel,
    QMenu,
    QPushButton,
    QSplitter,
    QToolButton,
    QWidget,
)
from tests.ui.fakes import FakeAppList, MemorySettingsStore
from tests.ui_next.capture import assert_png_capture
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.recorded_captions import EN, clause, finished

from polyglotic_desktop.core.listening.sources import (
    WHOLE_SYSTEM,
    SourceId,
    SourceLabel,
)
from polyglotic_desktop.main import (
    Interface,
    new_interface,
    wire_caption_windows,
    wire_transcripts,
)
from polyglotic_desktop.main.qt_listener import QtListener
from polyglotic_desktop.os_words import pc_or_mac
from polyglotic_desktop.ui.app import ConnectionState, DesktopApp
from polyglotic_desktop.ui.interface_language import install
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.joined_window import JoinedWindow
from polyglotic_desktop.ui_next.kit.controls import GlyphButton, Segmented
from polyglotic_desktop.ui_next.kit.glyphs import Glyph
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.study_page import (
    DETACHED_KEY,
    EXPANDED_KEY,
    SPLIT_SHARE_KEY,
    StudyPage,
)

APP = "system"
FRAME_MS = 16
"""Frame budget in milliseconds."""
FRAME_COUNT = 30
"""Number of caption updates in the Study frame sample."""


@contextmanager
def running(store: MemorySettingsStore, *, joined: bool = False) -> Iterator[Interface]:
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    built.windows.set_captioned([(APP, WHOLE_SYSTEM)])
    desktop.set_connection(ConnectionState.LISTENING)
    listener = QtListener(desktop, None)
    listener.caption_updated(
        finished(
            "first",
            clause("请把蓝色笔记本带过来。", "Bring the blue notebook."),
            source=WHOLE_SYSTEM,
        )
    )
    built.hub.window.resize(1100, 680)
    built.hub.window.show()
    if joined:
        built.windows.set_captioned([(APP, WHOLE_SYSTEM), ("Video", SourceId("video"))])
        built.windows.join()
    QApplication.processEvents()
    try:
        yield built
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture
def store(qapp: QApplication) -> MemorySettingsStore:
    return MemorySettingsStore({"whole_system": True, "history_enabled": False})


def open_study(built: Interface) -> QSplitter:
    window = built.hub.window
    assert window.live_strips[0].isVisible()
    window.live_strips[0].click()
    QApplication.processEvents()
    assert window.current == "study"
    split = window.findChild(QSplitter, "study.divider")
    assert split is not None
    return split


def press(split: QSplitter, action: str) -> None:
    button = split.window().findChild(QAbstractButton, f"study.{action}")
    assert button is not None and button.isVisible()
    button.click()
    QApplication.processEvents()


def pane(split: QSplitter, index: int) -> QWidget:
    widget = split.widget(index)
    assert widget is not None
    return widget


def test_study_layout_choice_tracks_visible_panes(store: MemorySettingsStore) -> None:
    def check(split: QSplitter, selected: str) -> list[QPushButton]:
        control = split.window().findChild(Segmented, "study.layout")
        assert control is not None and control.isVisible()
        buttons = control.buttons
        assert [b.text() for b in buttons] == [
            "Captions only",
            "Show both",
            "Panel only",
        ]
        assert all(b.isVisible() and b.isEnabled() for b in buttons)
        assert [b.text() for b in buttons if b.isChecked()] == [selected]
        assert [pane(split, i).isVisible() for i in range(2)] == [
            selected != "Panel only",
            selected != "Captions only",
        ]
        return buttons

    with running(store) as built:
        window = built.hub.window
        assert window.current == "home"
        window.activateWindow()
        split = open_study(built)
        captions, both, panel = check(split, "Show both")
        QTest.mouseClick(captions, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        check(split, "Captions only")
        assert captions.hasFocus()
        QTest.keyClick(captions, Qt.Key.Key_Tab)
        assert both.hasFocus()
        QTest.keyClick(both, Qt.Key.Key_Space)
        QApplication.processEvents()
        check(split, "Show both")
        QTest.keyClick(both, Qt.Key.Key_Tab)
        assert panel.hasFocus()
        QTest.keyClick(panel, Qt.Key.Key_Space)
        QApplication.processEvents()
        check(split, "Panel only")
        assert panel.hasFocus()

    with running(store) as reopened:
        split = open_study(reopened)
        captions, both, panel = check(split, "Panel only")
        for button in (captions, panel, both):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            check(split, button.text())


@pytest.fixture
def german(qapp: QApplication) -> Iterator[None]:
    locale = QLocale()
    translators = install(qapp, "de")
    try:
        yield
    finally:
        for translator in translators:
            qapp.removeTranslator(translator)
            translator.deleteLater()
        QLocale.setDefault(locale)


def test_study_glyph_actions_keep_layout(
    store: MemorySettingsStore, german: None
) -> None:
    with running(store) as built:
        window = built.hub.window
        split = open_study(built)
        caption = built.windows.windows[APP]
        panel = split.findChild(SidePanel)
        assert panel is not None
        swap = window.findChild(QToolButton, "study.swap")
        pop = window.findChild(QToolButton, "study.detach")
        assert swap is not None and pop is not None
        assert not swap.icon().isNull() and swap.size() == pop.size()
        assert isinstance(pop, GlyphButton) and pop.glyph == Glyph.SHOW_IN_TRANSCRIPT
        assert swap.accessibleName() == "Seiten tauschen"
        for button, name, tip in (
            (swap, "Swap sides", "Switch captions and Side panel left and right"),
            (
                pop,
                "Pop out captions",
                "Float captions in their own window while the panel stays here",
            ),
        ):
            assert button.isVisible() and button.isEnabled() and not button.text()
            assert button.accessibleName() == QApplication.translate("StudyPage", name)
            assert button.toolTip() == QApplication.translate("StudyPage", tip)
        assert pane(split, 0).isAncestorOf(caption)
        QTest.mouseClick(swap, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert pane(split, 0).isAncestorOf(panel)
        assert pane(split, 1).isAncestorOf(caption)
        sizes = split.sizes()
        QTest.mouseClick(pop, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        status = window.findChild(QLabel, "study.status")
        assert status is not None and status.isVisible()
        assert caption.isWindow() and caption.isVisible() and panel.isVisible()
        assert not swap.isVisible() and not pop.isVisible()
        back = window.findChild(QPushButton, "study.return")
        assert back is not None and back.isVisible()
        QTest.mouseClick(back, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        assert not status.isVisible() and not back.isVisible()
        assert swap.isVisible() and pop.isVisible()
        assert pane(split, 0).isAncestorOf(panel) and panel.isVisible()
        assert pane(split, 1).isAncestorOf(caption) and caption.isVisible()
        assert split.sizes() == sizes
        choice = window.findChild(Segmented, "study.layout")
        assert choice is not None and choice.isVisible()
        assert [b.text() for b in choice.buttons if b.isChecked()] == [
            "Beides anzeigen"
        ]


def click_title(caption: CaptionWindow, action: str) -> None:
    if caption.host is None:
        caption.show_band(True)
    else:
        caption.host.show_bands(True)
    button = caption.buttons[action]
    if button.isVisible():
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    else:
        more = caption._band.overflow_button
        assert more.isVisible()
        QTest.mouseClick(more, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        item = next(
            a
            for a in menu.actions()
            if a.objectName() == f"caption_window.band.more.{action}"
        )
        item.trigger()
    QApplication.processEvents()


@pytest.mark.parametrize("joined", [False, True])
def test_home_caption_popout_round_trip(
    store: MemorySettingsStore, joined: bool
) -> None:
    with running(store, joined=joined) as built:
        caption = built.windows.windows[APP]
        host = caption.host or caption
        assert isinstance(host, JoinedWindow) == joined
        split = open_study(built)
        assert split.isAncestorOf(host) and host.isVisible()
        click_title(caption, "saved_sentences")
        assert host.isWindow() and host.isVisible() and not split.isAncestorOf(host)
        assert store.values[DETACHED_KEY] is True
        click_title(caption, "saved_sentences")
        assert split.isAncestorOf(host) and host.isVisible() and not host.isWindow()
        assert store.values[DETACHED_KEY] is False


@pytest.mark.parametrize("joined", [False, True])
def test_popped_out_title_toggles_same_side_panel(
    store: MemorySettingsStore, joined: bool
) -> None:
    with running(store, joined=joined) as built:
        caption = built.windows.windows[APP]
        host = caption.host or caption
        assert isinstance(host, JoinedWindow) == joined
        split = open_study(built)
        panel = split.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        panel.tabs["words"].click()
        click_title(caption, "transcript")
        assert not panel.isVisible()
        click_title(caption, "transcript")
        assert panel.isVisible()
        press(split, "detach")
        click_title(caption, "transcript")
        assert panel.window() is host and panel.isVisible()
        assert panel.tabs["words"].isChecked()
        click_title(caption, "transcript")
        assert host.isVisible() and not (panel.window() is host and panel.isVisible())
        click_title(caption, "transcript")
        assert panel.window() is host and panel.isVisible()
        click_title(caption, "saved_sentences")
        assert split.isAncestorOf(host) and split.isAncestorOf(panel)
        assert panel.tabs["words"].isChecked() and panel.isVisible()


@pytest.mark.parametrize("joined", [False, True])
def test_you_bar_clears_scroll_lane_at_each_size(
    store: MemorySettingsStore, joined: bool
) -> None:
    with running(store, joined=joined) as built:
        caption = built.windows.windows[APP]
        assert (caption.host is not None) == joined
        caption.set_show_mic(True)
        assert caption.mic is not None
        split = open_study(built)
        now = caption.clock()
        caption.clock = lambda: now
        caption.receive(finished("mine", clause("Hi"), source=caption.mic, language=EN))
        caption.canvas.repaint()
        now += 10.0  # let the new row slide into view before sampling its bar
        for floating in (False, True):
            if floating:
                press(split, "detach")
                (caption.host or caption).resize(1100, 540)
            sizes = set()
            for step in range(6, 41):
                built.windows.set_language_size(caption, "en", step / 10)
                caption.canvas.repaint()
                now += 10.0
                for visible in (False, True):
                    caption.scroll_bar.setVisible(visible)
                    image = caption.canvas.grab().toImage()
                    line, laid, rect = caption.canvas.placed[-1]
                    assert line.by_you and laid.label is not None
                    sizes.add(laid.rows[0].layout.font().pixelSize())
                    edge = caption.canvas.width() - 16
                    assert edge < caption.scroll_bar.x()
                    for layout in (laid.label, laid.rows[0].layout):
                        right = rect.x() + layout.lineAt(0).naturalTextRect().right()
                        assert right == pytest.approx(edge - 8, abs=1.5)
                    y = int(rect.center().y())
                    assert 0 <= y < image.height()
                    assert image.pixel(edge - 2, y) != image.pixel(edge + 1, y)
            assert len(sizes) > 1


def test_live_opens_the_existing_panel_and_captions(store: MemorySettingsStore) -> None:
    with running(store) as built:
        caption = built.windows.windows[APP]
        caption.controls["transcript"].trigger()
        QApplication.processEvents()
        panel = caption.findChild(SidePanel)
        assert panel is not None and panel.isVisible()
        panel.tabs["transcript"].click()
        panel.search.setText("notebook")
        assert_png_capture(built.hub.window)
        assert_png_capture(caption)

        split = open_study(built)
        assert split.findChild(CaptionWindow) is caption
        assert split.findChild(SidePanel) is panel
        assert panel.tabs["transcript"].isChecked()
        assert panel.search.text() == "notebook"
        assert panel.isVisible() and caption.isVisible()
        expected_label = pc_or_mac(
            "Everything the PC plays", "Everything the Mac plays"
        )
        assert caption.label.name == expected_label
        assert [row.text for line in caption.view.lines for row in line.rows] == [
            "请把蓝色笔记本带过来。",
            "Bring the blue notebook.",
        ]
        assert [row.text for line in panel.canvas.lines for row in line.rows] == [
            "请把蓝色笔记本带过来。",
            "Bring the blue notebook.",
        ]
        assert panel.canvas.lines[0].label == caption.label.name
        assert_png_capture(built.hub.window)


def test_study_updates_transcript_source_label_when_caption_bar_label_changes(
    store: MemorySettingsStore,
) -> None:
    with running(store) as built:
        split = open_study(built)
        caption = built.windows.windows[APP]
        panel = split.findChild(SidePanel)
        assert panel is not None
        panel.tabs["transcript"].click()
        QApplication.processEvents()
        assert panel.canvas.lines[0].label == caption.label.name

        built.windows.set_labels(
            {
                **built.windows.labels,
                WHOLE_SYSTEM: SourceLabel("Desk audio", "#6acbe9"),
            },
            built.windows.you,
        )
        QApplication.processEvents()
        assert caption.label.name == "Desk audio"
        assert panel.canvas.lines[0].label == "Desk audio"


def test_the_divider_drags_and_either_pane_can_fill_the_window(
    store: MemorySettingsStore,
) -> None:
    with running(store) as built:
        split = open_study(built)
        handle = split.handle(1)
        at = handle.rect().center()
        old = split.sizes()
        QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=at)
        QTest.mouseMove(handle, at + QPoint(75, 0))
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        resized = split.sizes()
        assert resized[0] > old[0] and resized[1] < old[1]

        press(split, "expand_captions")
        assert [pane(split, i).isVisible() for i in range(2)] == [True, False]
        assert_png_capture(built.hub.window)
        press(split, "both")
        assert split.sizes() == resized
        press(split, "expand_panel")
        assert [pane(split, i).isVisible() for i in range(2)] == [False, True]
        assert_png_capture(built.hub.window)
        press(split, "both")
        assert split.sizes() == resized


def test_swapped_sides_survive_a_new_interface(store: MemorySettingsStore) -> None:
    with running(store) as built:
        split = open_study(built)
        assert pane(split, 0).objectName() == "study.captions"
        press(split, "swap")
        assert pane(split, 0).objectName() == "study.panel"
        assert_png_capture(built.hub.window)
    with running(store) as reopened:
        assert pane(open_study(reopened), 0).objectName() == "study.panel"


def test_detach_and_return_keep_the_overlay_rectangle_and_panel_state(
    store: MemorySettingsStore,
) -> None:
    with running(store) as built:
        caption = built.windows.windows[APP]
        original = caption.frameGeometry()
        split = open_study(built)
        panel = split.findChild(SidePanel)
        assert panel is not None
        panel.tabs["words"].click()
        in_study = caption.geometry()
        press(split, "detach")
        assert caption.isWindow() and caption.isVisible()
        assert caption.frameGeometry() == original
        assert panel.window() is built.hub.window and panel.isVisible()
        assert_png_capture(caption)
        assert_png_capture(built.hub.window)
        press(split, "return")
        assert split.findChild(CaptionWindow) is caption
        assert split.findChild(SidePanel) is panel
        assert panel.tabs["words"].isChecked()
        assert caption.geometry() == in_study
        assert_png_capture(built.hub.window)
        press(split, "detach")
        assert caption.frameGeometry() == original
        print("Detach and second detach: 0 px from the original overlay rectangle")


def test_closing_study_without_a_tray_restores_the_overlay(
    store: MemorySettingsStore,
) -> None:
    with running(store) as built:
        caption = built.windows.windows[APP]
        original = caption.frameGeometry()
        window = built.hub.window
        window.keep_in_tray = False
        window.no_tray = True
        built.hub.desktop.settings.update(tray_note_shown=True)
        open_study(built)

        window.close()
        QApplication.processEvents()

        assert not window.isVisible()
        assert caption.isWindow() and caption.isVisible()
        assert caption.frameGeometry() == original


def test_tray_close_restores_the_overlay_and_keeps_other_pages(
    store: MemorySettingsStore,
) -> None:
    with running(store) as built:
        caption = built.windows.windows[APP]
        original = caption.frameGeometry()
        window = built.hub.window
        window.keep_in_tray = True
        open_study(built)

        window.close()
        QApplication.processEvents()

        assert not window.isVisible()
        assert caption.isWindow() and caption.isVisible()
        assert caption.frameGeometry() == original

        window.show()
        window.go_to("settings")
        window.close()
        QApplication.processEvents()

        assert not window.isVisible()
        assert window.current == "settings"


@pytest.mark.timing
def test_live_caption_frames_in_study_fit_16_ms(store: MemorySettingsStore) -> None:
    with running(store) as built:
        split = open_study(built)
        panel = split.findChild(SidePanel)
        assert panel is not None
        panel.tabs["transcript"].click()
        QApplication.processEvents()
        listener = QtListener(built.hub.desktop, None)
        frames = []
        for index in range(FRAME_COUNT):
            update = finished(
                f"study-{index}",
                clause(f"Bring notebook number {index}."),
                source=WHOLE_SYSTEM,
            )
            start = perf_counter()
            listener.caption_updated(update)
            QApplication.processEvents()
            QApplication.processEvents()
            frames.append((perf_counter() - start) * 1000)
        p95 = sorted(frames)[28]
        print(
            f"Study caption frame p95 {p95:.2f} ms, max {max(frames):.2f} ms ({FRAME_COUNT})"
        )
        caption = built.windows.windows[APP]
        assert (
            caption.view.lines[-1].rows[0].text
            == f"Bring notebook number {FRAME_COUNT - 1}."
        )
        if not budgets_not_judged():
            assert p95 <= FRAME_MS


@contextmanager
def running_two(store: MemorySettingsStore) -> Iterator[Interface]:
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    src_a, src_b = SourceId("app-1"), SourceId("app-2")
    built.windows.set_labels(
        {
            src_a: SourceLabel("Browser", "#6acbe9"),
            src_b: SourceLabel("Video", "#c98ad8"),
        },
        "You",
    )
    built.windows.set_captioned([("Browser", src_a), ("Video", src_b)])
    built.windows.separate()
    desktop.set_connection(ConnectionState.LISTENING)
    listener = QtListener(desktop, None)
    listener.caption_updated(
        finished("a-1", clause("Browser line", "Browser translation"), source=src_a)
    )
    listener.caption_updated(
        finished("b-1", clause("Video line", "Video translation"), source=src_b)
    )
    built.hub.window.resize(1100, 680)
    QApplication.processEvents()
    try:
        yield built
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.row(5)
def test_row5_caption_bar_open_in_polyglotic_opens_that_window_in_study_and_raises_hub(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore(
        {"whole_system": False, "apps": ["Browser", "Video"], "history_enabled": False}
    )
    with running_two(store) as built:
        window = built.hub.window
        window.hide()
        QApplication.processEvents()
        assert not window.isVisible()

        video = built.windows.windows["Video"]
        browser = built.windows.windows["Browser"]
        video._show_band(True)
        QTest.mouseClick(video.buttons["saved_sentences"], Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert window.isVisible()
        assert window.current == "study"
        study = window.findChild(StudyPage)
        assert study is not None
        assert study.title_label.text() == "Video"
        assert video.in_study and not browser.in_study

        # Joined windows also open together in Study with relaxed minimum width
        # and working hover-band checks inside Study.
        window.go_to("home")
        built.windows.join()
        window.hide()
        QApplication.processEvents()
        joined = built.windows.joined_window
        assert isinstance(joined, JoinedWindow)
        joined.show_bands(True)
        QTest.mouseClick(video.buttons["saved_sentences"], Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert window.isVisible()
        assert window.current == "study"
        assert joined.in_study
        assert joined.minimumWidth() == 0
        assert study.title_label.text() == "Browser · Video"
        joined.show_bands(True)
        joined.pointer = lambda: joined.mapToGlobal(joined.rect().center())
        joined._check_still_over()
        assert joined.band_shown


@pytest.mark.row(51)
def test_row51_open_key_o_and_rebound_key_open_study_while_find_stays_editable(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore(
        {"whole_system": False, "apps": ["Browser", "Video"], "history_enabled": False}
    )
    with running_two(store) as built:
        window = built.hub.window
        window.hide()
        browser = built.windows.windows["Browser"]
        video = built.windows.windows["Video"]
        browser.move(40, 60)
        video.move(760, 60)
        QApplication.processEvents()
        saved_cursor = QCursor.pos()
        try:
            QCursor.setPos(video.mapToGlobal(video.caption_rect().center()))
            QTest.keyClick(browser, Qt.Key.Key_O)
            QApplication.processEvents()

            assert window.isVisible()
            assert window.current == "study"
            assert video.in_study and not browser.in_study

            # Rebinding WindowAction.OPEN moves Study entry to the new key.
            window.go_to("home")
            window.hide()
            built.hub.desktop.settings.update(window_keys={"open": "f3"})
            QApplication.processEvents()
            QTest.keyClick(video, Qt.Key.Key_O)
            QApplication.processEvents()
            assert not window.isVisible()

            QTest.keyClick(video, Qt.Key.Key_F3)
            QApplication.processEvents()
            assert window.isVisible()
            assert window.current == "study"
            assert video.in_study

            # Typing O in the Side panel's search box edits text, not window OPEN.
            built.hub.desktop.settings.update(window_keys={"open": "o"})
            QApplication.processEvents()
            panel = window.findChild(SidePanel)
            assert panel is not None
            panel.tabs["transcript"].click()
            window.activateWindow()
            panel.search.setFocus()
            QApplication.processEvents()
            QTest.keyClicks(panel.search, "o")
            QApplication.processEvents()
            assert panel.search.text() == "o"
            assert window.current == "study"
        finally:
            QCursor.setPos(saved_cursor)


@pytest.mark.row(13)
def test_row13_home_open_session_opens_study_with_live_header_and_follows_rename(
    qapp: QApplication,
) -> None:
    store = MemorySettingsStore(
        {"whole_system": False, "apps": ["Discord"], "history_enabled": False}
    )
    desktop = DesktopApp(store, None, FakeAppList())
    built = new_interface(desktop, store, None, per_app=True)
    wire_caption_windows(built.windows, desktop, lambda: None)
    wire_transcripts(built.transcripts, desktop)
    src = SourceId("app-1")
    built.windows.set_labels({src: SourceLabel("Discord", "#4dd0e1")}, "You")
    built.windows.set_captioned([("Discord", src)])
    desktop.set_connection(ConnectionState.LISTENING)
    built.hub.window.resize(1100, 680)
    built.hub.window.show()
    QApplication.processEvents()
    try:
        row = built.hub.home.picker_card.rows["Discord"]
        assert row.transcript.isVisible()
        QTest.mouseClick(row.transcript, Qt.MouseButton.LeftButton)
        QApplication.processEvents()

        assert built.hub.window.current == "study"
        study = built.hub.window.findChild(StudyPage)
        assert study is not None
        header = study.findChild(QWidget, "study.header")
        badge = study.findChild(QLabel, "study.live_badge")
        assert header is not None and header.isVisible()
        assert badge is not None and badge.text() == "Live"
        assert study.title_label.text() == "Discord"

        built.windows.set_labels(
            {src: SourceLabel("Evening stream", "#4dd0e1")},
            built.windows.you,
        )
        QApplication.processEvents()
        assert study.title_label.text() == "Evening stream"
    finally:
        desktop.close()
        built.close()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.mark.row(14)
def test_row14_divider_share_and_expanded_pane_survive_a_new_interface(
    store: MemorySettingsStore,
) -> None:
    with running(store) as built:
        split = open_study(built)
        handle = split.handle(1)
        at = handle.rect().center()
        QTest.mousePress(handle, Qt.MouseButton.LeftButton, pos=at)
        QTest.mouseMove(handle, at + QPoint(140, 0))
        QTest.mouseRelease(handle, Qt.MouseButton.LeftButton)
        QApplication.processEvents()
        dragged = split.sizes()
        assert dragged[0] > dragged[1]
        saved_share = store.values.get(SPLIT_SHARE_KEY)
        assert isinstance(saved_share, float) and saved_share > 0.55

    with running(store) as reopened:
        split = open_study(reopened)
        restored = split.sizes()
        assert restored[0] > restored[1]

        press(split, "expand_panel")
        assert store.values.get(EXPANDED_KEY) == "panel"
        assert [pane(split, i).isVisible() for i in range(2)] == [False, True]

    with running(store) as expanded_again:
        split = open_study(expanded_again)
        assert [pane(split, i).isVisible() for i in range(2)] == [False, True]
        press(split, "both")
        assert [pane(split, i).isVisible() for i in range(2)] == [True, True]
        assert split.sizes()[0] > split.sizes()[1]


@pytest.mark.row(15)
def test_row15_popped_out_arrangement_shows_status_survives_restart_and_o_returns_captions(
    store: MemorySettingsStore,
) -> None:
    with running(store) as built:
        split = open_study(built)
        study = built.hub.window.findChild(StudyPage)
        assert study is not None
        assert not study.status_label.isVisible()

        press(split, "detach")
        assert store.values.get(DETACHED_KEY) is True
        assert study.status_label.isVisible()
        assert "floating" in study.status_label.text().lower()

    with running(store) as reopened:
        caption = reopened.windows.windows[APP]
        split = open_study(reopened)
        study = reopened.hub.window.findChild(StudyPage)
        assert study is not None
        assert caption.isWindow() and caption.isVisible()
        assert not caption.in_study
        assert study.status_label.isVisible()
        ret = split.window().findChild(QPushButton, "study.return")
        assert ret is not None and ret.isVisible()

        # Pressing O on the floating caption window returns captions into Study.
        QTest.keyClick(caption, Qt.Key.Key_O)
        QApplication.processEvents()
        assert caption.in_study
        assert store.values.get(DETACHED_KEY) is False
        assert not study.status_label.isVisible()


def _sample_button_state(
    button: QPushButton,
    track: str,
    state: object,
) -> tuple[str, str]:
    from PySide6.QtGui import QColor, QPainter, QPixmap
    from PySide6.QtWidgets import QStyle, QStyleOptionButton

    option = QStyleOptionButton()
    button.initStyleOption(option)
    option.state = state  # type: ignore[assignment]
    pixmap = QPixmap(button.size())
    pixmap.fill(QColor(track))
    painter = QPainter(pixmap)
    button.style().drawControl(
        QStyle.ControlElement.CE_PushButton, option, painter, button
    )
    painter.end()
    image = pixmap.toImage()
    return (
        image.pixelColor(10, 4).name(),
        image.pixelColor(10, 0).name(),
    )


def test_segmented_buttons_are_flat_and_keep_distinct_states_in_both_themes(
    qapp: QApplication,
) -> None:
    from PySide6.QtGui import QColor
    from PySide6.QtWidgets import QHBoxLayout, QStyle

    from polyglotic_desktop.ui import theme
    from polyglotic_desktop.ui_next.kit import style

    light_palette = theme.MARGIN.light
    light_theme = style.Theme(
        tokens={k: getattr(light_palette, k) for k in style.MARGIN_DARK},
        dark=False,
    )
    for app_theme in (style.Theme(), light_theme):
        host = QWidget()
        host.setObjectName("Page")
        host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        row = QHBoxLayout(host)
        control = Segmented(
            [
                ("captions", "Captions only"),
                (None, "Show both"),
                ("panel", "Panel only"),
            ],
            None,
        )
        control.setObjectName("study.layout")
        row.addWidget(control)
        host.setStyleSheet(style.stylesheet(app_theme))
        host.show()
        qapp.processEvents()
        try:
            assert all(button.isFlat() for button in control.buttons)
            track = app_theme["SURFACE_2"]
            focus_hex = QColor(app_theme["FOCUS"]).name()
            captions, both, _ = control.buttons
            base = QStyle.StateFlag.State_Enabled | QStyle.StateFlag.State_Active
            rest_fill, rest_edge = _sample_button_state(captions, track, base)
            hover_fill, _ = _sample_button_state(
                captions, track, base | QStyle.StateFlag.State_MouseOver
            )
            checked_fill, checked_edge = _sample_button_state(
                both, track, base | QStyle.StateFlag.State_On
            )
            checked_hover_fill, checked_hover_edge = _sample_button_state(
                both,
                track,
                base | QStyle.StateFlag.State_On | QStyle.StateFlag.State_MouseOver,
            )
            _, focus_edge = _sample_button_state(
                captions, track, base | QStyle.StateFlag.State_HasFocus
            )
            _, checked_focus_edge = _sample_button_state(
                both,
                track,
                base | QStyle.StateFlag.State_On | QStyle.StateFlag.State_HasFocus,
            )
            assert rest_fill == QColor(track).name()
            assert rest_edge == QColor(track).name()
            assert hover_fill != rest_fill
            assert hover_fill != checked_fill
            assert checked_fill != rest_fill
            assert checked_hover_fill == checked_fill
            assert checked_hover_edge == checked_edge
            assert focus_edge == focus_hex
            assert checked_focus_edge == focus_hex
        finally:
            host.close()
            host.deleteLater()


def test_segmented_never_paints_native_button_bevel_without_button_stylesheet(
    qapp: QApplication,
) -> None:
    from PySide6.QtWidgets import QHBoxLayout

    host = QWidget()
    host.setObjectName("bg")
    host.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    host.setStyleSheet(
        "QWidget#bg { background: #1f2532; } QPushButton { color: #e9ecf1; }"
    )
    row = QHBoxLayout(host)
    control = Segmented(
        [
            ("captions", "Captions only"),
            (None, "Show both"),
            ("panel", "Panel only"),
        ],
        None,
    )
    row.addWidget(control)
    host.show()
    qapp.processEvents()
    try:
        assert all(button.isFlat() for button in control.buttons)
        image = host.grab().toImage()
        for button in control.buttons:
            # Fusion skips the native bevel for flat unchecked buttons, while a
            # checked button with no background stylesheet still uses QPalette.
            if button.isChecked():
                continue
            origin = button.mapTo(host, button.rect().topLeft())
            # Corner pixels must stay on the dark track rather than painting a
            # light native platform button bevel (#bcbec2 / #656970).
            assert image.pixelColor(origin.x() + 10, origin.y() + 4).lightnessF() < 0.3
            assert image.pixelColor(origin.x() + 10, origin.y()).lightnessF() < 0.3
    finally:
        host.close()
        host.deleteLater()
