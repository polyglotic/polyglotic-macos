"""Stress marks over Russian: its own switch in Settings > Readings, a mark over the
stressed vowel of what was said in Russian and of a translation into Russian, from the
Russian pack once it's here, learned or not. Offscreen, made-up captions and a made-up
pack."""

from collections.abc import Iterator
from pathlib import Path

import pytest
import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from tests.lexicon.test_stress import RUSSIAN
from tests.ui.fakes import close_learner_dictionaries, tools_beside
from tests.ui.test_dictionaries_together import dictionaries
from tests.ui.test_dictionary_fallbacks import pack
from tests.ui_next.made_up import EN
from tests.ui_next.reading_window import window
from tests.window_sweep import kept_widgets
from tools.recorded_captions import clause, finished

from polyglotic_desktop import main
from polyglotic_desktop.adapters.background_learning import BackgroundLearningStore
from polyglotic_desktop.core.learning.languages import LearningLanguages
from polyglotic_desktop.core.learning.levels import LanguageChoices
from polyglotic_desktop.core.lexicon.stress import MARK
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.main import caption_look, look_settings
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import AppSettings
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.panels import ReadingLinesPanel
from polyglotic_desktop.ui_next.render import reading_lines
from polyglotic_desktop.ui_next.views.caption_window import CaptionLook
from polyglotic_desktop.ui_next.views.panels import LookView

RU = Language("ru")
STRESS = CaptionLook(reading_lines=("ru",))
SAID = "Молоко и руку"


def close_made() -> None:
    """Destroy kept Qt objects before anything they refer to is closed."""
    for made in reversed(kept_widgets):
        if shiboken6.isValid(made):
            made.close()
            made.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


@pytest.fixture(scope="module")
def russian_pack(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = dictionaries(tmp_path_factory.mktemp("stress") / "dictionaries")
    return pack(folder, "wiktru-en", "ru", RUSSIAN)


def tools_with(
    data: Path, learned: tuple[str, ...], russian_pack: Path
) -> Iterator[LearningTools]:
    folder = russian_pack.parent
    ru, ru_file = main.open_pack(russian_pack, "ru")
    found, store = main.learner_tools(folder, True, data, {"ru": ru})
    languages = LearningLanguages.of("en", learned)
    beside = tools_beside(found, folder, data, languages)
    found.set_choices(LanguageChoices(), {c: LanguageChoices() for c in languages.all})
    try:
        yield found
    finally:
        # Caption windows hold LearningTools and receive its queued signals.  They
        # must be gone before the learning workers are drained and closed.
        close_made()
        for each in (store, *(s for _, s in beside)):
            each.close()
        close_learner_dictionaries(found)
        ru_file.close()


@pytest.fixture
def learner(
    qapp: QApplication, memory_learning_data: Path, russian_pack: Path
) -> Iterator[LearningTools]:
    """English main; Russian learned, its pack here."""
    yield from tools_with(memory_learning_data, ("ru",), russian_pack)


@pytest.fixture
def looker(
    qapp: QApplication, memory_learning_data: Path, russian_pack: Path
) -> Iterator[LearningTools]:
    """Russian's pack here, but only Chinese learned."""
    yield from tools_with(memory_learning_data, ("zh",), russian_pack)


def over(shown: CaptionWindow, kind: RowKind) -> list[str]:
    """The letters a mark is drawn over, in `kind`'s rows."""
    QApplication.processEvents()
    shown.canvas.repaint()
    return [
        row.row.text[placed.start]
        for _, laid, _ in shown.canvas.placed
        for row in laid.rows
        if row.row.kind is kind
        for placed in row.above
        if placed.text == MARK
    ]


def test_a_mark_over_each_stressed_vowel_of_what_was_said(
    learner: LearningTools,
) -> None:
    shown = window(learner, STRESS)
    for n in range(3):
        shown.view.apply(
            finished(f"r{n}", clause(SAID, "Milk and a hand"), language=RU)
        )
    shown.apply_changed(new_caption=True)
    assert over(shown, RowKind.ORIGINAL)[:2] == ["о", "у"]  # молоко́, ру́ку


def test_windows_are_destroyed_before_learning_workers_close(
    monkeypatch: pytest.MonkeyPatch, learner: LearningTools
) -> None:
    """A queued worker signal must not land on a kept, half-torn-down window."""
    close = BackgroundLearningStore.close

    def checked_close(store: BackgroundLearningStore) -> None:
        assert not shiboken6.isValid(shown)
        close(store)

    monkeypatch.setattr(BackgroundLearningStore, "close", checked_close)
    shown = window(learner, STRESS)


def test_a_mark_over_a_translation_into_russian(learner: LearningTools) -> None:
    shown = window(learner, STRESS, translate_into=RU)
    for n in range(3):
        shown.view.apply(
            finished(f"e{n}", clause("The hand", "рука", into=RU), language=EN)
        )
    shown.apply_changed(new_caption=True)
    assert over(shown, RowKind.TRANSLATION)[:1] == ["а"]  # рука́


def test_the_pack_alone_marks_russian_not_learned(looker: LearningTools) -> None:
    """Russian not learned, its pack here: its stress is still marked. Until then the
    pack alone marked nothing."""
    assert reading_lines.reader(looker, "ru") is not None
    shown = window(looker, STRESS)
    for n in range(3):
        shown.view.apply(
            finished(f"r{n}", clause(SAID, "Milk and a hand"), language=RU)
        )
    shown.apply_changed(new_caption=True)
    assert over(shown, RowKind.ORIGINAL)[:2] == ["о", "у"]  # молоко́, ру́ку


def test_its_own_switch_shares_the_scripts_choices(qapp: QApplication) -> None:
    view = LookView(CaptionLook())
    panel = ReadingLinesPanel(view, notes=True)
    kept_widgets.append(panel)
    panel.russian.click()
    assert view.value.reading_lines == ("ru",)
    assert not panel.reading_system.isEnabled()  # pinyin's or zhuyin isn't its


def test_the_switch_is_saved() -> None:
    stored = AppSettings.from_stored(look_settings(STRESS)).to_stored()
    # The explicit Russian choice is stored alongside default Japanese Kana.
    assert caption_look(AppSettings.from_stored(stored)).reading_lines == ("ja", "ru")


def test_a_mark_sits_on_its_letter_and_keeps_no_band(learner: LearningTools) -> None:
    """The tone mark needs to stay close to its vowel."""
    shown = window(learner, STRESS)
    for n in range(3):
        shown.view.apply(
            finished(f"r{n}", clause(SAID, "Milk and a hand"), language=RU)
        )
    shown.apply_changed(new_caption=True)
    over(shown, RowKind.ORIGINAL)
    rows = [
        row
        for _, laid, _ in shown.canvas.placed
        for row in laid.rows
        if row.row.kind is RowKind.ORIGINAL and row.above
    ]
    assert rows
    for row in rows:
        assert row.band == 0
        size = row.layout.font().pixelSize()
        for placed in row.above:
            assert placed.font is not None and placed.font.pixelSize() == size
            assert placed.y > 0  # inside the line, not above it
