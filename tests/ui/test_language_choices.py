"""What the learner chose for each language they learn, beside their line
(polyglotic-hq 323): which words are linked - a setting, per language. The
learning window's size was one too until 0.2.0 (1663 U5): it is the
factory one now, and a size an older version kept stays in the file.
Made-up captions, the sample dictionaries."""

from PySide6.QtWidgets import QApplication
from tests.lexicon.sample import english_sample
from tests.ui.fakes import MemorySettingsStore, tools_for

from polyglotic_desktop.core.learning.levels import (
    DEFAULT_WINDOW,
    LanguageChoices,
    LinkChoice,
)
from polyglotic_desktop.core.lexicon.english import EnglishDictionary
from polyglotic_desktop.core.lexicon.entries import ENGLISH_FREQUENCY
from polyglotic_desktop.ui.app import DesktopApp
from polyglotic_desktop.ui.learning import LearningTools
from polyglotic_desktop.ui.settings import AppSettings, language_choices_changes

OFF = LanguageChoices(LinkChoice.OFF)


def english_tools() -> LearningTools:
    return tools_for(EnglishDictionary(english_sample()), ENGLISH_FREQUENCY.id)


def test_the_choices_are_kept_per_language_and_read_leniently() -> None:
    value = AppSettings()
    assert value.choices_for("zh") == LanguageChoices()  # nothing chosen
    changes = language_choices_changes(value, "zh", OFF)
    assert changes == {"language_choices": {"zh": {"links": "off"}}}
    stored = {**value.to_stored(), **changes}
    again = AppSettings.from_stored(stored)
    assert again.choices_for("zh") == OFF
    assert again.choices_for("en") == LanguageChoices()  # each its own
    # another language's choice leaves this one; the default again leaves no entry
    past = LanguageChoices(LinkChoice.PAST_KNOWN, 2000)
    both = AppSettings.from_stored(
        {**stored, **language_choices_changes(again, "en", past)}
    )
    assert both.language_choices == {
        "zh": {"links": "off"},
        "en": {"links": "past_known", "links_from": 2000},
    }
    assert language_choices_changes(both, "zh", LanguageChoices()) == {
        "language_choices": {"en": {"links": "past_known", "links_from": 2000}}
    }
    # a value this version doesn't know (a newer one's, or a damaged file's)
    # loses only itself; a map that isn't one, the lot
    odd = {"zh": {"links": "wide", "newer": 1}, "en": {"links": "off"}}
    read = AppSettings.from_stored({"language_choices": odd})
    assert read.choices_for("zh") == LanguageChoices()
    assert read.choices_for("en") == OFF
    assert AppSettings.from_stored({"language_choices": [1]}).language_choices == {}
    assert LanguageChoices.from_stored({"links_from": True}) == LanguageChoices()
    assert LanguageChoices.from_stored({"links_from": -5}) == LanguageChoices()


def test_a_window_an_older_version_kept_stays_beside_the_links() -> None:
    """The binding migration rule (1663 section 1): a size kept before 0.2.0
    is read by nothing, and saving a choice for that language keeps it."""
    value = AppSettings.from_stored({"language_choices": {"zh": {"window": 2000}}})
    assert value.choices_for("zh") == LanguageChoices()
    assert language_choices_changes(value, "zh", OFF) == {
        "language_choices": {"zh": {"window": 2000, "links": "off"}}
    }
    assert language_choices_changes(value, "zh", LanguageChoices()) == {
        "language_choices": {"zh": {"window": 2000}}
    }


def test_the_tools_follow_the_settings_for_their_own_language(
    qapp: QApplication,
) -> None:
    tools = english_tools()
    store = MemorySettingsStore(
        {
            "language_choices": {
                "en": {"links": "off", "window": 100},
                "zh": {"window": 2000},
            }
        }
    )
    desktop = DesktopApp(store, tools, None)
    try:
        assert tools.choices == OFF  # English's, not Chinese's
        tools.vocabulary.set_known_words(1000)
        assert tools.vocabulary.learning_window.last == 1000 + DEFAULT_WINDOW
        value = desktop.settings.value
        past = LanguageChoices(LinkChoice.PAST_KNOWN, 500)
        desktop.settings.update(**language_choices_changes(value, "en", past))
        assert tools.choices == past
        assert desktop.settings.value.language_choices == {
            "en": {"links": "past_known", "links_from": 500, "window": 100},
            "zh": {"window": 2000},
        }
    finally:
        desktop.deleteLater()


def test_retired_quiet_choices_survive_a_save_without_starting_the_curriculum(
    qapp: QApplication,
) -> None:
    """A legacy quiet-view file never activates the retired startup scan."""
    tools = english_tools()
    legacy = {
        "quiet_words": ["curriculum", "edge"],
        "curriculum_size": 20,
        "marks_in": "everywhere",  # unknown even to the former selector
    }
    store = MemorySettingsStore(legacy)
    desktop = DesktopApp(store, tools, None)
    try:
        assert not hasattr(desktop.settings.value, "marks_in")
        assert not tools.vocabulary.curriculum.on
        assert tools.vocabulary.curriculum.members() == []
        desktop.settings.update(interface_text_size="larger")
        assert not tools.vocabulary.curriculum.on
        assert tools.vocabulary.curriculum.members() == []
        assert store.values["interface_text_size"] == "larger"
        assert {key: store.values[key] for key in legacy} == legacy
    finally:
        desktop.deleteLater()


def test_which_words_are_linked_is_kept() -> None:
    """Word links' choice for a language, and where they start (323)."""
    chosen = LanguageChoices(LinkChoice.PAST_KNOWN, 2000)
    stored = chosen.to_stored()
    assert stored == {"links": "past_known", "links_from": 2000}
    assert LanguageChoices.from_stored(stored) == chosen
    assert LanguageChoices().to_stored() == {}  # every word: nothing to keep
    # a choice a newer version made reads as every word
    read = LanguageChoices.from_stored({"links": "by_colour", "window": 100})
    assert read == LanguageChoices()
    assert LanguageChoices.from_stored({"links": "off"}).links is LinkChoice.OFF


def test_the_window_is_the_factory_one_whatever_is_chosen(
    qapp: QApplication,
) -> None:
    """Polyglotic-hq 496: the learning window `Vocabulary` lights words at
    your edge and takes the conversation's words by - the factory one since
    the size stopped being the learner's (1663 U5)."""
    tools = english_tools()
    tools.vocabulary.set_known_words(1000)
    assert tools.vocabulary.learning_window.last == 2000
    tools.set_choices(LanguageChoices(LinkChoice.OFF))
    assert tools.vocabulary.learning_window.last == 2000
