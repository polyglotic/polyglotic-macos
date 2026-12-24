"""Live line menu and save actions."""

import sys
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from time import perf_counter
from typing import cast

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QLineEdit,
    QPushButton,
    QWidget,
)
from tests import budget_judge
from tests.budget_judge import Sampled, sampled, within
from tests.ui.fakes import chinese_tools
from tests.ui_next.capture import assert_png_capture
from tests.ui_next.made_up import EN, finished_updates
from tests.ui_next.test_attached_transcript_rows import Attached
from tests.ui_next.test_history_rows import _open, _page
from tests.ui_next.test_transcript_budgets import LINES, THREE_HOURS

from polyglotic_desktop.adapters.sqlite_history import SqliteHistory
from polyglotic_desktop.app.sessions import CaptionArchiveSubscription, caption_archive
from polyglotic_desktop.core.history import KeepFor, Retention
from polyglotic_desktop.core.listening.captions import Clause
from polyglotic_desktop.perf import budgets
from polyglotic_desktop.perf.budgets import Budget
from polyglotic_desktop.ports.history import LineRef
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_canvas import PAD
from polyglotic_desktop.ui_next.views.captions import Line
from tools import busy_pc

HEARD = "我喝茶。"
FIXED = "我喝咖啡。"
COPY = "我喝水。"
HEARD_TRANSLATION = "I drink tea."
FIXED_TRANSLATION = "I drink coffee."
NOW = datetime(2026, 12, 5, tzinfo=UTC)
RETENTION = Retention(KeepFor.FOREVER)
OPEN_MS = 50
PAINT_MS = 16
OPEN_BUDGET = Budget(
    "live_editor_open",
    float(OPEN_MS),
    "opening the inline live transcript editor",
)
PAINT_BUDGET = Budget(
    "live_editor_paint_correction",
    float(PAINT_MS),
    "saving a live transcript correction and repainting the row",
)


LiveTranscript = tuple[SidePanel, CaptionArchiveSubscription, LineRef, LineRef]


@pytest.fixture
def live(
    qapp: QApplication, tmp_path: Path, request: pytest.FixtureRequest
) -> Iterator[LiveTranscript]:
    # Timed saves queue a real worker write that can overlap the next paint.
    yield from _live(
        qapp, tmp_path / "history.sqlite", lines=getattr(request, "param", 32)
    )


@pytest.fixture
def kept_live(qapp: QApplication, history_file: Path) -> Iterator[LiveTranscript]:
    yield from _live(qapp, history_file)


@pytest.fixture
def in_memory(qapp: QApplication) -> Iterator[LiveTranscript]:
    yield from _live(qapp, Path(":memory:"))


def _live(
    qapp: QApplication, path: Path, *, lines: int = 32
) -> Iterator[LiveTranscript]:
    tools = chinese_tools()
    fixture = Attached(qapp)
    fixture.windows.learner = fixture.caption.learner = fixture.transcripts.learner = (
        tools
    )
    fixture.transcripts.side_panels.shown.clear()
    history = caption_archive(
        lambda: SqliteHistory(path, rules=RETENTION),
        rules=RETENTION,
        now=lambda: NOW,
        enabled=True,
    )
    assert history is not None
    fixture.windows.line_for = history.line_for
    fixture.transcripts._persist_line_edit = history.recorder.edit_line
    extra = lines - 32
    updates = finished_updates(extra + 2, start=30) if extra else fixture.updates[30:32]
    fixture.feed(updates[:-2])
    refs = []
    for raw in updates[-2:]:
        update = replace(raw, clauses=(Clause(HEARD, {EN: HEARD_TRANSLATION}),))
        refs.append(history(update))
        fixture.feed([update])
    first, second = refs
    assert first is not None and second is not None
    try:
        fixture.transcripts.show("app")
        shown = fixture.transcripts.side_panels.shown[fixture.caption]
        shown.select_tab("transcript")
        shown.resize(480, 600)
        fixture.caption.show()
        qapp.processEvents()
        shown.canvas.repaint()
        yield shown, history, first, second
    finally:
        fixture.close()
        history.close()


def action(shown: SidePanel, line: Line, label: str) -> None:
    shown.canvas.repaint()
    _, rect = next(entry for entry in shown.canvas.placed if entry[0].key == line.key)
    menu = shown.canvas.menu_at(rect.center().y())
    assert menu is not None
    found = next((entry for entry in menu.actions() if entry.text() == label), None)
    assert found is not None and found.isEnabled(), [
        entry.text() for entry in menu.actions()
    ]
    found.trigger()
    menu.deleteLater()


