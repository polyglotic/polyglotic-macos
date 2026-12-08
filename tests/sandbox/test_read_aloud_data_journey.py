"""2453: bundled speech data reaches the learner's real Say it action.

The caption text and voices are synthetic.  The platform speech boundary is
the only fake: it records the chunks and voice it was asked to play.
"""

from PySide6.QtCore import QPoint, QRect
from PySide6.QtWidgets import QApplication, QMainWindow

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.core.listening.read_aloud import Stretch
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.selection_reading import SelectionReading
from polyglotic_desktop.ui_next.sentence_card import SentenceCard
from polyglotic_desktop.ui_next.views.sentences import SideAloud


class PlatformSpeech:
    """Synthetic platform Reader which records requests and plays no audio."""

    def __init__(self) -> None:
        self.reads: list[tuple[tuple[str, ...], Voice]] = []
        self.mainland = Voice("mainland", "Made-up mainland voice", "zh-CN")
        self.taiwan = Voice("taiwan", "Made-up Taiwan voice", "zh-TW")

    def voices(self) -> tuple[Voice, ...]:
        # Deliberately put the mainland voice first: language data must prefer
        # Taiwan for a traditional-Chinese regional variant.
        return (self.mainland, self.taiwan)

    def read(self, chunks, voice, rate, sounding, ended, spoken) -> None:
        self.reads.append((tuple(chunks), voice))

    def stop(self) -> None:
        pass


def test_caption_say_it_uses_bundled_fillers_and_regional_voice(
    qapp: QApplication,
) -> None:
    """Click the shown Speak action, through preparation, to platform speech."""
    main_window = QMainWindow()
    main_window.resize(640, 360)
    main_window.show()
    platform = PlatformSpeech()
    reading = SelectionReading(platform)
    card = SentenceCard(main_window)
    card.reading = reading
    side = SideAloud(
        RowKind.ORIGINAL,
        "zh-hant",
        (Stretch("嗯，這是合成的字幕。", 1),),
        (),
    )

    try:
        card.offer(
            (), lambda _category: "", QPoint(20, 20), QRect(0, 0, 640, 360), (side,)
        )
        qapp.processEvents()
        picture = main_window.grab()
        assert not picture.isNull()

        ((speak, offered_side),) = card.sides
        assert offered_side is side
        speak.click()

        assert platform.reads == [
            (("這是合成的字幕。",), platform.taiwan),
        ]
    finally:
        reading.stop()
        card.close()
        main_window.close()
        card.deleteLater()
        main_window.deleteLater()
        qapp.processEvents()
