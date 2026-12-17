"""Caption timing stays Instant even when older settings specify another mode."""

import json

import pytest
from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.core.listening.settling import SETTLE_AFTER_SEC
from polyglotic_desktop.core.listening.timing import (
    INSTANT_RULES,
    LIVE_UPDATE_INTERVAL_SEC,
    MAX_WAIT_FOR_TEXT_SEC,
    CaptionTiming,
    TimingRules,
)
from polyglotic_desktop.platform.speech_pipeline import SpeechPipeline
from polyglotic_desktop.ui.settings import FOLLOW_DEFAULT, AppSettings, Settings

OLD_MODES = ("live", "preview", "words", "steady", "calm", "scrolling", "rapid", None)
"""Every caption timing a 0.1.x file may name, and two it never could."""


def test_a_new_install_has_instant() -> None:
    value = AppSettings.from_stored({})
    assert not hasattr(value, "caption_mode")
    assert value.live_interval == value.live_update_interval
    assert not hasattr(AppSettings(), "caption_mode")


@pytest.mark.parametrize("chosen", OLD_MODES)
@pytest.mark.parametrize("timing", OLD_MODES)
def test_every_old_timing_reads_as_instant_and_stays_on_disk(
    chosen: str | None, timing: str | None
) -> None:
    stored: dict[str, object] = {
        "learning": "zh",
        "caption_mode_chosen": chosen,
        "caption_timing": timing,
        "caption_path": "acquisition",
        "translation_after": 3.0,
        "steady_words_ahead": "none",
        "changed": ["caption_mode_chosen", "caption_path"],
    }
    before = json.loads(json.dumps(stored))
    store = MemorySettingsStore(dict(stored))
    settings = Settings(store)
    assert not hasattr(settings.value, "caption_mode")
    assert settings.value.live_interval == LIVE_UPDATE_INTERVAL_SEC
    settings.update(opacity=0.6)  # any save
    for name in ("caption_mode_chosen", "caption_timing", "caption_path"):
        assert store.values[name] == before[name], name
    assert store.values["translation_after"] == 3.0
    assert store.values["steady_words_ahead"] == "none"


def test_the_pipeline_follows_instants_rules() -> None:
    timing = CaptionTiming(None, rules=TimingRules())
    pipeline = SpeechPipeline(_Detector, timing)  # type: ignore[arg-type]
    pipeline.set_timing(INSTANT_RULES, 2.0, 3.0)
    assert (timing.rules, timing.live_update_interval) == (
        INSTANT_RULES,
        2.0,
    )
    assert timing.max_wait == 3.0


def test_live_captions_are_always_translated() -> None:
    """Instant's live updates are the caption, translated as they come,
    whatever an old file chose (Acquisition's held translation went with
    the paced modes)."""
    from polyglotic_desktop.main import caption_look
    from polyglotic_desktop.main.settings_projection import listening_settings

    for chosen in OLD_MODES:
        value = AppSettings.from_stored(
            {
                "caption_mode_chosen": chosen,
                "caption_path": "acquisition",
                "translate_live": False,
            }
        )
        assert not caption_look(value).preview
        assert listening_settings(value).translate_live


def test_the_longest_wait_for_text_is_2s_and_kept_within_2_to_6s() -> None:
    """Invalid values fall back to two seconds."""
    assert AppSettings.from_stored({}).max_wait_for_text == MAX_WAIT_FOR_TEXT_SEC == 2.0
    for kept in (2.0, 2.5, 6.0):
        stored = AppSettings(
            max_wait_for_text=kept, changed=("max_wait_for_text",)
        ).to_stored()
        assert AppSettings.from_stored(stored).max_wait_for_text == kept
    for wrong in (1.0, 7.0, "3", None):
        stored = {"max_wait_for_text": wrong}
        assert AppSettings.from_stored(stored).max_wait_for_text == 2.0


def test_how_long_text_may_still_change_is_1s_and_kept_within_0_to_3s() -> None:
    """Invalid values fall back to one second. Zero is valid."""
    assert AppSettings.from_stored({}).text_settles_after == SETTLE_AFTER_SEC == 1.0
    for kept in (0.0, 1.0, 2.5):
        stored = AppSettings(
            text_settles_after=kept, changed=("text_settles_after",)
        ).to_stored()
        assert AppSettings.from_stored(stored).text_settles_after == kept
    for wrong in (-1.0, 3.5, "1", None):
        stored = {"text_settles_after": wrong}
        assert AppSettings.from_stored(stored).text_settles_after == 1.0


