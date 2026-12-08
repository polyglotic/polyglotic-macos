"""Row 11 through the live caption's Show in transcript button and Find."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor, QKeySequence
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton
from tests.budget_judge import Sampled, within
from tests.ui.fakes import FakeAppList, MemorySettingsStore, chinese_tools
from tests.ui_next.made_up import at_one_moment
from tests.ui_next.test_attached_transcript_rows import KEY, Attached

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import caption_archive
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.main import wire_transcripts
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.recorded_captions import APP
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.transcript_window import (
    PAD,
    TranscriptWindow,
)
from polyglotic_desktop.ui_next.views.captions import Line, original_utterance

SHOW_LINE_MS = 50
"""Milliseconds from Show in transcript to paint (30–100 ms). Row 11 sets
50 ms to keep the caption and its location perceptually connected."""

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
def kept(attached: Attached, tmp_path: Path) -> Iterator[Attached]:
    rules = Retention(KeepFor.FOREVER)
    now = datetime(2026, 12, 5, tzinfo=UTC)
    history = caption_archive(
        lambda: SqliteHistory(tmp_path / "history.sqlite", rules=rules, now=now),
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


def focused(shown: TranscriptWindow) -> Line:
    QApplication.processEvents()
    shown.list.repaint()
    (line,) = [
        line for line, _, _ in shown.list.drawn if line.key == shown.list.focused_line
    ]
    return line


@pytest.mark.row(11)
def test_show_in_transcript_opens_the_transcript_tab_at_the_line_tinted(
    kept: Attached,
) -> None:
    shown = kept.open()
    QTest.mouseClick(shown.saved_tab, Qt.MouseButton.LeftButton)
    assert shown.saved_tab.isChecked()
    line = kept.caption.view.lines[-2]
    hover(kept.caption, line)
    QTest.keyClick(kept.caption, Qt.Key.Key_T)

    assert shown.transcript_tab.isChecked()
    tinted = focused(shown)
    assert original_utterance(tinted) == original_utterance(line)
    _, _, at = next(item for item in shown.list.drawn if item[0] == tinted)
    image = shown.list.grab().toImage()
    scale = image.devicePixelRatio()
    pixel = image.pixelColor(round((PAD * 0.75) * scale), round(at.y() * scale))
    assert pixel != QColor(shown.list.colors.background)


def saved_captions(kept: Attached) -> tuple[Line, Line, Line]:
    first, _, middle, _, last = kept.caption.view.lines[-5:]
    learner = kept.caption.learner
    assert learner is not None
    for line in (last, first, middle):
        hover(kept.caption, line)
        click(kept.caption.line_save_button)
        spoken = original_utterance(line)
        reference = kept.windows.line_for(line.caption_id)
        assert spoken is not None and reference is not None
        saved = learner.of(spoken[1]).vocabulary.sentence_saved_at(
            reference.session_id, reference.line_number
        )
        assert saved is not None, line.caption_id
    return first, middle, last


def focus_transcript(shown: TranscriptWindow) -> None:
    deadline = perf_counter() + 1.0
    while not hasattr(shown, "search") and perf_counter() < deadline:
        QTest.qWait(10)
    assert hasattr(shown, "search"), "The deferred Find field was not created"
    shown.activateWindow()
    QApplication.processEvents()
    shown.list.setFocus()


@pytest.mark.row(11)
def test_brackets_step_to_the_previous_and_next_saved_line(kept: Attached) -> None:
    first, middle, last = saved_captions(kept)
    hover(kept.caption, first)
    QTest.keyClick(kept.caption, Qt.Key.Key_T)
    shown = kept.transcripts.shown[KEY]
    focus_transcript(shown)
    assert focused(shown).caption_id == first.caption_id
    for key, expected in (
        (Qt.Key.Key_BracketRight, middle),
        (Qt.Key.Key_BracketRight, last),
        (Qt.Key.Key_BracketLeft, middle),
    ):
        QTest.keyClick(shown.list, key)
        assert focused(shown).caption_id == expected.caption_id


@pytest.mark.row(11)
def test_typing_brackets_in_find_types_them(kept: Attached) -> None:
    first, middle, _ = saved_captions(kept)
    hover(kept.caption, middle)
    QTest.keyClick(kept.caption, Qt.Key.Key_T)
    shown = kept.transcripts.shown[KEY]
    focus_transcript(shown)
    current = focused(shown)
    assert current.caption_id == middle.caption_id
    QTest.keySequence(shown.list, QKeySequence(QKeySequence.StandardKey.Find))
    assert shown.search.hasFocus()
    QTest.keyClick(shown.search, Qt.Key.Key_BracketLeft)
    assert shown.search.text() == "["
    assert shown.list.focused_line == current.key

    QTest.keyClick(shown.search, Qt.Key.Key_Backspace)
    shown.list.setFocus()
    QTest.keyClick(shown.list, Qt.Key.Key_BracketLeft)
    assert focused(shown).caption_id == first.caption_id


@pytest.mark.row(11)
@pytest.mark.timing
def test_show_in_transcript_draws_within_50_ms(kept: Attached) -> None:
    shown = kept.open()

    def take() -> Sampled:
        samples = []
        for line in kept.caption.view.lines[-5:]:
            shown.hide()
            kept.qapp.processEvents()
            hover(kept.caption, line)
            start = perf_counter()
            QTest.keyClick(kept.caption, Qt.Key.Key_T)
            painted = focused(shown)
            samples.append((perf_counter() - start) * 1000)
            assert painted.caption_id == line.caption_id
        return Sampled(tuple(samples))

    within(Budget("show_line", SHOW_LINE_MS, "show and tint the live caption"), take)


@pytest.mark.row(11)
def test_a_caption_without_a_transcript_reference_tints_no_other_line(
    attached: Attached,
) -> None:
    # Stop and start captioning this source. Its live transcript keeps the
    # earlier captions, while the new caption window starts numbering at one.
    attached.windows.set_captioned([])
    attached.windows.set_captioned([(KEY, APP)])
    caption = attached.windows.windows[KEY]
    update = replace(attached.updates[30], clauses=(Clause("A new arrival.", {}),))
    attached.feed([update])
    attached.qapp.processEvents()
    (line,) = caption.view.lines
    hover(caption, line)
    QTest.keyClick(caption, Qt.Key.Key_T)

    shown = attached.transcripts.shown[KEY]
    assert shown.transcript.all_lines[0].key == line.key
    assert shown.transcript.all_lines[0].caption_id != line.caption_id
    if shown.list.focused_line is not None:
        tinted = next(
            row
            for row in shown.transcript.all_lines
            if row.key == shown.list.focused_line
        )
        assert original_utterance(tinted) == original_utterance(line)
