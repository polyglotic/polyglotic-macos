"""Open the transcript through the live caption or Find."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pytest
from PySide6.QtCore import QEventLoop, QPoint, Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton
from tests.budget_judge import Sampled, within
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tests.ui_next.made_up import at_one_moment
from tests.ui_next.test_attached_transcript_rows import KEY, Attached
from tools.recorded_captions import APP

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.core.listening.sources import SourceId, SourceLabel
from polyglotic_desktop.main import wire_transcripts
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui_next import transcript_window
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_window import (
    PAD,
    TranscriptWindow,
)
from polyglotic_desktop.ui_next.views.captions import Line, original_utterance
from polyglotic_desktop.ui_next.views.transcript import Transcript, TranscriptChoices

SHOW_LINE_MS = 50
"""Keep the caption and its location visually connected by painting within 50 ms."""

FOCUS_DRAIN_MS = 1000
"""Bound pending show events to one second, well below the deferred controls delay."""

SHORT_CAPTIONS = ("早上好。", "我喝茶。", "他看書。", "她回家。", "明天見。")


@pytest.fixture
def attached(qapp: QApplication) -> Iterator[Attached]:
    found = Attached(qapp)
    tools = chinese_tools()
    desktop = DesktopApp(MemorySettingsStore(), tools, FakeAppList())
    wire_transcripts(found.transcripts, desktop)
    found.windows.learner = found.caption.learner = found.transcripts.learner = tools
    found.caption.setGeometry(40, 120, 560, 620)
    at_one_moment(found.caption)
    try:
        yield found
    finally:
        found.close()
        desktop.close()


@pytest.fixture
def kept(attached: Attached) -> Iterator[Attached]:
    yield from _kept(attached, Path(":memory:"))


@pytest.fixture
def timed_captions(attached: Attached, tmp_path: Path) -> Iterator[Attached]:
    # The recorder can still be writing the captions during the timed paint.
    yield from _kept(attached, tmp_path / "history.sqlite")


def _kept(attached: Attached, path: Path) -> Iterator[Attached]:
    rules = Retention(KeepFor.FOREVER)
    now = datetime(2026, 12, 5, tzinfo=UTC)
    history = caption_archive(
        lambda: SqliteHistory(path, rules=rules),
        rules=rules,
        now=lambda: now,
        enabled=True,
    )
    assert history is not None
    for update in attached.updates[:30]:
        history(update)
    attached.windows.line_for = history.line_for
    recent = [
        replace(attached.updates[index], clauses=(Clause(sentence, {}),))
        for index, sentence in enumerate(SHORT_CAPTIONS, start=30)
    ]
    for update in recent:
        history(update)
    attached.feed(recent)
    attached.caption.canvas.finish_glide()
    attached.qapp.processEvents()
    try:
        yield attached
    finally:
        history.close()


def hover(caption: CaptionWindow, line: Line) -> None:
    caption.canvas.repaint()
    rect = next(rect for drawn, _, rect in caption.placed() if drawn == line)
    point = caption.canvas.mapTo(caption, rect.center().toPoint())
    QTest.mouseMove(caption, point - QPoint(1, 0))
    QTest.mouseMove(caption, point)
    assert caption.hovered_line == line.key


def click(button: QToolButton) -> None:
    assert button.isVisible() and button.isEnabled()
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)


def panel_of(caption: CaptionWindow) -> SidePanel:
    panel = caption.findChild(SidePanel)
    assert panel is not None
    return panel


def focused(shown: TranscriptWindow | SidePanel) -> Line:
    QApplication.processEvents()
    canvas = shown.canvas if isinstance(shown, SidePanel) else shown.list
    canvas.repaint()
    (line,) = [line for line, _, _ in canvas.drawn if line.key == canvas.focused_line]
    return line


@pytest.mark.row(11)
def test_show_in_transcript_opens_the_transcript_tab_at_the_line_tinted(
    kept: Attached,
) -> None:
    kept.caption.controls["transcript"].trigger()
    shown = panel_of(kept.caption)
    assert shown.tabs["saved"].isChecked()
    line = kept.caption.view.lines[-2]
    hover(kept.caption, line)
    QTest.keyClick(kept.caption, Qt.Key.Key_T)

    assert shown.tabs["transcript"].isChecked()
    tinted = focused(shown)
    assert original_utterance(tinted) == original_utterance(line)
    _, _, at = next(item for item in shown.canvas.drawn if item[0] == tinted)
    image = shown.canvas.grab().toImage()
    scale = image.devicePixelRatio()
    pixel = image.pixelColor(round((PAD * 0.75) * scale), round(at.y() * scale))
    assert pixel != QColor(shown.canvas.colors.background)


def saved_captions(kept: Attached) -> tuple[Line, Line, Line]:
    first, _, middle, _, last = kept.caption.view.lines[-5:]
    learner = kept.caption.learner
    assert learner is not None
    for line in (last, first, middle):
        hover(kept.caption, line)
        click(kept.caption.line_save_button)
        if kept.caption.save_strip is not None and kept.caption.save_strip.isVisible():
            kept.caption.save_strip.save_button.click()
        spoken = original_utterance(line)
        reference = kept.windows.line_for(line.caption_id)
        assert spoken is not None and reference is not None
        saved = learner.of(spoken[1]).vocabulary.sentence_saved_at(
            reference.session_id, reference.line_number
        )
        assert saved is not None, line.caption_id
    return first, middle, last


def focus_transcript(shown: TranscriptWindow | SidePanel) -> None:
    # Mapping the caption's children can queue another focus change to the owner.
    QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, FOCUS_DRAIN_MS)
    shown.window().activateWindow()
    assert QTest.qWaitForWindowFocused(shown.window())
    assert QTest.qWaitForWindowActive(shown.window())
    assert shown.window().isActiveWindow()
    canvas = shown.canvas if isinstance(shown, SidePanel) else shown.list
    canvas.setFocus()
    assert canvas.hasFocus()


@pytest.mark.row(11)
def test_brackets_step_to_the_previous_and_next_saved_line(kept: Attached) -> None:
    first, middle, last = saved_captions(kept)
    hover(kept.caption, first)
    QTest.keyClick(kept.caption, Qt.Key.Key_T)
    shown = panel_of(kept.caption)
    focus_transcript(shown)
    assert focused(shown).caption_id == first.caption_id
    for key, expected in (
        (Qt.Key.Key_BracketRight, middle),
        (Qt.Key.Key_BracketRight, last),
        (Qt.Key.Key_BracketLeft, middle),
    ):
        QTest.keyClick(shown.canvas, key)
        assert focused(shown).caption_id == expected.caption_id


@pytest.mark.row(11)
def test_typing_brackets_in_find_types_them(kept: Attached) -> None:
    first, middle, _ = saved_captions(kept)
    hover(kept.caption, middle)
    QTest.keyClick(kept.caption, Qt.Key.Key_T)
    shown = panel_of(kept.caption)
    focus_transcript(shown)
    current = focused(shown)
    assert current.caption_id == middle.caption_id
    QTest.keySequence(shown.canvas, QKeySequence(QKeySequence.StandardKey.Find))
    assert shown.search.hasFocus()
    QTest.keyClick(shown.search, Qt.Key.Key_BracketLeft)
    assert shown.search.text() == "["
    assert shown.canvas.focused_line == current.key

    QTest.keyClick(shown.search, Qt.Key.Key_Backspace)
    shown.canvas.setFocus()
    QTest.keyClick(shown.canvas, Qt.Key.Key_BracketLeft)
    assert focused(shown).caption_id == first.caption_id


@pytest.mark.row(11)
def test_find_works_before_deferred_secondary_controls_timer_fires(
    kept: Attached, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transcript_window, "SECONDARY_CONTROLS_DELAY_MS", 60_000)
    _, middle, _ = saved_captions(kept)
    kept.transcripts.show(KEY, middle.caption_id)
    shown = kept.transcripts.shown[KEY]
    assert not hasattr(shown, "search")
    assert "settings" not in shown.buttons

    focus_transcript(shown)
    assert not hasattr(shown, "search")

    QTest.keySequence(shown.list, QKeySequence(QKeySequence.StandardKey.Find))
    assert hasattr(shown, "search")
    assert shown.search.isVisible()
    assert shown.search.hasFocus()

    QTest.keyClicks(shown.search, "hello")
    assert shown.search.text() == "hello"
    assert shown.transcript.foot().searching


@pytest.mark.row(11)
def test_brackets_and_escape_work_before_deferred_secondary_controls_timer_fires(
    kept: Attached, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transcript_window, "SECONDARY_CONTROLS_DELAY_MS", 60_000)
    first, middle, _ = saved_captions(kept)
    kept.transcripts.show(KEY, first.caption_id)
    shown = kept.transcripts.shown[KEY]
    assert not hasattr(shown, "search")

    focus_transcript(shown)
    QTest.keyClick(shown.list, Qt.Key.Key_Escape)
    assert not hasattr(shown, "search")

    QTest.keyClick(shown.list, Qt.Key.Key_BracketRight)
    assert focused(shown).caption_id == middle.caption_id
    QTest.keyClick(shown.list, Qt.Key.Key_BracketLeft)
    assert focused(shown).caption_id == first.caption_id
    assert not hasattr(shown, "search")


def test_deferred_settings_control_and_popover_work_before_timer_fires(
    qapp: QApplication, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transcript_window, "SECONDARY_CONTROLS_DELAY_MS", 60_000)
    label = SourceLabel("Discord", "#4dd0e1")
    narrow = TranscriptWindow(
        "narrow",
        Transcript(APP, None),
        label,
        TranscriptChoices(),
        defer_secondary_controls=True,
    )
    wide = TranscriptWindow(
        "wide",
        Transcript(APP, None),
        label,
        TranscriptChoices(rail_open=True),
        defer_secondary_controls=True,
    )
    try:
        narrow.animate = False
        narrow.resize(620, 520)
        narrow.show()
        qapp.processEvents()
        assert "settings" not in narrow.buttons
        narrow.toggle_rail()
        assert narrow.popover_open
        QTest.mouseClick(narrow.list, Qt.MouseButton.LeftButton)
        assert not narrow.popover_open

        wide.animate = False
        wide.resize(900, 600)
        wide.show()
        wide.activateWindow()
        qapp.processEvents()
        assert wide.rail.isVisible()
        assert "settings" not in wide.buttons
        wide.list.setFocus()
        QTest.keySequence(wide.list, QKeySequence(QKeySequence.StandardKey.Find))
        assert "settings" in wide.buttons
        assert wide.buttons["settings"].isChecked()
    finally:
        narrow.close()
        wide.close()


@pytest.mark.row(11)
@pytest.mark.timing
def test_show_in_transcript_draws_within_50_ms(timed_captions: Attached) -> None:
    def take() -> Sampled:
        samples = []
        for line in timed_captions.caption.view.lines[-5:]:
            timed_captions.caption.close_side_panel()
            timed_captions.qapp.processEvents()
            hover(timed_captions.caption, line)
            start = perf_counter()
            QTest.keyClick(timed_captions.caption, Qt.Key.Key_T)
            painted = focused(panel_of(timed_captions.caption))
            samples.append((perf_counter() - start) * 1000)
            assert painted.caption_id == line.caption_id
        return Sampled(tuple(samples))

    within(Budget("show_line", SHOW_LINE_MS, "show and tint the live caption"), take)


@pytest.mark.row(11)
def test_a_caption_without_a_transcript_reference_tints_no_other_line(
    attached: Attached,
) -> None:
    # Stop and start captioning this source while another source stays active in
    # the same session. Its live transcript keeps the earlier captions, while the
    # reopened caption window starts numbering at one.
    other = SourceId("other")
    attached.windows.set_captioned([("other", other)])
    attached.windows.set_captioned([("other", other), (KEY, APP)])
    attached.windows.set_captioned([(KEY, APP)])
    caption = attached.windows.windows[KEY]
    update = replace(attached.updates[30], clauses=(Clause("A new arrival.", {}),))
    attached.feed([update])
    attached.qapp.processEvents()
    (line,) = caption.view.lines
    hover(caption, line)
    QTest.keyClick(caption, Qt.Key.Key_T)

    original = attached.transcripts.transcripts[KEY].all_lines[0]
    assert original.key == line.key
    assert original.caption_id != line.caption_id
    shown = panel_of(caption)
    assert focused(shown).caption_id == line.caption_id
