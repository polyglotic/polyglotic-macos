"""Shared live transcript canvas, routing, and side-panel pop-out tests."""

from collections.abc import Iterator
from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QGuiApplication, QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton
from tests.ui.fakes import WindowStore
from tests.ui_next.made_up import (
    DISCORD,
    EN,
    OTHER_APP,
    Views,
    finished_updates,
    made_up,
)
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.render.caption_layout import cursor_x
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_canvas import (
    LINES_LAID_OUT,
    CaptionLineCanvas,
)
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.captions import TRANSCRIPT_LINES
from polyglotic_desktop.ui_next.views.placement import Rect
from polyglotic_desktop.ui_next.views.transcript import Transcript

__all__ = ["DISCORD", "Views", "made_up"]


@pytest.fixture
def canvas(qapp: QApplication) -> Iterator[CaptionLineCanvas[Transcript]]:
    shown = CaptionLineCanvas(made_up())
    shown.motion_reduced = lambda: True
    shown.resize(900, 600)
    shown.show()
    qapp.processEvents()
    yield shown
    shown.close()
    shown.deleteLater()
    qapp.processEvents()


@pytest.fixture
def both(
    qapp: QApplication,
) -> Iterator[tuple[CaptionWindows, Transcripts, WindowStore]]:
    store = WindowStore()
    areas = [Rect(0, 0, 1920, 1040)]
    windows = CaptionWindows(store, MIC, lambda: areas)
    windows.set_labels({APP: DISCORD, OTHER_APP: SourceLabel("Zoom", "#a5d66f")}, "You")
    transcripts = Transcripts(windows, store, areas=lambda: areas)
    windows.set_captioned([("Discord.exe", APP), ("Zoom.exe", OTHER_APP)])
    yield windows, transcripts, store
    transcripts.close()
    windows.close()


