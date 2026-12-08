"""A settings file from before Video was retired (polyglotic-hq 2401) loads
without error: Video's choice reads as Everyday with Everyday's values as
saved, its Scrolling timing as Instant, and every one of its settings, the
presets' maps among them, stays on disk as filed (polyglotic-hq 2301).

Made-up values only, shaped like a 0.1.x file that had Video chosen.
"""

from tests.ui.fakes import MemorySettingsStore

from polyglotic_desktop.ui.settings import (
    EVERYDAY,
    RETIRED_VIDEO_KEYS,
    AppSettings,
    Settings,
)

VIDEO_FILE: dict[str, object] = {
    "preset": "video",
    "built_ins": 7,
    "changed": ["opacity", "word_links", "caption_edge"],
    "caption_mode_chosen": "scrolling",
    "opacity": 0.0,
    "caption_edge": "outline",
    "word_links": "off",
    "subtitles": True,
    "subtitle_size": 0.06,
    "subtitle_width": 0.7,
    "video_lines_shown": 2,
    "video_timing_explained": {"steady": "live"},
    "video_layout": 2,
    "own_presets": ["own1"],
    "preset_values": {
        "video": {"caption_mode_chosen": "scrolling", "subtitles": True},
        "everyday": {"opacity": 0.6},
        "own1": {
            "caption_mode_chosen": "scrolling",
            "subtitles": True,
            "subtitle_width": 0.5,
            "word_links": "off",
        },
    },
    "preset_names": {"video": "Movies", "own1": "Anime"},
    "preset_parents": {"own1": "video"},
}


def test_a_file_that_chose_video_reads_as_everyday_with_its_own_values() -> None:
    raw = AppSettings.from_stored(VIDEO_FILE)  # never raises
    assert not hasattr(raw, "caption_mode")

    value = Settings(MemorySettingsStore(dict(VIDEO_FILE))).value
    assert not hasattr(value, "caption_mode")
    assert value.opacity == 0.6  # Everyday's as saved, not Video's no-box
    assert value.word_links == AppSettings().word_links  # Everyday's default
    assert not hasattr(value, "caption_edge")


def test_video_settings_stay_on_disk_unread() -> None:
    store = MemorySettingsStore(dict(VIDEO_FILE))
    settings = Settings(store)
    settings.update(opacity=0.5)  # any save
    saved = store.load()
    kept = (
        RETIRED_VIDEO_KEYS | {"preset_values", "preset_names", "preset_parents"}
    ) & set(VIDEO_FILE)
    assert {k: saved.get(k) for k in kept} == {k: VIDEO_FILE[k] for k in kept}
    assert saved["preset"] == EVERYDAY
    assert saved["caption_mode_chosen"] == "scrolling"  # as filed, unread
    again = Settings(store).value
    assert again.opacity == 0.5 and not hasattr(again, "caption_mode")


def test_scrolling_alone_reads_as_instant() -> None:
    value = AppSettings.from_stored({"caption_mode_chosen": "scrolling"})
    assert not hasattr(value, "caption_mode")
