"""The surviving caption speech action reads the caption's whole original
(every original row, in reading order - 1519), never its translation.

Selection-card speech was retired by project 1454; selection now only copies.
"""

from PySide6.QtWidgets import QApplication
from tests.ui_next import test_lookup_card as cards
from tests.ui_next.test_caption_window import _LineSpeakerFake
from tests.ui_next.test_lookup_card import mouse, window

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.caption_windows import CaptionWindows
from polyglotic_desktop.ui_next.line_actions import LineSpeaker

windows = cards.windows
keys = cards.keys
problem = cards.problem


def test_hover_say_it_reads_only_the_spoken_language(
    windows: CaptionWindows, qapp: QApplication
) -> None:
    """A bilingual caption offers one speaker: its original, never translation."""
    speaker = _LineSpeakerFake()
    shown = window(windows)
    shown.line_speaker = LineSpeaker(speaker, lambda _language: speaker.voices()[0])
    line = shown.view.lines[-1]
    originals = [row for row in line.rows if row.kind is RowKind.ORIGINAL]
    original = originals[0]
    # This fixture wraps one source caption into two display rows. Listen uses
    # the spoken utterance, not the presentation line break.
    whole = "这个游戏的画面很漂亮，但是操作有点难。"
    translation = next(row for row in line.rows if row.kind is RowKind.TRANSLATION)

    shown.canvas.repaint()
    painted = next(
        rect for drawn, _, rect in shown.canvas.placed if drawn.key == line.key
    )
    mouse(shown, "move", painted.center(), held=False)
    qapp.processEvents()
    assert shown.line_actions.isVisible() and shown.line_listen_button.isVisible()
    shown.line_listen_button.click()

    assert original.language != translation.language
    assert speaker.said == [(whole, original.language)]
    assert all(language != translation.language for _, language in speaker.said)
    assert shown.line_speaker.playing(whole, str(original.language or ""))

    shown.line_listen_button.click()
    assert speaker.stops >= 2
    assert not shown.line_speaker.playing(whole, str(original.language or ""))
    assert shown.line_listen_button.accessibleName() == "Read aloud"
