"""Reading lines drawn by a real caption window with a test learner."""

from PySide6.QtWidgets import QApplication
from tests.ui_next.test_caption_window import areas
from tests.window_sweep import kept_widgets
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook, WindowChoices


def window(
    tools: LearningTools,
    look: CaptionLook,
    *,
    translate_into: str = WindowChoices().translate_into,
    height: int = 460,
) -> CaptionWindow:
    shown = CaptionWindow(
        "Discord.exe",
        APP,
        WindowChoices(translate_into=translate_into),
        SourceLabel("Discord", "#4dd0e1"),
        mic=MIC,
        areas=areas,
        learner=tools,
    )
    kept_widgets.append(shown)
    shown.set_look(look)
    shown.show()
    shown.resize(900, height)
    return shown


def readings(shown: CaptionWindow, kind: RowKind, *, below: bool = False) -> list[str]:
    QApplication.processEvents()
    shown.canvas.repaint()
    return [
        placed.text
        for _, laid, _ in shown.canvas.placed
        for row in laid.rows
        if row.row.kind is kind
        for placed in (row.below if below else row.above)
    ]