def test_drag_copies_the_word_after_an_emoji_on_a_wrapped_row(
    qapp: QApplication,
) -> None:
    transcript = made_up(0)
    update = next(iter(finished_updates(1)))
    transcript.apply(
        replace(update, clauses=(Clause("Word " * 30 + "🔭 telescope ahead."),))
    )
    shown = CaptionLineCanvas(transcript)
    shown.motion_reduced = lambda: True
    shown.resize(720, 500)
    shown.show()
    qapp.processEvents()
    try:
        ((_, laid, at),) = shown.drawn
        row = next(row for row in laid.rows if "telescope" in row.row.text)
        assert row.visual_line > 0
        text = row.row.text
        start = text.index("telescope")
        visual = row.layout.lineAt(0)

        def point(offset: int) -> QPoint:
            units = len(text[:offset].encode("utf-16-le")) // 2
            return QPoint(
                round(at.x() + cursor_x(visual, units)),
                round(at.y() + row.top + visual.height() / 2),
            )

        for kind, where, buttons in (
            (
                QMouseEvent.Type.MouseButtonPress,
                point(start),
                Qt.MouseButton.LeftButton,
            ),
            (
                QMouseEvent.Type.MouseMove,
                point(start + len("telescope")),
                Qt.MouseButton.LeftButton,
            ),
            (
                QMouseEvent.Type.MouseButtonRelease,
                point(start + len("telescope")),
                Qt.MouseButton.NoButton,
            ),
        ):
            event = QMouseEvent(
                kind,
                where,
                shown.mapToGlobal(where),
                Qt.MouseButton.LeftButton,
                buttons,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(shown, event)
        shown._input.copy_selection()
        assert QGuiApplication.clipboard().text() == "telescope"
    finally:
        shown.close()


def test_a_transcript_per_app_collects_with_its_panel_closed(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    _, transcripts, _ = both
    for update in finished_updates(3) + finished_updates(2, OTHER_APP):
        transcripts.apply(update)
    assert len(transcripts.transcripts["Discord.exe"].lines) == 3
    assert len(transcripts.transcripts["Zoom.exe"].lines) == 2
    assert not transcripts.is_open("Discord.exe")
    assert [a.text() for a in transcripts.menu.actions()] == ["Discord", "Zoom"]


def test_show_routes_to_side_panel_and_is_open(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    opened: list[bool] = []
    transcripts.opened.connect(lambda: opened.append(True))
    windows.separate()
    transcripts.show("Discord.exe")
    qapp.processEvents()
    assert transcripts.is_open("Discord.exe")
    assert opened == [True]
    panel = transcripts.side_panels.shown[windows.windows["Discord.exe"]]
    assert panel.isVisible()


def test_side_panel_popout_session_routes_through_open_session_window(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    windows.separate()
    popped: list[str] = []

    def _pop(key: str) -> bool:
        popped.append(key)
        return True

    transcripts.side_panels.open_session_window = _pop
    transcripts.show("Discord.exe")
    qapp.processEvents()
    panel = transcripts.side_panels.shown[windows.windows["Discord.exe"]]
    panel.popout_session_button.click()
    qapp.processEvents()
    assert popped == ["Discord.exe"]


def test_show_in_transcript_resolves_the_caption_after_join_and_own_speech(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    transcripts.transcripts["Discord.exe"].set_show_mic(True)
    transcripts.apply(finished_updates(1, MIC)[0])
    first, second = finished_updates(2)
    for update in (first, second):
        windows.apply(update)
        transcripts.apply(update)
    joined = replace(
        second,
        caption_id=CaptionId("joined-caption"),
        clauses=first.clauses + second.clauses,
        replaces=(first.caption_id, second.caption_id),
    )
    windows.apply(joined)
    transcripts.apply(joined)
    caption = windows.windows["Discord.exe"]
    line = caption.view.lines[-1]
    assert line.key != transcripts.transcripts["Discord.exe"].lines[-1].key
    caption._set_hovered_line(line.key)
    QTest.keyClick(caption, Qt.Key.Key_T)
    qapp.processEvents()
    panel = caption.window().findChild(SidePanel)
    assert panel is not None and panel.isVisible()
    (focused,) = [
        row for row in panel.canvas.lines if row.key == panel.canvas.focused_line
    ]
    assert focused.caption_id == joined.caption_id


def test_show_in_transcript_resolves_an_ordinary_caption_and_ignores_an_absent_identity(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    transcripts.transcripts["Discord.exe"].set_show_mic(True)
    transcripts.apply(finished_updates(1, MIC)[0])
    update = finished_updates(1)[0]
    windows.apply(update)
    transcripts.apply(update)
    caption = windows.windows["Discord.exe"]
    line = caption.view.lines[-1]
    caption._set_hovered_line(line.key)
    QTest.keyClick(caption, Qt.Key.Key_T)
    qapp.processEvents()
    panel = caption.window().findChild(SidePanel)
    assert panel is not None and panel.isVisible()
    assert panel.canvas.focused_line == panel.model.lines[-1].key
    focused = panel.canvas.focused_line
    caption.transcript_line_wanted.emit(CaptionId("never-in-this-transcript"))
    assert panel.canvas.focused_line == focused


def test_an_app_no_longer_captioned_keeps_its_lines_for_the_session(
    both: tuple[CaptionWindows, Transcripts, WindowStore],
) -> None:
    windows, transcripts, _ = both
    for update in finished_updates(3):
        transcripts.apply(update)
    transcripts.show("Discord.exe")
    windows.set_captioned([("Zoom.exe", OTHER_APP)])
    transcripts.apply(finished_updates(1, start=5)[0])  # not captioned: not kept
    windows.set_captioned([("Zoom.exe", OTHER_APP), ("Discord.exe", APP)])
    assert len(transcripts.transcripts["Discord.exe"].lines) == 3


def test_it_keeps_layouts_for_a_few_screens_not_every_line(
    canvas: CaptionLineCanvas[Transcript],
) -> None:
    for update in finished_updates(TRANSCRIPT_LINES + 200, start=10):
        canvas.transcript.apply(update)
        canvas.changed()
        canvas.repaint()
    assert len(canvas.transcript.lines) == TRANSCRIPT_LINES
    assert canvas.engine.held <= LINES_LAID_OUT
    assert len(canvas._paint.headings) <= LINES_LAID_OUT


def test_caption_window_transcript_entry_points_open_side_panel(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    windows, transcripts, _ = both
    windows.separate()
    windows.transcript_wanted.connect(transcripts.show)
    caption = windows.windows["Discord.exe"]
    caption.transcript_wanted.emit()
    qapp.processEvents()
    assert transcripts.is_open("Discord.exe")
    assert transcripts.transcripts["Discord.exe"].target == EN


def test_transcript_search_clear_button_is_named_and_tab_focusable(
    both: tuple[CaptionWindows, Transcripts, WindowStore], qapp: QApplication
) -> None:
    from tools.ui_lab.panels import margin_dark
    from tools.ui_lab.transcript import _LabTranscript

    windows, transcripts, _ = both
    transcripts.show("Discord.exe")
    qapp.processEvents()
    panel = windows.windows["Discord.exe"].window().findChild(SidePanel)
    assert panel is not None
    lab_transcript = _LabTranscript(
        transcripts.transcripts["Discord.exe"], theme=margin_dark()
    )
    try:
        for search in (panel.search, lab_transcript.search):
            clear = search.findChild(QToolButton)
            assert clear is not None
            assert clear.accessibleName()
            assert clear.toolTip() == clear.accessibleName()
            assert clear.focusPolicy() is Qt.FocusPolicy.TabFocus
    finally:
        lab_transcript.close()