def test_untouched_timing_defaults_follow_today_and_choices_stay() -> None:
    """A file from before the presets' version 7 held 3 s for both,
    chosen or not; 3 follows today's, another value was a choice. Once
    read and saved here (`settings_version`), it isn't moved again."""
    assert "max_wait_for_text" in FOLLOW_DEFAULT
    assert "text_settles_after" in FOLLOW_DEFAULT
    old: dict[str, object] = {
        "built_ins": 6,
        "changed": [],
        "max_wait_for_text": 3.0,
        "text_settles_after": 3.0,
    }
    followed = AppSettings.from_stored(old)
    assert (followed.max_wait_for_text, followed.text_settles_after) == (2.0, 1.0)
    chosen = old | {"max_wait_for_text": 4.0, "text_settles_after": 2.5}
    kept = AppSettings.from_stored(chosen)
    assert (kept.max_wait_for_text, kept.text_settles_after) == (4.0, 2.5)
    again = AppSettings.from_stored(kept.to_stored())
    assert (again.max_wait_for_text, again.text_settles_after) == (4.0, 2.5)
    at_seven = {"built_ins": 7, "changed": [], "max_wait_for_text": 4.0}
    assert AppSettings.from_stored(at_seven).max_wait_for_text == 2.0  # untouched
    ours = {"settings_version": 1, "changed": [], "max_wait_for_text": 4.0}
    assert AppSettings.from_stored(ours).max_wait_for_text == 2.0  # untouched


def test_live_updates_come_every_second_by_default() -> None:
    assert LIVE_UPDATE_INTERVAL_SEC == 1.0
    assert AppSettings().live_update_interval == 1.0
    assert AppSettings().live_update_interval == 1.0


@pytest.mark.parametrize(
    ("stored", "interval"),
    [
        # An implicit old default follows the current default.
        ({"caption_mode_chosen": "live", "live_update_interval": 1.5}, 1.0),
        # Keep an explicit choice.
        ({"caption_mode_chosen": "live", "live_update_interval": 2.0}, 2.0),
        ({"caption_mode_chosen": "live", "live_update_interval": 0.5}, 0.5),
        # The change record distinguishes a choice from an old default.
        (
            {
                "caption_mode_chosen": "live",
                "live_update_interval": 1.5,
                "changed": ["caption_mode_chosen", "live_update_interval"],
            },
            1.5,
        ),
        # never changed, saved under some other default: today's
        (
            {
                "caption_mode_chosen": "live",
                "live_update_interval": 0.75,
                "changed": ["caption_mode_chosen"],
            },
            1.0,
        ),
        # from before the modes: Off (finished captions only) isn't an
        # interval, nor is a word or one out of range - today's
        ({"live_update_interval": None}, LIVE_UPDATE_INTERVAL_SEC),
        ({"live_update_interval": "fast"}, LIVE_UPDATE_INTERVAL_SEC),
        ({"live_update_interval": 99.0}, LIVE_UPDATE_INTERVAL_SEC),
        ({"live_update_interval": 10.0}, 10.0),
    ],
)
def test_an_interval_left_at_its_default_follows_todays(
    stored: dict[str, object], interval: float
) -> None:
    value = AppSettings.from_stored({"learning": "zh", **stored})
    assert value.live_update_interval == interval
    assert value.live_interval == interval
    assert not hasattr(value, "caption_mode")


class _Detector:
    def feed(self, start: float, audio: object) -> list[object]:
        return []


def test_an_interval_follows_the_default_until_changed() -> None:
    """Track explicit changes like other settings that follow defaults (decision
    0220)."""
    assert "live_update_interval" in FOLLOW_DEFAULT
    store = MemorySettingsStore({})
    settings = Settings(store)
    settings.update(opacity=0.6)
    untouched = {**store.values, "live_update_interval": 0.75}  # a later default
    assert AppSettings.from_stored(untouched).live_update_interval == 1.0
    settings.update(live_update_interval=1.5)
    assert store.values["changed"] == ["opacity", "live_update_interval"]
    assert AppSettings.from_stored(store.values).live_update_interval == 1.5
