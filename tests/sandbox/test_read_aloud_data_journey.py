"""2453: bundled speech data reaches the learner's real Say it action.

The caption text and voices are synthetic.  The platform speech boundary is
the only fake: it records the chunks and voice it was asked to play.
"""

from PySide6.QtWidgets import QApplication
from tests.ui.fakes import chinese_tools

from polyglotic_desktop.core.learning.sentences import SentencePart
from polyglotic_desktop.ports.speaker import Voice
from polyglotic_desktop.ui_next.saved_sentences import SavedSentences
from polyglotic_desktop.ui_next.selection_reading import SelectionReading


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


def test_saved_caption_uses_bundled_fillers_and_regional_voice(
    qapp: QApplication,
) -> None:
    platform = PlatformSpeech()
    reading = SelectionReading(platform)
    vocabulary = chinese_tools().vocabulary
    text = "嗯，這是合成的字幕。"
    vocabulary.save_sentence((SentencePart(text),), text, "", spoken_language="zh-hant")
    card = SavedSentences(lambda: vocabulary, language="zh")
    try:
        card.use_say_it(reading)
        card.show()
        row = card.select_newest()
        qapp.processEvents()
        assert row is not None and row.play.isVisible()
        assert not card.grab().isNull()
        row.play.click()
        assert platform.reads == [(("這是合成的字幕。",), platform.taiwan)]
    finally:
        reading.stop()
        card.close()
        card.deleteLater()
        qapp.processEvents()
