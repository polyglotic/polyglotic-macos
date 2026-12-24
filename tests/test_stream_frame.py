"""Visible pages submitted by concurrent transcript and caption viewers."""

from dataclasses import replace

from tools.recorded_captions import APP, EN, MIC, clause, finished, live

from polyglotic_desktop.ui_next.views.stream_frame import Block, StreamFrame
from polyglotic_desktop.ui_next.views.transcript import Transcript


def test_two_streams_never_share_a_replaced_row() -> None:
    browser, voice = Transcript(APP, EN), Transcript(MIC, EN)
    for view, source in ((browser, APP), (voice, MIC)):
        view.apply(finished("first", clause("电脑"), source=source))
        view.apply(live("last", clause("游戏"), source=source))
    _, tail = browser.all_lines
    _, other = voice.all_lines
    assert tail.key == other.key == 2
    browser.apply(
        finished(
            "joined",
            clause("电脑", "computer"),
            clause("游戏"),
            replaces=("first", "last"),
        )
    )
    (joined,) = browser.all_lines
    assert joined.replaces == (1, 2)
    # A buffered tail and its replacement overlap for one submission. The
    # panel has its own display keys, but the join lists source-local keys.
    page = StreamFrame.submit(
        (
            Block(replace(joined, key=50, revision=7), 2, -0.5, 40, "pair", raw_key=1),
            Block(replace(tail, key=51), 2, 20, 20, "old", raw_key=2),
            Block(replace(other, key=52, revision=3), 90, 40, 20, "voice", raw_key=2),
        ),
        top=0,
        foot=60,
    )
    assert [
        (b.line.source, b.line.key, b.line.revision, b.resource) for b in page.blocks
    ] == [(APP, 50, 7, "pair"), (MIC, 52, 3, "voice")]
    assert [(b.x, b.y) for b in page.blocks] == [(2, -0.5), (90, 40)]


def test_partial_repaint_needs_the_same_text_and_projection() -> None:
    view = Transcript(APP, EN)
    view.apply(live("one", clause("电脑")))
    (draft,) = view.all_lines
    first = Block(draft, 5, 4, 20, "layout")
    original = StreamFrame.submit((first,), top=4, foot=22)
    assert original.can_patch(StreamFrame.submit((first,), top=4, foot=22))
    view.apply(live("one", clause("电脑", "computer")))
    (translated,) = view.all_lines
    for changed in (
        replace(first, x=6),
        replace(first, y=3.75),
        replace(first, height=21),
        replace(first, line=translated),
        replace(first, line=replace(draft, revision=1)),
    ):
        assert not original.can_patch(StreamFrame.submit((changed,), top=4, foot=22))
    assert not original.can_patch(StreamFrame.submit((first,), top=5, foot=22))
    assert not original.can_patch(StreamFrame.submit((), top=4, foot=22))
