"""Side-panel entry point and retired ui_next.panel regression checks."""

import ast
import importlib.util
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import finished_updates
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.captions import CaptionUpdate
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.caption_window import DESTINATIONS, CaptionWindow
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcripts import Transcripts
from polyglotic_desktop.ui_next.views.placement import Rect

AREA = Rect(0, 0, 1920, 1040)
KEY = "app"
SRC = Path(__file__).resolve().parents[2] / "src" / "polyglotic_desktop"


class Attached:
    def __init__(self, qapp: QApplication) -> None:
        self.qapp = qapp
        self.windows = CaptionWindows(None, MIC, lambda: [AREA])
        self.windows.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
        self.transcripts = Transcripts(self.windows, None, areas=lambda: [AREA])
        self.windows.set_captioned([(KEY, APP)])
        self.updates = finished_updates(40)
        self.feed(self.updates[:30])
        self.caption: CaptionWindow = self.windows.windows[KEY]
        self.caption.move(40, 650)
        qapp.processEvents()

    def feed(self, updates: list[CaptionUpdate]) -> None:
        for update in updates:
            self.windows.apply(update)
            self.transcripts.apply(update)

    def close(self) -> None:
        self.transcripts.close()
        self.windows.close()


@pytest.fixture
def attached(qapp: QApplication) -> Iterator[Attached]:
    made = Attached(qapp)
    yield made
    made.close()


@pytest.mark.row(5)
def test_the_bar_has_transcript_with_its_count_and_open_in_polyglotic_only(
    attached: Attached,
) -> None:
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


@pytest.mark.row(13)
def test_side_panel_module_is_gone_and_nothing_imports_it() -> None:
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
    if not isinstance(node, ast.ImportFrom) or node.level != 1:
        return False
    if node.module is None:
        return any(alias.name == "panel" for alias in node.names)
    return node.module.split(".")[0] == "panel"
