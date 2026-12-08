"""Where a laid caption's lines of text end (`LaidLine.breaks`), which the
window scrolls and clips by (polyglotic-hq 309). The Lab's line-by-line
reveal that first used it went in 0.2.0 (2405): a caption's lines come
together. Offscreen, made-up captions."""

from dataclasses import replace

import pytest
from PySide6.QtWidgets import QApplication
from tests.ui_next.made_up import EN, finished_updates

from polyglotic_desktop.core.listening.captions import CaptionUpdate, Clause
from polyglotic_desktop.core.listening.timing import CaptionId
from polyglotic_desktop.ui.recorded_captions import APP
from polyglotic_desktop.ui_next.caption_layout import CaptionLayout, CaptionStyle
from polyglotic_desktop.ui_next.views.captions import CaptionLines


def three_clauses(caption_id: str = "long") -> CaptionUpdate:
    """A finished caption of three translated clauses: six rows."""
    clauses = (
        Clause("我的电脑又卡了，", {EN: "My computer froze again,"}),
        Clause("我得重新启动，", {EN: "I have to restart it,"}),
        Clause("等我一下。", {EN: "wait for me."}),
    )
    return replace(
        finished_updates(1, start=9)[0],
        caption_id=CaptionId(caption_id),
        clauses=clauses,
    )


@pytest.mark.parametrize("width", [180, 420, 900])
def test_a_laid_caption_says_where_each_of_its_lines_ends(
    qapp: QApplication, width: int
) -> None:
    view = CaptionLines((APP,), EN, keep=10)
    view.apply(three_clauses())
    laid = CaptionLayout(CaptionStyle()).laid(view.lines[0], width, 1.0)
    assert view.lines[0].model is None
    assert laid.poured
    tops = set()
    for row in laid.rows:
        for n in range(row.layout.lineCount()):
            text_line = row.layout.lineAt(n)  # by its baseline
            tops.add(round(row.top + text_line.y() + text_line.ascent()))
    assert len(laid.breaks) == len(tops)  # one for each line of text across it
    assert list(laid.breaks) == sorted(set(laid.breaks))
    assert laid.breaks[-1] == laid.height
    for top, end in zip(sorted(tops), laid.breaks, strict=True):
        assert top < end
