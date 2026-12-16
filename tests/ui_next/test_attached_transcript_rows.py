"""Rows 5, 6, 7, 9, 10, part of 13 and part of 89: the transcript attached
beside the captions (polyglotic-hq 1673, carrying 1326 and 1328).

Each test names its plant: the one-line production change it must catch."""

import ast
import importlib.util
import time
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui_next.made_up import finished_updates
from tools.pytest_budgets_not_judged import budgets_not_judged
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next import transcript_canvas, transcript_window
from polyglotic_desktop.ui_next.caption_window import DESTINATIONS, CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineAction, LineActionKey
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcript_window import TranscriptWindow
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.captions import Line
from polyglotic_desktop.ui_next.views.placement import Rect

AREA = Rect(0, 0, 1920, 1040)
KEY = "app"
SRC = Path(__file__).resolve().parents[2] / "src" / "polyglotic_desktop"
OPEN_ATTACHED_MS = 30
"""Row 6's budget for opening the attached transcript, in ms (one frame
pair at 60 Hz; 10-50 is the range the row was argued over). Judged on
gpubox's complete run, `timing`-marked here."""


class Attached:
    """An app's caption window with room on its right for the transcript,
    30 finished captions in both, and a window standing in for a
    full-screen app that holds the focus."""

    def __init__(self, qapp: QApplication) -> None:
        self.qapp = qapp
        self.windows = CaptionWindows(None, MIC, lambda: [AREA])
        self.windows.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
        self.transcripts = Transcripts(self.windows, None, areas=lambda: [AREA])
        self.transcripts.attached = True
        self.windows.set_captioned([(KEY, APP)])
        self.updates = finished_updates(40)
        self.feed(self.updates[:30])
        self.caption: CaptionWindow = self.windows.windows[KEY]
        self.caption.move(40, 650)  # the transcript fits on its right
        self.game = QWidget()
        self.game.setWindowTitle("a full-screen app")
        self.game.show()
        self.game.activateWindow()
        qapp.processEvents()

    def feed(self, updates: list[CaptionUpdate]) -> None:
        for update in updates:
            self.windows.apply(update)
            self.transcripts.apply(update)

    def open(self) -> TranscriptWindow:
        self.transcripts.show(KEY)
        self.qapp.processEvents()
        return self.transcripts.shown[KEY]

    def close(self) -> None:
        self.transcripts.close()
        self.windows.close()
        self.game.close()


@pytest.fixture
def attached(qapp: QApplication) -> Iterator[Attached]:
    made = Attached(qapp)
    yield made
    made.close()


