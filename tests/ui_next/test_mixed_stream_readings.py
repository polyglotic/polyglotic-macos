"""Readings across alternating Cantonese, Japanese and English captions."""

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui.fakes import close_learner_dictionaries, tools_beside
from tests.ui_next.made_up import EN
from tests.ui_next.reading_window import window
from tools.recorded_captions import clause, finished

from polyglotic_desktop import main
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import LanguageChoices
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import JapaneseReading, RowKind
from polyglotic_desktop.main import caption_look
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.caption_window import CaptionWindow

YUE, JA = Language("yue"), Language("ja")


@pytest.fixture
def learner(
    qapp: QApplication,
    cantonese_pack: Path,
    memory_learning_data: Path,
    japanese_reading_pack: Path,
) -> Iterator[LearningTools]:
    folder = cantonese_pack.parent
    ja, ja_file = main.open_pack(japanese_reading_pack, "ja")
    yue, yue_file = main.open_pack(cantonese_pack, "yue")
    data = memory_learning_data
    found, store = main.learner_tools(folder, True, data, {"ja": ja, "yue": yue})
    languages = LearningLanguages.of("en", ("zh",))
    beside = tools_beside(found, folder, data, languages)
    found.set_choices(LanguageChoices(), {c: LanguageChoices() for c in languages.all})
    yield found
    for each in (store, *(s for _, s in beside)):
        each.close()
    close_learner_dictionaries(found)
    ja_file.close()
    yue_file.close()


def heard_in_turn(tools: LearningTools) -> CaptionWindow:
    """A Detect window, as a learner who hasn't chosen sees it, hearing
    Cantonese, Japanese and English by turns."""
    look = caption_look(AppSettings(interface_language="en", targets=("en",)), ("en",))
    assert look.japanese_reading is JapaneseReading.BOTH
    shown = window(tools, look, translate_into=EN, height=520)
    shown.set_spoken_language(None)  # Detect: each line its own language
    for n in range(2):
        for said, meant, language in (
            ("佢哋而家係", "They are now", YUE),
            ("母は尾を見た", "I saw a tail", JA),
            ("They are here now", "They are here now", EN),
        ):
            shown.view.apply(
                finished(f"{language}{n}", clause(said, meant), language=language)
            )
    shown.apply_changed(new_caption=True)
    QApplication.processEvents()
    shown.canvas.repaint()
    return shown


def readings_by_language(
    shown: CaptionWindow, below: bool = False
) -> dict[str, list[str]]:
    """What is read over (or under) each language's lines of what was said."""
    found: dict[str, list[str]] = {}
    for _, laid, _ in shown.canvas.placed:
        for row in laid.rows:
            if row.row.kind is RowKind.ORIGINAL and row.row.language is not None:
                readings = row.below if below else row.above
                found.setdefault(str(row.row.language), []).extend(
                    placed.text for placed in readings
                )
    return found


def test_each_language_heard_mid_stream_gets_its_own_reading_line(
    learner: LearningTools,
) -> None:
    shown = heard_in_turn(learner)
    above = readings_by_language(shown)
    below = readings_by_language(shown, below=True)

    assert {"yue", "ja", "en"} <= set(above), above.keys()
    # Cantonese: Jyutping over each character, from its pack
    assert above["yue"][:5] == ["keoi⁵", "dei⁶", "ji⁴", "gaa¹", "hai⁶"], above["yue"]
    # Japanese: kana above its kanji and romaji below each word (Both)
    assert above["ja"][:3] == ["はは", "お", "み"], above["ja"]
    assert below["ja"][:4] == ["haha", "wa", "o", "o"], below["ja"]
    # English, the learner's own language: no line
    assert above["en"] == [] and below.get("en", []) == []