def edit(shown: SidePanel, line: Line) -> QWidget:
    action(shown, line, "Edit")
    QApplication.processEvents()
    editor = shown.findChild(QWidget, "transcript_window.editor")
    assert editor is not None and editor.isVisible(), shown.isVisible()
    assert not isinstance(editor, QDialog)
    return editor


def marker(shown: SidePanel, line: Line, label: str) -> QPoint:
    shown.canvas.repaint()
    current, rect = next(
        entry for entry in shown.canvas.placed if entry[0].key == line.key
    )
    heading = shown.canvas._paint.heading(current)
    index = heading.layout.text().index(label) + len(label) // 2
    x, _ = cast(tuple[float, int], heading.layout.lineAt(0).cursorToX(index))
    return QPoint(round(PAD + x), round(rect.top() + heading.height / 2))


def save(editor: QWidget, text: str, *, checked: bool) -> None:
    widget = editor.findChild(QLineEdit, "transcript_window.editor.original")
    translation = editor.findChild(QLineEdit, "transcript_window.editor.translation")
    fix = editor.findChild(QCheckBox, "transcript_window.editor.fix")
    button = editor.findChild(QPushButton, "transcript_window.editor.save")
    assert widget is not None and translation is not None
    assert fix is not None and button is not None
    assert fix.isChecked()
    widget.setText(text)
    if checked:
        translation.setText(FIXED_TRANSLATION)
    if not checked:
        QTest.mouseClick(fix, Qt.MouseButton.LeftButton)
    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


@pytest.mark.timing
def test_open_live_editor_and_paint_correction_within_budget(
    live: LiveTranscript,
) -> None:
    shown, *_ = live
    raw = shown.model.all_lines[-1]
    opened_ms = 0.0
    paint_ms = 0.0
    editor: QWidget | None = None

    def take_open() -> Sampled:
        nonlocal editor, opened_ms
        if editor is not None:
            cancel = editor.findChild(QPushButton, "transcript_window.editor.cancel")
            assert cancel is not None
            QTest.mouseClick(cancel, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
        # Keep the same pre-action paints as the screenshot journey below.
        shown.grab()
        started = perf_counter()
        editor = edit(shown, raw)
        opened_ms = (perf_counter() - started) * 1000
        return Sampled((opened_ms,))

    def take_paint() -> Sampled:
        nonlocal editor, paint_ms
        if editor is None:
            reopened = edit(shown, raw)
            restore = reopened.findChild(
                QPushButton, "transcript_window.editor.restore"
            )
            assert restore is not None
            QTest.mouseClick(restore, Qt.MouseButton.LeftButton)
            QApplication.processEvents()
            editor = edit(shown, raw)
        editor.grab()
        started = perf_counter()
        save(editor, FIXED, checked=True)
        shown.canvas.repaint()
        paint_ms = (perf_counter() - started) * 1000
        editor = None
        return Sampled((paint_ms,))

    try:
        within(OPEN_BUDGET, take_open)
        within(PAINT_BUDGET, take_paint)
    finally:
        print(
            f"live editor open {opened_ms:.2f} ms, corrected row paint {paint_ms:.2f} ms"
        )
    assert shown.model.lines[-1].rows[0].text == FIXED


@pytest.mark.parametrize(
    ("platform", "runner", "paint_ms", "error"),
    [
        ("win32", None, 18.82, "live_editor_paint_correction over its 16 ms"),
        ("darwin", "github-hosted", 18.82, None),
        (
            "darwin",
            "github-hosted",
            35.0,
            "live_editor_paint_correction over its 32 ms",
        ),
    ],
)
def test_live_editor_budget_scales_via_budget_judge(
    in_memory: LiveTranscript,
    monkeypatch: pytest.MonkeyPatch,
    platform: str,
    runner: str | None,
    paint_ms: float,
    error: str | None,
) -> None:
    monkeypatch.delenv("POLYGLOTIC_BUDGETS_NOT_JUDGED", raising=False)
    monkeypatch.setattr(budget_judge, "machine_for_budgets", lambda: None)
    monkeypatch.setattr(budget_judge, "beside_main", lambda *_: "")
    monkeypatch.setattr(budget_judge, "JUDGED", [])
    monkeypatch.setattr(busy_pc, "busy_share", lambda seconds=0.2: 0.1)
    monkeypatch.setattr(budget_judge.sys, "platform", platform)
    if runner is None:
        monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)
    else:
        monkeypatch.setenv("RUNNER_ENVIRONMENT", runner)

    calls = 0

    def fake_clock() -> float:
        nonlocal calls
        pair, odd = divmod(calls, 2)
        calls += 1
        ms = 18.17 if pair == 0 else paint_ms
        return ms / 1000.0 if odd else 0.0

    monkeypatch.setattr(sys.modules[__name__], "perf_counter", fake_clock)
    if error is None:
        assert budget_judge.median_allowed(PAINT_BUDGET) == pytest.approx(32.0)
        assert budget_judge.longest_allowed(PAINT_BUDGET) == pytest.approx(50.0)
        test_open_live_editor_and_paint_correction_within_budget(in_memory)
        assert [j.budget for j in budget_judge.JUDGED] == [OPEN_BUDGET, PAINT_BUDGET]
    else:
        with pytest.raises(AssertionError, match=error):
            test_open_live_editor_and_paint_correction_within_budget(in_memory)


