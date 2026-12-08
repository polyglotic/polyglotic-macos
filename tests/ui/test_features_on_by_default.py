"""Every feature on for a new learner (polyglotic-hq 478; the user,
2026-11-18: "Default all functional features as on"): dictation, word
links, a hidden window shown again when speech starts. Readings stay over
every word (readings past what you know off: DECISIONS #206). Whoever saved settings keeps what they had; from this version
on the file records what was changed, so a switch nobody touched follows
the app's default (decision 0220)."""

from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.core.listening.display import WordLinks
from polyglotic_desktop.main import caption_look
from polyglotic_desktop.ui.settings import (
    FOLLOW_DEFAULT,
    OLD_OPACITY,
    OPACITY,
    AppSettings,
    Settings,
)
from polyglotic_desktop.ui_next.views.panels import LINKS_WHEN_ON

OFF_BEFORE = {
    "dictation": False,
    "word_links": "off",
    "show_hidden_on_speech": False,
    "reading_past": False,
    "whole_system": False,
}
"""The five as 0.1.7 saved them: every key, whether chosen or not."""


def test_a_new_learner_has_them_on() -> None:
    new = AppSettings.from_stored({})
    assert new.dictation
    assert new.word_links == LINKS_WHEN_ON.value == WordLinks.ARROWS.value
    look = caption_look(new)
    assert look.word_links is WordLinks.ARROWS and look.show_on_speech
    assert not look.reading_past
    assert new == AppSettings()


def test_what_stays_off() -> None:
    """Diagnostics, a spelling variant, consent and capture choices beyond
    everything the PC plays (on since 484: test_everything_from_the_start)."""
    new = AppSettings()
    assert not new.show_delay
    assert not new.caption_mic  # the windows' own switch says (the first's: on)
    assert not new.apps and not new.everything_else


def test_settings_from_before_keep_every_switch() -> None:
    """0.1.7 saved every key, so it can't say which were chosen: each is
    kept, never flipped."""
    kept = AppSettings.from_stored(OFF_BEFORE)
    assert not kept.dictation and kept.word_links == "off"
    assert not kept.reading_past
    store = MemorySettingsStore(OFF_BEFORE)
    settings = Settings(store)
    settings.update(locked=True)
    stored = store.values
    assert stored["show_hidden_on_speech"] is False
    assert stored["reading_past"] is False
    assert not kept.whole_system
    active_before = set(OFF_BEFORE) - {"show_hidden_on_speech"}
    assert active_before <= set(kept.changed)  # active keys from 0.1.7
    assert active_before < set(FOLLOW_DEFAULT)  # the active defaults added in 0.1.8


def test_a_switch_missing_from_before_takes_the_default() -> None:
    older = AppSettings.from_stored({"opacity": 0.5})  # before dictation was
    assert older.dictation and older.opacity == 0.5
    assert older.changed == ("opacity",)


def test_from_now_on_an_untouched_switch_follows_the_default() -> None:
    store = MemorySettingsStore({})
    settings = Settings(store)
    settings.update(opacity=0.6, dictation=False)
    assert store.values["changed"] == ["opacity", "dictation"]
    # a later version's default: what was never changed follows it
    later = {**store.values, "word_links": "off", "reading_past": True}
    again = AppSettings.from_stored(later)
    assert again.word_links == AppSettings().word_links
    assert not again.reading_past  # untouched: follows today's default
    assert not again.dictation  # changed: the learner's
    assert again.opacity == 0.6


def test_a_change_is_recorded_once_and_back_and_forth_stays_chosen() -> None:
    settings = Settings(MemorySettingsStore({}))
    settings.update(dictation=False)
    settings.update(dictation=True)
    assert settings.value.changed == ("dictation",)


def test_a_panel_nobody_moved_follows_the_new_default() -> None:
    """How solid the panel is: 72 % until polyglotic-hq 584, 88 % since -
    for whoever never moved it (a file with the record of changes that
    doesn't name it, or one from before the record at the old default);
    a panel the learner chose stays theirs, even at 72 %."""
    stored = AppSettings().to_stored()
    assert OPACITY == 0.88 and OLD_OPACITY == 0.72
    untouched = stored | {"opacity": OLD_OPACITY, "changed": []}
    assert AppSettings.from_stored(untouched).opacity == OPACITY
    for chosen in (OLD_OPACITY, 0.5, 1.0):
        mine = stored | {"opacity": chosen, "changed": ["opacity"]}
        assert AppSettings.from_stored(mine).opacity == chosen
    before_the_record = {k: v for k, v in stored.items() if k != "changed"}
    old = AppSettings.from_stored(before_the_record | {"opacity": OLD_OPACITY})
    assert old.opacity == OPACITY and "opacity" not in old.changed
    moved = AppSettings.from_stored(before_the_record | {"opacity": 0.6})
    assert moved.opacity == 0.6 and "opacity" in moved.changed
