"""Drive capture from real synchronous settings notifications."""

from unittest.mock import ANY, Mock, call

from polyglotic_desktop.core.listening.summary import SessionAction
from polyglotic_desktop.core.listening.timing import INSTANT_RULES
from polyglotic_desktop.main.capture_settings import CaptureSettings
from polyglotic_desktop.ports.capture import SourceCategory
from polyglotic_desktop.ui.settings import AppSettings, Settings


def watch(settings: Settings, boundary: Mock) -> CaptureSettings:
    capture = CaptureSettings(
        settings,
        boundary.sources,
        boundary.pipeline,
        boundary.connection,
        boundary.exchange,
        follow_windows=boundary.windows,
        follow_transcripts=boundary.transcripts,
        handoff=boundary.handoff,
        follow_songs=boundary.songs,
        stop_sample=boundary.stop_sample,
        follow_dictation=boundary.dictation,
        follow_demand=boundary.demand,
        record_exclusions=boundary.exclusions,
    )
    capture.connect()
    return capture


def test_nested_handoff_applies_only_the_settled_choice_in_order() -> None:
    settings = Settings(None)
    settings.update(whole_system=False)
    boundary = Mock()
    boundary.sources.sample_on = True
    boundary.sources.category_of.return_value = SourceCategory.MUSIC

    def choose_app() -> None:
        if not settings.value.apps:
            settings.update(apps=("intermediate",))
            settings.update(
                apps=("player",), caption_mic=True, lyrics=True, max_wait_for_text=5.0
            )

    def follow(value: AppSettings) -> None:
        if value.source_chosen:
            boundary.sources.sample_on = False

    boundary.handoff.side_effect = choose_app
    boundary.sources.follow.side_effect = follow
    capture = watch(settings, boundary)
    settings.update(live_update_interval=1.5, max_wait_for_text=3.0)

    assert boundary.mock_calls == [
        call.windows(),
        call.transcripts(),
        call.handoff(),
        call.windows(),
        call.transcripts(),
        call.handoff(),
        call.connection.did(SessionAction.LYRICS_SWITCHED),
        call.songs(),
        call.pipeline.set_timing(INSTANT_RULES, 1.5, 5.0),
        call.sources.follow(settings.value),
        call.stop_sample(),
        call.sources.category_of("player"),
        call.exchange.usage(
            "source_selected",
            {
                "capture_mode": "apps",
                "apps": 1,
                "my_speech": True,
                "source_category": "music",
            },
            ANY,
        ),
        call.dictation(),
        call.demand(),
        call.exclusions(),
    ]
    boundary.reset_mock()
    settings.update(max_wait_for_text=4.0)
    assert boundary.mock_calls == [
        call.windows(),
        call.transcripts(),
        call.handoff(),
        call.songs(),
        call.pipeline.set_timing(INSTANT_RULES, 1.5, 4.0),
        call.sources.follow(settings.value),
        call.dictation(),
        call.demand(),
        call.exclusions(),
    ]
    capture.disconnect()
    boundary.reset_mock()
    settings.update(lyrics=False)
    assert boundary.mock_calls == []


def test_write_during_demand_runs_after_the_current_pass() -> None:
    settings = Settings(None)
    boundary = Mock()
    boundary.sources.sample_on = False
    boundary.demand.side_effect = lambda: settings.update(lyrics=True)
    capture = watch(settings, boundary)
    settings.update(max_wait_for_text=4.0)
    capture.disconnect()

    assert [value.lyrics for (value,), _ in boundary.sources.follow.call_args_list] == [
        False,
        True,
    ]
    assert [
        name
        for name, _, _ in boundary.mock_calls
        if name in {"windows", "demand", "exclusions"}
    ] == [
        "windows",
        "demand",
        "exclusions",
        "windows",
        "demand",
        "exclusions",
    ]