@pytest.mark.row(6)
def test_opening_transcript_moves_the_caption_rect_0_px_and_lays_out_the_captions_once(
    attached: Attached, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Plant (caption_window.py): re-layout the caption window when the
    # transcript attaches.
    caption = attached.caption
    caption.canvas.repaint()  # its captions laid out, once, before
    laid: list[int] = []
    engine = caption.canvas.engine
    lay_out = engine._lay_out

    def counted(line: Line, *args: Any, **kwargs: Any) -> Any:
        laid.append(line.key)
        return lay_out(line, *args, **kwargs)

    monkeypatch.setattr(engine, "_lay_out", counted)
    before = caption.frameGeometry()
    shown = attached.open()
    caption.canvas.repaint()
    assert shown.parentWidget() is caption  # attached, not free
    assert caption.frameGeometry() == before
    # The captions keep the one layout they had: attaching adds none.
    assert laid == []


@pytest.mark.row(6)
@pytest.mark.timing
def test_opening_transcript_draws_within_30_ms(attached: Attached) -> None:
    # [native]: gpubox's complete run judges the 30 ms budget.
    shown = attached.open()
    shown.hide()
    attached.qapp.processEvents()
    took: list[float] = []
    for _ in range(5):
        start = time.perf_counter()
        attached.transcripts.show(KEY)
        shown.repaint()
        attached.qapp.processEvents()
        took.append((time.perf_counter() - start) * 1000)
        shown.hide()
        attached.qapp.processEvents()
    took.sort()
    if not budgets_not_judged():
        assert took[len(took) // 2] <= OPEN_ATTACHED_MS, took


@pytest.mark.row(5)
def test_the_bar_has_transcript_with_its_count_and_open_in_polyglotic_only(
    attached: Attached,
) -> None:
    # Plant: remove either destination from the bar.
    caption = attached.caption
    assert DESTINATIONS == ("transcript", "saved_sentences")
    assert {name for name in caption.buttons if name in DESTINATIONS} == set(
        DESTINATIONS
    )
    assert caption.controls["transcript"].text() == "Side panel"
    assert caption.controls["saved_sentences"].text() == "Open in Polyglotic"
    caption.controls["transcript"].trigger()
    attached.qapp.processEvents()
    shown = caption.findChild(SidePanel)
    assert shown is not None and shown.isVisible()
    assert shown.parentWidget() is caption
    assert shown.tabs["saved"].isChecked()
    assert len(shown.model.lines) == 30
    caption.controls["transcript"].trigger()
    assert shown.isHidden()
    caption.controls["transcript"].trigger()
    assert shown.isVisible()
    assert caption.findChild(SidePanel) is shown


@pytest.mark.row(7)
@pytest.mark.parametrize("save_key", ["S", "B"])
def test_saved_tab_empty_says_how_to_save_with_the_current_key(
    attached: Attached, monkeypatch: pytest.MonkeyPatch, save_key: str
) -> None:
    # Reads the bound key, not a literal. Plant: hard-code "S".
    declared = transcript_window.declared_line_actions

    def rebound(**state: bool) -> tuple:
        return tuple(
            replace_key(action, save_key)
            if action.key is LineActionKey.SAVE
            else action
            for action in declared(**state)
        )

    monkeypatch.setattr(transcript_canvas, "declared_line_actions", rebound)
    shown = attached.open()
    shown.saved_tab.click()
    attached.qapp.processEvents()
    assert shown.list.saved_only
    text = shown.list.empty_text()
    assert f"press {save_key} on a caption" in text, text
    shown.transcript_tab.click()
    assert shown.list.empty_text() == "Nothing yet - finished captions collect here."


def replace_key(action: LineAction, key: str) -> LineAction:
    return replace(action, shortcut=QKeySequence(key))


@pytest.mark.row(9)
def test_live_lines_arrive_at_the_foot_while_captions_continue(
    attached: Attached, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Plant: insert live lines at the top.
    shown = attached.open()
    received: list[bool] = []
    receive = CaptionWindow.receive

    def counted(self: CaptionWindow, update: CaptionUpdate) -> bool:
        shown_now = receive(self, update)
        received.append(shown_now)
        return shown_now

    monkeypatch.setattr(CaptionWindow, "receive", counted)
    assert shown.transcript.scroll.following
    attached.feed(attached.updates[30:])
    attached.qapp.processEvents()
    shown.list.repaint()
    keys = [line.key for line in shown.transcript.lines]
    assert len(keys) == 40 and keys == sorted(keys)
    newest = max(keys)
    assert shown.transcript.scroll.following
    assert [line.key for line, _, _ in shown.list.drawn][-1] == newest
    # the caption window kept captioning beside it
    assert attached.caption.isVisible()
    assert received == [True] * 10


@pytest.mark.row(10)
def test_back_to_live_names_its_key_and_works_after_clicking_away(
    attached: Attached,
) -> None:
    # Plant: connect the key handler only while the transcript has focus.
    shown = attached.open()
    attached.feed(attached.updates[30:])
    shown.list.scroll_by(400)
    shown.refresh()
    assert not shown.transcript.scroll.following
    attached.transcripts.set_live_keys("F9")
    assert shown.pill.isVisible()
    assert shown.pill.keycap.text() == "F9"
    assert "F9" in shown.pill.toolTip()
    attached.game.activateWindow()  # the learner clicked away
    attached.qapp.processEvents()
    assert not shown.isActiveWindow()
    attached.transcripts.go_live()  # the hotkey (main wires it)
    attached.qapp.processEvents()
    assert shown.transcript.scroll.following
    assert not shown.pill.isVisible()


@pytest.mark.row(89)
def test_attaching_takes_no_focus_from_a_full_screen_app(
    attached: Attached, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Plant: activateWindow() on attach.
    # Offscreen Qt activates every window it maps, so the platform's
    # answer can't be read here: the test holds the app to never asking
    # (no activation, and mapped without activating). Windows' own answer
    # is the [native] lab pass.
    asked: list[str] = []
    mapped_quietly: list[bool] = []
    show = TranscriptWindow.show

    def activate(self: QWidget) -> None:
        asked.append(type(self).__name__)

    def showing(self: TranscriptWindow) -> None:
        mapped_quietly.append(
            self.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        )
        show(self)

    monkeypatch.setattr(TranscriptWindow, "activateWindow", activate)
    monkeypatch.setattr(CaptionWindow, "activateWindow", activate)
    monkeypatch.setattr(TranscriptWindow, "raise_", lambda self: None)
    monkeypatch.setattr(TranscriptWindow, "show", showing)
    shown = attached.open()
    assert shown.parentWidget() is attached.caption
    assert asked == []
    assert mapped_quietly == [True]


@pytest.mark.row(13)
def test_side_panel_module_is_gone_and_nothing_imports_it() -> None:
    # Plant: restore one import of ui_next.panel.
    assert importlib.util.find_spec("polyglotic_desktop.ui_next.panel") is None
    importers = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                names = [base] + [f"{base}.{alias.name}" for alias in node.names]
            else:
                continue
            if any(
                name == "polyglotic_desktop.ui_next.panel"
                or name.startswith("polyglotic_desktop.ui_next.panel.")
                or (path.parent.name == "ui_next" and relative_panel(node))
                for name in names
            ):
                importers.append(f"{path.relative_to(SRC)}:{node.lineno}")
    assert importers == []


def relative_panel(node: ast.Import | ast.ImportFrom) -> bool:
    """`from . import panel` or `from .panel import ...`, beside it."""
    if not isinstance(node, ast.ImportFrom) or node.level != 1:
        return False
    if node.module is None:
        return any(alias.name == "panel" for alias in node.names)
    return node.module.split(".")[0] == "panel"
