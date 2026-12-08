"""Incremental caption lines stay identical to the former production path."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import MethodType

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from tests.ui_next.made_up import EN, OTHER_APP, ZH, finished_updates

from polyglotic_desktop.core.listening.captions import CaptionKind, CaptionUpdate
from polyglotic_desktop.core.listening.sources import SourceLabel
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui.recorded_captions import APP
from polyglotic_desktop.ui_next.views.captions import CaptionLines, Labels

SOURCES = {
    APP: SourceLabel("App", "#7c9cff"),
    OTHER_APP: SourceLabel("Other", "#4dd0e1"),
}


def _spoken(languages: Sequence[str]) -> str:
    return "+".join(languages)


# Each mode where a label can depend on the caption above it: the language
# named only when it changes (it needs `spoken`), the source only when it
# changes (cards), and the time with the source again on a new speaker.
LABELS = (
    Labels(sources=SOURCES, show_source=True),
    Labels(
        sources=SOURCES,
        show_source=True,
        show_language=True,
        language_once=True,
        spoken=_spoken,
    ),
    Labels(
        sources=SOURCES,
        show_source=True,
        show_language=True,
        language_once=True,
        source_once=True,
        spoken=_spoken,
    ),
    Labels(sources=SOURCES, show_source=True, show_time=True),
)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def move(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


Operation = tuple[int, int, int, int]
operations = st.lists(
    st.tuples(
        st.integers(0, 6),
        st.integers(0, 20),
        st.integers(0, 20),
        st.integers(0, 3),
    ),
    min_size=1,
    max_size=35,
)


def _views(
    labels: Labels, finished_only: bool, clock: Clock
) -> tuple[CaptionLines, CaptionLines]:
    views = tuple(
        CaptionLines(
            (APP, OTHER_APP),
            EN,
            keep=8,
            keep_earlier=8,
            labels=labels,
            finished_only=finished_only,
            clock=clock,
        )
        for _ in range(2)
    )
    incremental, old = views
    old._apply_change = MethodType(  # type: ignore[method-assign]
        lambda self, change: self._rebuild(everything=False), old
    )
    return incremental, old


def _update(op: Operation, step: int, known: list[CaptionId]) -> CaptionUpdate | None:
    action, a, b, variant = op
    if action == 6:
        return None
    template = finished_updates(4)[variant]
    source = (APP, OTHER_APP)[a % 2]
    language = (EN, ZH)[b % 2]
    chosen = known[a % len(known)] if known else CaptionId(f"new-{step}")
    if action in (0, 1) or not known:
        chosen = CaptionId(f"new-{step}")
        known.append(chosen)
        kind = CaptionKind.LIVE if action == 0 else CaptionKind.FINISHED
        return replace(
            template,
            caption_id=chosen,
            source_id=source,
            language=language,
            kind=kind,
            replaces=(),
        )
    if action == 2:
        return replace(
            template,
            caption_id=chosen,
            source_id=source,
            language=language,
            kind=CaptionKind.LIVE,
            replaces=(),
        )
    if action == 3:
        return replace(
            template,
            caption_id=chosen,
            source_id=source,
            language=language,
            kind=CaptionKind.FINISHED,
            replaces=(),
        )
    if action == 4:
        return CaptionUpdate(chosen, source, CaptionKind.WITHDRAWN)
    other = known[b % len(known)]
    return replace(
        template,
        caption_id=chosen,
        source_id=source,
        language=language,
        kind=CaptionKind.FINISHED,
        replaces=(other,),
    )


def _run(stream: list[Operation], labels: Labels, finished_only: bool) -> None:
    clock = Clock()
    incremental, reference = _views(labels, finished_only, clock)
    known: list[CaptionId] = []
    for step, op in enumerate(stream):
        action, a, b, _variant = op
        clock.move((a % 4) + 1)
        if action == 6:
            keep = (2, 4, 8)[a % 3]
            keep_for = None if b % 2 else float((b % 8) + 1)
            for view in (incremental, reference):
                view.set_limits(keep, keep_for)
        else:
            update = _update(op, step, known)
            assert update is not None
            for view in (incremental, reference):
                view.apply(update)
        assert incremental.lines == reference.lines


def test_a_join_relabels_the_lines_after_both_joined_positions() -> None:
    """A join can place its caption before another line while removing a
    later line; both newly adjacent lines must follow the old projection."""
    _run(
        [
            (0, 1, 0, 1),  # Other, live
            (1, 1, 0, 0),  # Other, finished
            (0, 0, 0, 3),  # App, live
            (5, 2, 0, 0),  # App joins the first and third captions
        ],
        LABELS[3],
        finished_only=False,
    )


def test_a_finished_update_from_a_new_source_relabels_the_line_below() -> None:
    """Hypothesis's first counterexample in `show_time` mode (review, 1083
    rework 2): the caption above changes source, so the line below must
    stop or start naming its own."""
    _run(
        [
            (0, 1, 0, 0),  # Other, live
            (0, 0, 0, 0),  # App, live
            (5, 0, 8, 0),  # the first finishes, now from App
        ],
        LABELS[3],
        finished_only=False,
    )


@given(operations, st.sampled_from(LABELS), st.booleans())
@settings(max_examples=500, deadline=None)
def test_generated_updates_match_the_old_production_path(
    stream: list[Operation], labels: Labels, finished_only: bool
) -> None:
    _run(stream, labels, finished_only)


def test_the_oracle_catches_a_skipped_relabel_of_the_next_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The planted fault (acceptance 4): the incremental path stops
    relabelling the line after the one that changed; the generated streams
    must find it. The reference path never calls `_relabel`."""
    monkeypatch.setattr(CaptionLines, "_relabel", lambda self, lines, position: False)
    with pytest.raises(AssertionError):
        _run(
            [
                (0, 1, 0, 0),  # Other, live
                (0, 0, 0, 0),  # App, live
                (5, 0, 8, 0),  # the first finishes, now from App
            ],
            LABELS[3],
            finished_only=False,
        )
