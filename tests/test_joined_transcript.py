from __future__ import annotations

from time import perf_counter

import pytest

from polyglotic_desktop.core.listening import joined_transcript
from polyglotic_desktop.core.listening.joined_transcript import (
    JoinedTranscript,
    target_window,
)

# Filtering budget: 16 ms for 4,000 lines (1..100,000). This keeps changing a
# source chip imperceptible while covering a transcript longer than normal use.
FILTER_BUDGET_MS = 16
FILTER_LINE_COUNT = 4_000


def _model() -> JoinedTranscript:
    model = JoinedTranscript()
    model.add_source("lesson", "Lesson")
    model.add_source("radio", "Radio")
    model.add_source("learner", "Microphone", mine=True)
    return model


@pytest.mark.row(90)
def test_all_is_one_transcript_in_time_order_across_sources() -> None:
    model = _model()
    model.add_line("radio", 30, "third")
    model.add_line("lesson", 10, "first")
    model.add_line("radio", 20, "equal-a")
    model.add_line("lesson", 20, "equal-b")

    assert [line.text for line in model.lines()] == [
        "first",
        "equal-a",
        "equal-b",
        "third",
    ]


@pytest.mark.row(91)
def test_filtering_to_one_source_reuses_the_per_source_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _model()
    model.add_line("lesson", 20, "later")
    model.add_line("radio", 10, "earlier")
    calls = 0
    original = joined_transcript.merge_lines

    def counted(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(joined_transcript, "merge_lines", counted)
    model.select_source("lesson")

    assert [line.text for line in model.lines()] == ["later"]
    assert calls == 0


@pytest.mark.row(91)
@pytest.mark.timing
def test_filtering_to_one_source_at_4000_lines_takes_under_16_ms() -> None:
    model = _model()
    for number in range(FILTER_LINE_COUNT):
        model.add_line("lesson" if number % 2 else "radio", number, str(number))
    samples = []
    for _ in range(20):
        started = perf_counter()
        model.select_source("lesson")
        model.lines()
        samples.append((perf_counter() - started) * 1_000)
        model.select_source(None)

    assert sorted(samples)[len(samples) // 2] < FILTER_BUDGET_MS


@pytest.mark.row(92)
def test_saved_cards_name_their_source() -> None:
    model = _model()
    line = model.add_line("radio", 10, "bonjour")

    assert model.saved_card(line.id).source_name == "Radio"


@pytest.mark.row(94)
def test_your_lines_are_labelled_you_in_the_same_transcript() -> None:
    model = _model()
    model.add_line("lesson", 10, "hola")
    model.add_line("learner", 20, "hello")

    assert [(line.text, line.speaker_name) for line in model.lines()] == [
        ("hola", "Lesson"),
        ("hello", "You"),
    ]


@pytest.mark.row(93)
def test_p_targets_the_window_under_the_pointer_else_the_last_used() -> None:
    assert target_window("lesson", "radio") == "lesson"
    assert target_window(None, "radio") == "radio"
    assert target_window(None, None) is None


@pytest.mark.row(90)
@pytest.mark.row(91)
def test_line_identity_survives_filter_changes_and_live_additions() -> None:
    model = _model()
    selected = model.add_line("lesson", 20, "selected")
    model.add_line("radio", 10, "before")
    model.select_line(selected.id)
    model.select_source("lesson")
    model.add_line("radio", 15, "new")
    model.select_source(None)

    assert model.selected_line() is selected
    assert model.lines()[2] is selected
