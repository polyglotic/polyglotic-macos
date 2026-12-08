"""Word introductions in captions and settings (polyglotic-hq 262; the user's F19 and
F30): Off · A few per caption · Every new word, kept as two keys - the
newer `marks_off` and "common words only" as it was - so a version that
knows only the second still has the cap the learner chose, and turning
introductions on again brings back a few."""

import json
from pathlib import Path

import pytest
from PySide6.QtGui import QTextCharFormat
from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import phrases_sample
from tests.ui.fakes import Built, MemorySettingsStore, tools_for

from polyglotic_desktop.core.lexicon.chinese import ChineseDictionary
from polyglotic_desktop.core.listening.captions import Language
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.shared import Level
from polyglotic_desktop.main import caption_look, look_settings
from polyglotic_desktop.ui.recorded_captions import APP, clause, finished
from polyglotic_desktop.ui.settings import AppSettings, Settings
from polyglotic_desktop.ui_next.caption_window import CaptionWindow
from polyglotic_desktop.ui_next.views.caption_window import WindowChoices
from polyglotic_desktop.ui_next.views.captions import CaptionLines
from polyglotic_desktop.ui_next.views.placement import Rect

SETTINGS_FILES = Path(__file__).with_name("settings_files")


def legacy_keys(choice: tuple[bool, bool]) -> dict[str, bool]:
    """The bytes older versions used for their three introduction modes."""
    return {"marks_off": choice[0], "common_words_only": choice[1]}


def test_word_introductions_are_off_by_default() -> None:
    fresh = AppSettings()
    assert not hasattr(fresh, "marks_off")
    assert not hasattr(fresh, "common_words_only")
    assert not hasattr(caption_look(fresh), "introductions")


def test_a_fresh_profile_renders_no_word_introductions(qapp: QApplication) -> None:
    """Exercise the finished line the painter renders rather than only
    checking the settings-to-look mapping."""
    view = CaptionLines((APP,), Language("en"), keep=10)
    view.apply(finished("fresh", clause("有的人", "Some people")))
    learner = tools_for(ChineseDictionary(phrases_sample()), "hsk-2025")
    learner.vocabulary.set_level(Level("hsk-2025", 0))
    window = CaptionWindow(
        "fresh",
        APP,
        WindowChoices(),
        SourceLabel("Web Browser", "#4dd0e1"),
        areas=lambda: [Rect(0, 0, 1920, 1040)],
        learner=learner,
    )
    try:

        def introductions(settings: AppSettings) -> list[tuple[object, ...]]:
            window.set_look(caption_look(settings))
            return [
                item
                for item in window.marks(view.lines[0], 0)
                if item[2].underlineStyle() is QTextCharFormat.UnderlineStyle.DotLine
            ]

        shown = introductions(AppSettings.from_stored({"marks_off": False}))
        assert shown == []
        assert introductions(AppSettings()) == shown
    finally:
        window.close()


def test_a_file_from_before_off_existed_keeps_its_choice() -> None:
    store = MemorySettingsStore({"common_words_only": False})
    Settings(store).update(opacity=0.51)
    assert store.values["common_words_only"] is False
    assert not hasattr(AppSettings.from_stored({}), "common_words_only")


@pytest.mark.parametrize(
    ("name", "choice"),
    [
        ("0.1.13-introductions-a-few.json", (False, True)),
        ("0.1.13-introductions-every.json", (False, False)),
    ],
)
def test_a_0_1_13_explicit_choice_is_kept(name: str, choice: tuple[bool, bool]) -> None:
    stored = json.loads((SETTINGS_FILES / name).read_text(encoding="utf-8"))
    store = MemorySettingsStore(stored)
    Settings(store).update(opacity=0.51)
    assert (store.values["marks_off"], store.values["common_words_only"]) == choice


def test_a_saved_choice_is_applied_and_reloaded(qapp: QApplication) -> None:
    """The Lab left Settings with its eight rows (decision 0306): a choice
    an older build's Lab saved is now dormant and kept byte-for-byte."""
    store = MemorySettingsStore(legacy_keys((False, False)))
    built = Built(store)
    try:
        built.desktop.settings.update(opacity=0.51)
        qapp.processEvents()
        assert not hasattr(built.desktop.settings.value, "marks_off")
        assert not hasattr(caption_look(built.desktop.settings.value), "introductions")
        assert store.values["marks_off"] is False
        assert store.values["common_words_only"] is False
        reloaded = AppSettings.from_stored(store.load())
        assert not hasattr(reloaded, "marks_off")
    finally:
        built.close()


@pytest.mark.parametrize("choice", [(True, True), (False, True), (False, False)])
def test_each_choice_is_kept_and_read_back(choice: tuple[bool, bool]) -> None:
    store = MemorySettingsStore(legacy_keys(choice))
    Settings(store).update(opacity=0.51)
    assert (store.values["marks_off"], store.values["common_words_only"]) == choice


def test_off_keeps_the_cap_for_an_older_version_and_for_coming_back() -> None:
    store = MemorySettingsStore(legacy_keys((True, True)))
    Settings(store).update(opacity=0.51)
    stored = store.values
    assert stored["marks_off"] is True
    assert stored["common_words_only"] is True  # an older version: a few


def test_a_change_of_look_leaves_word_introductions_as_they_were() -> None:
    """A look change neither carries nor writes the retired choice."""
    value = AppSettings.from_stored(legacy_keys((True, True)))
    look = caption_look(value)
    assert not hasattr(look, "introductions")
    changes = look_settings(look)
    assert "marks_off" not in changes and "common_words_only" not in changes
