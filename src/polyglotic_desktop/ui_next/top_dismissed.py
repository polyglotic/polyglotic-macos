"""Rows clipped off a caption window's top stay dismissed across glides
(polyglotic-hq 1400): out of `caption_layout` for its size ceiling.

Holds caption text in what it lays out: never log it.
"""

from dataclasses import replace

from polyglotic_desktop.core.listening.display import RowKind
from polyglotic_desktop.ui_next.caption_layout import LaidLine
from polyglotic_desktop.ui_next.views.captions import Line


def sync_top_dismissed(
    shown: list[tuple[Line, LaidLine, float]],
    top: float,
    dismissed: set[tuple[int, int, RowKind, int]],
    *,
    gliding: bool,
    record: bool,
    continuing: frozenset[tuple[int, int]] = frozenset(),
) -> None:
    """Keep top-clipped rows and orphan translations dismissed across glides.

    At rest (`not gliding`), drop a translation whose original is clipped above
    `top`, including in a newest caption taller than the viewport, and when
    `record` is true remember every clipped or dropped row so a subsequent
    glide cannot flash it back when the top clip relaxes to `PAD`. An
    explicitly scrolled pair taller than the viewport can continue below
    its original.
    """
    if gliding:
        for i, (line, laid, y) in enumerate(shown):
            rows = tuple(
                r
                for r in laid.rows
                if (line.key, r.row.clause, r.row.kind, r.visual_line) not in dismissed
            )
            if len(rows) < len(laid.rows):
                shown[i] = line, replace(laid, rows=rows, link_paint=None), y
    dropped: list[tuple[int, int, RowKind, int]] = []
    for i, (line, laid, y) in enumerate(shown):
        sources = [r for r in laid.rows if r.row.kind is RowKind.ORIGINAL]
        clipped = {r.clause for r in line.rows if r.kind is RowKind.ORIGINAL} - {
            r.row.clause
            for r in sources
            if y + r.top + r.layout.boundingRect().bottom() > top + 0.01
        }
        rows = tuple(
            r
            for r in laid.rows
            if not (
                r.row.kind is RowKind.TRANSLATION
                and r.row.clause in clipped
                and (line.key, r.row.clause) not in continuing
            )
        )
        if len(rows) < len(laid.rows):
            dropped.extend(
                (line.key, r.row.clause, r.row.kind, r.visual_line)
                for r in laid.rows
                if r not in rows
            )
            shown[i] = line, replace(laid, rows=rows, link_paint=None), y
    if not record:
        return
    keys = {line.key for line, _, _ in shown}
    dismissed -= {k for k in dismissed if k[0] not in keys}
    dismissed.update(dropped)
    for line, laid, y in shown:
        for r in laid.rows:
            if y + r.top + r.layout.boundingRect().bottom() <= top + 0.01:
                dismissed.add((line.key, r.row.clause, r.row.kind, r.visual_line))
