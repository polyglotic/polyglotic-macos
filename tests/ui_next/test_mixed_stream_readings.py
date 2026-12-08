"""A mixed stream's reading lines (polyglotic-hq 1010): a tester's caption
window heard Cantonese, Japanese and English by turns and showed no reading
line over the Japanese - for people who don't read it. A line detected in
another language mid-stream gets that language's line, from its pack on
this PC, whether or not the learner learns it; the learner's own language
gets none. The windows' look is the one a learner who hasn't chosen gets
(`caption_look` of fresh settings: Japanese reads in both kana and romaji).
Offscreen, made-up captions and made-up packs (Japanese's word split is
the real one, Sudachi small)."""

import shutil
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtWidgets import QApplication, QWidget
from tests.ui.fakes import tools_beside
from tests.ui.test_cantonese_cards import CANTONESE
from tests.ui.test_dictionaries_together import dictionaries
from tests.ui.test_dictionary_fallbacks import pack
from tests.ui_next.made_up import EN
from tests.ui_next.test_caption_window import areas
from tests.ui_next.test_furigana_shown import JAPANESE

from polyglotic_desktop import main
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import LanguageChoices
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import JapaneseReading, RowKind
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.main import caption_look
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.recorded_captions import APP, MIC, clause, finished
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.caption_window import WindowChoices

YUE, JA = Language("yue"), Language("ja")
MADE: list[QWidget] = []


@pytest.fixture(autouse=True)
def deleted() -> Iterator[None]:
    yield
    while MADE:
        made = MADE.pop()
        if shiboken6.isValid(made):
            made.close()
            shiboken6.delete(made)


@pytest.fixture
def learner(qapp: QApplication, tmp_path: Path) -> Iterator[LearningTools]:
    """English main, Chinese learned too; the Cantonese and Japanese packs
    here, neither language learned - the tester's case."""
    import sudachidict_small

    folder = dictionaries(tmp_path / "dictionaries")
    sudachi = Path(sudachidict_small.__file__).parent / "resources" / "system.dic"
    shutil.copyfile(sudachi, folder / main.JAPANESE_DICTIONARY)
    ja, ja_file = main.open_pack(pack(folder, "jmdict-en", "ja", JAPANESE), "ja")
    yue, yue_file = main.open_pack(pack(folder, "canto-en", "yue", CANTONESE), "yue")
    data = tmp_path / "data"
    found, store = main.learner_tools(folder, True, data, {"ja": ja, "yue": yue})
    languages = LearningLanguages.of("en", ("zh",))
    beside = tools_beside(found, folder, data, languages)
    found.set_choices(LanguageChoices(), {c: LanguageChoices() for c in languages.all})
    yield found
    for each in (store, *(s for _, s in beside)):
        each.close()
    ja_file.close()
    yue_file.close()


def heard_in_turn(tools: LearningTools) -> CaptionWindow:
    """A Detect window, as a learner who hasn't chosen sees it, hearing
    Cantonese, Japanese and English by turns."""
    look = caption_look(AppSettings(interface_language="en", targets=("en",)), ("en",))
    assert look.japanese_reading is JapaneseReading.BOTH
    shown = CaptionWindow(
        "Discord.exe", APP, replace(WindowChoices(), translate_into=EN),
        SourceLabel("Discord", "#4dd0e1"), mic=MIC, areas=areas, learner=tools,
    )  # fmt: skip
    MADE.append(shown)
    shown.set_look(look)
    shown.show()
    shown.resize(900, 520)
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