@pytest.mark.row(97, 98, 99, 100, 102)
def test_checked_edit_targets_the_second_identical_line_after_stop_and_reopen(
    kept_live: LiveTranscript,
    history_file: Path,
) -> None:
    shown, history, first, second = kept_live
    raw = shown.model.all_lines[-1]
    assert raw.rows[0].text == HEARD
    assert_png_capture(shown)
    editor = edit(shown, raw)
    assert_png_capture(editor)
    save(editor, FIXED, checked=True)
    shown.canvas.repaint()
    assert shown.model.lines[-1].rows[0].text == FIXED
    assert shown.model.lines[-1].rows[1].text == FIXED_TRANSLATION
    assert shown.model.lines[-2].rows[0].text == HEARD
    orig_raw = shown.model.raw_line(raw.key)
    assert orig_raw is not None
    assert orig_raw.rows[0].text == HEARD
    assert orig_raw.rows[1].text == HEARD_TRANSLATION
    assert_png_capture(shown)

    fixed_mark = marker(shown, raw, "Edited")
    QTest.mouseMove(shown.canvas, fixed_mark)
    QApplication.sendEvent(
        shown.canvas,
        QMouseEvent(
            QEvent.Type.MouseMove,
            fixed_mark,
            shown.canvas.mapToGlobal(fixed_mark),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        ),
    )
    assert HEARD in shown.canvas.toolTip()
    QTest.mouseClick(shown.canvas, Qt.MouseButton.LeftButton, pos=fixed_mark)
    assert shown.model.lines[-1].rows[0].text == HEARD
    assert_png_capture(shown)
    action(shown, raw, "Show the fix")
    assert shown.model.lines[-1].rows[0].text == FIXED
    shown.search.setText(HEARD)
    assert "in the line as heard" in shown.search_status.text()
    shown.search.setText(FIXED)
    assert [line.caption_id for line in shown.model.lines] == [raw.caption_id]
    assert "in the edited text" in shown.search_status.text()
    assert_png_capture(shown)
    shown.search.setText(FIXED_TRANSLATION)
    assert [line.caption_id for line in shown.model.lines] == [raw.caption_id]
    shown.search.clear()

    history.finish_session()
    assert history.recorder.flush()
    archive = SqliteHistory(history_file, rules=RETENTION)
    try:
        one, two = archive.lines_for_refs([first, second])
        assert one.original == two.original == HEARD
        assert one.translation == two.translation == HEARD_TRANSLATION
        assert not one.has_edit
        assert two.edited_original == FIXED
        assert two.edited_translation == FIXED_TRANSLATION
        assert archive.find_session_lines(second.session_id, FIXED) == (
            1,
            second.line_number,
        )
        page = _page(archive)
        try:
            reopened = _open(page, second.session_id)
            assert_png_capture(reopened)
            headings = reopened.transcript._paint.headings
            assert "Edited" not in headings[first.line_number].layout.text()
            assert "Edited" in headings[second.line_number].layout.text()
        finally:
            page.close()
    finally:
        archive.close()

    editor = edit(shown, raw)
    restore = editor.findChild(QPushButton, "transcript_window.editor.restore")
    assert restore is not None
    assert_png_capture(editor)
    QTest.mouseClick(restore, Qt.MouseButton.LeftButton)
    assert shown.model.lines[-1].rows[0].text == HEARD
    assert history.recorder.flush()
    archive = SqliteHistory(history_file, rules=RETENTION)
    try:
        (restored,) = archive.lines_for_refs([second])
        assert restored.original == HEARD and not restored.has_edit
    finally:
        archive.close()


