"""Plain-Python unit tests for 585 learner reading queue (3104 / 3199)."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.views.dwell import (
    LATE_TRANSLATION_SEC,
    MEANT_PACE,
    MEANT_PACE_SPACED,
    READ_MOST_SEC,
    READ_START_SEC,
    READ_SWITCH_SEC,
    SAID_PACE,
    SAID_PACE_SPACED,
)
from polyglotic_desktop.ui_next.views.reading_queue import ReadingQueue, read_seconds


@dataclass(frozen=True)
class _Row:
    kind: RowKind
    text: str


@dataclass(frozen=True)
class _Line:
    key: int
    rows: tuple[_Row, ...]
    live: bool = False


def test_read_seconds_uses_585_script_paces_and_wide_punctuation() -> None:
    assert read_seconds("山道", True) == pytest.approx(2.0 / SAID_PACE.value)
    assert read_seconds("山道", False) == pytest.approx(2.0 / MEANT_PACE.value)
    assert read_seconds("hello", True) == pytest.approx(5.0 / SAID_PACE_SPACED.value)
    assert read_seconds("hello", False) == pytest.approx(5.0 / MEANT_PACE_SPACED.value)
    assert read_seconds("やま", True) == pytest.approx(2.0 / 2.0)
    assert read_seconds("やま", False) == pytest.approx(2.0 / 4.0)
    assert read_seconds("한글", True) == pytest.approx(2.0 / 6.0)
    assert read_seconds("한글", False) == pytest.approx(2.0 / 12.0)
    # Combining marks take 0 time; punctuation in wide text takes half a glyph.
    assert read_seconds("e\u0301", False) == pytest.approx(
        1.0 / MEANT_PACE_SPACED.value
    )
    assert read_seconds("山道。", True) == pytest.approx(2.5 / SAID_PACE.value)


def test_normal_fast_translation_does_not_protect_or_stall_2x_stream() -> None:
    queue = ReadingQueue()
    live_line = _Line(1, (_Row(RowKind.ORIGINAL, "Hola mundo"),), live=True)
    done_line = _Line(1, (_Row(RowKind.ORIGINAL, "Hola mundo"),), live=False)
    translated = _Line(
        1,
        (
            _Row(RowKind.ORIGINAL, "Hola mundo"),
            _Row(RowKind.TRANSLATION, "Hello world"),
        ),
        live=False,
    )
    queue.note_lines([live_line], now=0.0, initial=False)
    queue.note_lines([done_line], now=0.6, initial=False)
    # Normal streaming latency (< LATE_TRANSLATION_SEC) does not stall live scrolling.
    queue.note_lines(
        [translated],
        now=0.6 + LATE_TRANSLATION_SEC.value * 0.5,
        initial=False,
    )
    assert queue.hold_target([translated], 1.0, show_original=True) == (None, None)


def test_late_and_revised_translations_hold_until_both_585_readers_finish() -> None:
    queue = ReadingQueue()
    untranslated = _Line(2, (_Row(RowKind.ORIGINAL, "慢车在海边停靠。"),))
    first_tr = _Line(
        2,
        (
            _Row(RowKind.ORIGINAL, "慢车在海边停靠。"),
            _Row(RowKind.TRANSLATION, "The local train stops by the sea."),
        ),
    )
    revised_tr = _Line(
        2,
        (
            _Row(RowKind.ORIGINAL, "慢车在海边停靠。"),
            _Row(RowKind.TRANSLATION, "The express train stops by the harbor."),
        ),
    )
    queue.note_lines([untranslated], now=10.0, initial=False)
    queue.step(
        10.0,
        show_original=True,
        visible={(2, 0, RowKind.ORIGINAL): "慢车在海边停靠。"},
    )
    # Arrives after LATE_TRANSLATION_SEC: protected.
    late_t = 10.0 + LATE_TRANSLATION_SEC.value + 0.1
    queue.note_lines([first_tr], now=late_t, initial=False)
    queue.step(
        late_t,
        show_original=True,
        visible={
            (2, 0, RowKind.ORIGINAL): "慢车在海边停靠。",
            (2, 0, RowKind.TRANSLATION): "The local train stops by the sea.",
        },
    )
    hold_key, until = queue.hold_target([first_tr], late_t, show_original=True)
    assert hold_key == 2
    assert until is not None and until > late_t + READ_START_SEC.value

    # Advance partially, then revise near the start -> rewinds progress and keeps hold.
    mid_t = late_t + 1.5
    queue.step(
        mid_t,
        show_original=True,
        visible={
            (2, 0, RowKind.ORIGINAL): "慢车在海边停靠。",
            (2, 0, RowKind.TRANSLATION): "The express train stops by the harbor.",
        },
    )
    queue.note_lines([revised_tr], now=mid_t, initial=False)
    hold_key2, until2 = queue.hold_target([revised_tr], mid_t, show_original=True)
    assert hold_key2 == 2
    assert until2 is not None and until2 > mid_t + READ_SWITCH_SEC.value

    # Once both readers finish, the hold releases cleanly.
    done_t = until2 + 1.0
    queue.step(done_t, show_original=True)
    assert queue.hold_target([revised_tr], done_t, show_original=True) == (None, None)


def test_hold_is_bounded_by_twice_read_most_sec() -> None:
    queue = ReadingQueue()
    long_tr = " ".join(["longword"] * 80)
    orig = _Line(1, (_Row(RowKind.ORIGINAL, "很长的句子" * 20),))
    with_tr = _Line(
        1,
        (
            _Row(RowKind.ORIGINAL, "很长的句子" * 20),
            _Row(RowKind.TRANSLATION, long_tr),
        ),
    )
    queue.note_lines([orig], now=0.0, initial=False)
    t_late = LATE_TRANSLATION_SEC.value + 0.2
    queue.note_lines([with_tr], now=t_late, initial=False)
    queue.step(
        t_late,
        show_original=True,
        visible={
            (1, 0, RowKind.ORIGINAL): "很长的句子" * 20,
            (1, 0, RowKind.TRANSLATION): long_tr,
        },
    )
    hold_key, until = queue.hold_target([with_tr], t_late, show_original=True)
    assert hold_key == 1
    assert until == pytest.approx(t_late + 2.0 * READ_MOST_SEC.value)
    # Past the cap, hold releases even if text was too long to finish.
    past = t_late + 2.0 * READ_MOST_SEC.value + 0.01
    assert queue.hold_target([with_tr], past, show_original=True) == (None, None)


def test_live_growing_translation_does_not_trigger_revision_hold() -> None:
    queue = ReadingQueue()
    step1 = _Line(
        1,
        (
            _Row(RowKind.ORIGINAL, "Hola"),
            _Row(RowKind.TRANSLATION, "Hello"),
        ),
        live=True,
    )
    step2 = _Line(
        1,
        (
            _Row(RowKind.ORIGINAL, "Hola mundo"),
            _Row(RowKind.TRANSLATION, "Hello world"),
        ),
        live=True,
    )
    done = _Line(
        1,
        (
            _Row(RowKind.ORIGINAL, "Hola mundo."),
            _Row(RowKind.TRANSLATION, "Hello world."),
        ),
        live=False,
    )
    queue.note_lines([step1], now=0.0, initial=False)
    queue.note_lines([step2], now=1.0, initial=False)
    queue.note_lines([done], now=2.0, initial=False)
    assert queue.hold_target([done], 2.0, show_original=True) == (None, None)


def test_departed_line_is_never_pulled_back_into_hold() -> None:
    queue = ReadingQueue()
    line1 = _Line(1, (_Row(RowKind.ORIGINAL, "第一句"),))
    line1_tr = _Line(
        1,
        (
            _Row(RowKind.ORIGINAL, "第一句"),
            _Row(RowKind.TRANSLATION, "First sentence translation."),
        ),
    )
    line2 = _Line(
        2,
        (
            _Row(RowKind.ORIGINAL, "第二句"),
            _Row(RowKind.TRANSLATION, "Second sentence translation."),
        ),
    )
    queue.note_lines([line1, line2], now=0.0, initial=False)
    queue.step(
        0.0,
        show_original=True,
        visible={
            (1, 0, RowKind.ORIGINAL): "第一句",
            (2, 0, RowKind.ORIGINAL): "第二句",
        },
    )
    t_late = LATE_TRANSLATION_SEC.value + 0.2
    queue.note_lines([line1_tr, line2], now=t_late, initial=False)
    # Line 1 leaves visible set -> marked departed and never pulled back.
    queue.step(
        t_late + 0.1,
        show_original=True,
        visible={(2, 0, RowKind.ORIGINAL): "第二句"},
    )
    assert queue.hold_target([line1_tr, line2], t_late + 0.2, show_original=True) == (
        None,
        None,
    )
