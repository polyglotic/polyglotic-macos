"""Row 13 line menu ordering check for the live SidePanel transcript."""

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import FakeSpeaker, finished_updates
from tests.ui_next.test_attached_transcript_rows import AREA, KEY
from tests.ui_next.test_lookup_card import chinese_tools
from tools.recorded_captions import APP, MIC

from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.kit import line_actions
from polyglotic_desktop.ui_next.kit.line_actions import LineActionKey
from polyglotic_desktop.ui_next.line_karaoke import LineSpeaker
from polyglotic_desktop.ui_next.side_panel import SidePanel
from polyglotic_desktop.ui_next.transcripts import Transcripts


@pytest.mark.row(13)
def test_row13_the_line_menu_offers_save_listen_copy_first_with_their_keys(
    qapp: QApplication,
) -> None:
    tools = chinese_tools()
    windows = CaptionWindows(None, MIC, lambda: [AREA], learner=tools)
    windows.set_labels({APP: SourceLabel("Discord", "#4dd0e1")}, "You")
    transcripts = Transcripts(windows, None, learner=tools, areas=lambda: [AREA])
    speaker = FakeSpeaker()
    transcripts.line_speaker = LineSpeaker(
        speaker, lambda _language: speaker.voices()[0]
    )
    windows.set_captioned([(KEY, APP)])
    try:
        for update in finished_updates(30):
            windows.apply(update)
            transcripts.apply(update)
        caption = windows.windows[KEY]
        caption.controls["transcript"].trigger()
        shown = caption.window().findChild(SidePanel)
        assert shown is not None
        shown.tabs["transcript"].click()
        shown.canvas.repaint()
        qapp.processEvents()
        line, _laid, at = shown.canvas.drawn[-1]
        menu = shown.canvas.menu_at(at.y() + 1)
        assert menu is not None
        bar = line_actions.actions()
        wanted = [
            line_actions.by_key(bar, key)
            for key in (LineActionKey.LISTEN, LineActionKey.COPY)
        ]
        save_action = line_actions.by_key(bar, LineActionKey.SAVE)
        items = menu.actions()
        assert [(a.text(), a.shortcut()) for a in items[:2]] == [
            (w.name, w.shortcut) for w in wanted
        ]
        assert [a.text() for a in items[2:]][:1] == ["Copy what was said"]
        save_index = next(
            i for i, a in enumerate(items) if a.text() == save_action.name
        )
        assert save_index > 2
        assert items[save_index].shortcut() == save_action.shortcut
        menu.deleteLater()
        assert line.key in {drawn.key for drawn, _, _ in shown.canvas.drawn}
    finally:
        transcripts.close()
        windows.close()