@pytest.mark.row(97, 101, 102)
def test_unchecked_edit_reveals_the_saved_copy_then_restores_as_heard(
    kept_live: LiveTranscript,
    history_file: Path,
) -> None:
    shown, history, first_ref, ref = kept_live
    raw = shown.model.all_lines[-1]
    save(edit(shown, raw), COPY, checked=False)
    assert shown.model.lines[-1].rows[0].text == HEARD
    assert_png_capture(shown)

    shown.search.setText(COPY)
    assert [line.caption_id for line in shown.model.lines] == [raw.caption_id]
    assert "in the edited text" in shown.search_status.text()
    shown.search.clear()
    copy_mark = marker(shown, raw, "Edited copy")
    QTest.mouseClick(shown.canvas, Qt.MouseButton.LeftButton, pos=copy_mark)
    assert shown.tabs["saved"].isChecked()
    assert shown.canvas.lines[-1].rows[0].text == COPY
    assert_png_capture(shown)

    history.finish_session()
    assert history.recorder.flush()
    archive = SqliteHistory(history_file, rules=RETENTION)
    learner, language = shown.canvas.learner, raw.rows[0].language
    assert learner is not None and language is not None
    page = _page(archive, learner=learner)
    try:
        reopened = _open(page, ref.session_id)
        assert_png_capture(reopened)
        headings = reopened.transcript._paint.headings
        assert "edited copy" not in headings[first_ref.line_number].layout.text()
        assert "edited copy" in headings[ref.line_number].layout.text()
        first, second = reopened.transcript.item(0), reopened.transcript.item(1)
        assert first is not None and second is not None
        assert "edited copy" not in first.text()
        assert "edited copy" in second.text()
        assert reopened.saved.count() == 1 and COPY in reopened.saved.item(0).text()
    finally:
        page.close()
        archive.close()

    QTest.mouseClick(shown.tabs["transcript"], Qt.MouseButton.LeftButton)
    editor = edit(shown, raw)
    restore = editor.findChild(QPushButton, "transcript_window.editor.restore")
    assert restore is not None
    QTest.mouseClick(restore, Qt.MouseButton.LeftButton)
    assert shown.model.lines[-1].rows[0].text == HEARD
    shown.search.setText(COPY)
    assert not shown.model.lines
    assert history.recorder.flush()
    archive = SqliteHistory(history_file, rules=RETENTION)
    try:
        (row,) = archive.lines_for_refs([ref])
        assert row.original == HEARD and not row.has_edit
    finally:
        archive.close()

    shown.search.clear()
    QTest.mouseClick(shown.tabs["saved"], Qt.MouseButton.LeftButton)
    assert shown.canvas.lines[-1].rows[0].text == HEARD
    assert_png_capture(shown)


@pytest.mark.timing
@pytest.mark.parametrize("live", [LINES, THREE_HOURS], indirect=True)
def test_find_with_a_live_edit_stays_within_the_transcript_budget(
    live: LiveTranscript,
    qapp: QApplication,
) -> None:
    shown, _, _, _ = live
    raw = shown.model.all_lines[-1]
    save(edit(shown, raw), FIXED, checked=True)

    def search(query: str) -> None:
        shown.search.setText(query)
        shown.canvas.repaint()

    queries = ("f", "fr", "fruit", "", HEARD, FIXED, FIXED_TRANSLATION, "")
    shown.search.setText(FIXED_TRANSLATION)
    assert [line.caption_id for line in shown.model.lines] == [raw.caption_id]
    shown.search.clear()
    within(budgets.CLICK, lambda: sampled(qapp, [partial(search, q) for q in queries]))


@pytest.mark.row(97, 99, 101)
def test_inline_editor_supports_cancel_esc_ctrl_enter_inline_toggle_and_truthful_find(
    in_memory: LiveTranscript,
) -> None:
    shown, _, _, _ = in_memory
    raw = shown.model.all_lines[-1]
    editor = edit(shown, raw)
    assert isinstance(editor, QFrame) and not isinstance(editor, QDialog)
    original = editor.findChild(QLineEdit, "transcript_window.editor.original")
    cancel = editor.findChild(QPushButton, "transcript_window.editor.cancel")
    assert original is not None and cancel is not None

    # Escape cancels without applying any edit.
    original.setText("不会保存。")
    QTest.keyClick(original, Qt.Key.Key_Escape)
    QApplication.processEvents()
    assert shown.findChild(QWidget, "transcript_window.editor") is None
    assert shown.model.lines[-1].rows[0].text == HEARD

    # Cancel button cancels cleanly.
    editor = edit(shown, raw)
    cancel = editor.findChild(QPushButton, "transcript_window.editor.cancel")
    assert cancel is not None
    QTest.mouseClick(cancel, Qt.MouseButton.LeftButton)
    QApplication.processEvents()
    assert shown.findChild(QWidget, "transcript_window.editor") is None

    # Ctrl+Enter commits inline and exposes visible "Show as heard" / "Show the fix".
    editor = edit(shown, raw)
    original = editor.findChild(QLineEdit, "transcript_window.editor.original")
    assert original is not None
    original.setText(FIXED)
    QTest.keyClick(original, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
    QApplication.processEvents()
    assert shown.findChild(QWidget, "transcript_window.editor") is None
    assert shown.model.lines[-1].rows[0].text == FIXED
    shown.canvas.repaint()
    heading_text = shown.canvas._paint.heading(shown.model.lines[-1]).layout.text()
    assert "Show as heard" in heading_text

    # Clicking the visible inline "Show as heard" toggles to heard and shows "Show the fix".
    toggle_pos = marker(shown, raw, "Show as heard")
    QTest.mouseClick(shown.canvas, Qt.MouseButton.LeftButton, pos=toggle_pos)
    assert shown.model.lines[-1].rows[0].text == HEARD
    shown.canvas.repaint()
    assert (
        "Show the fix"
        in shown.canvas._paint.heading(shown.model.lines[-1]).layout.text()
    )
    back_pos = marker(shown, raw, "Show the fix")
    QTest.mouseClick(shown.canvas, Qt.MouseButton.LeftButton, pos=back_pos)
    assert shown.model.lines[-1].rows[0].text == FIXED

    # unedited lines and unchanged shared words never say "in the line as heard".
    unedited_word = shown.model.all_lines[0].rows[0].text
    shown.search.setText(unedited_word)
    assert "in the line as heard" not in shown.search_status.text()
    assert "in the edited text" not in shown.search_status.text()
    shown.search.setText("我喝")
    assert "in the line as heard" not in shown.search_status.text()
    assert "in the edited text" not in shown.search_status.text()
    shown.search.clear()


@pytest.mark.timing
def test_live_caption_hot_path_stays_within_budget_while_editing_in_side_panel(
    qapp: QApplication,
) -> None:
    """Editing a live line in SidePanel must never stall arriving live captions."""
    from tests.ui_next.test_side_panel import Session

    session = Session(qapp)
    try:
        session.windows.separate()
        for update in finished_updates(120):
            session.feed(update)
        panel = session.open()
        panel.tabs["transcript"].click()
        qapp.processEvents()
        panel.canvas.repaint()
        assert panel.canvas.editing is not None
        target = panel.model.lines[-1]
        panel.canvas.editing.begin(target)
        qapp.processEvents()
        assert panel.canvas.editing.editor is not None
        assert panel.canvas.editing.editor.isVisible()

        incoming = iter(finished_updates(200, start=200))

        def arrive_caption_only() -> None:
            update = next(incoming)
            session.windows.apply(update)
            session.left.canvas.repaint()

        within(budgets.NEW_CAPTION, lambda: sampled(qapp, [arrive_caption_only] * 10))

        def arrive_with_panel() -> None:
            update = next(incoming)
            session.windows.apply(update)
            session.transcripts.apply(update)
            session.left.canvas.repaint()
            panel.refresh()
            panel.canvas.repaint()

        within(
            budgets.NEW_CAPTION_WITH_TRANSCRIPT,
            lambda: sampled(qapp, [arrive_with_panel] * 10),
        )
        assert panel.canvas.editing.editor is not None
        assert panel.canvas.editing.editor.isVisible()
    finally:
        session.close()
