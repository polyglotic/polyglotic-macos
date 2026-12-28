# 0132 Use one caption model and composer for every layout

- **Status:** accepted. Each clause side keeps its own Qt layout.
- **Date:** 2026-11-15

## Situation

Separate wrappers disagreed about where words ended and links crossed.
Two clauses on one line reused link colours. Adding an ellipsis could move
an earlier word onto the next line. When no cut kept every link together,
the paired layout fell back to a different shape.

## Decision

Build [one model](../../src/polyglotic_desktop/core/listening/caption_model.py)
per caption version. A position identifies a clause, side and character
offset. Number links across clauses and retain unchanged clauses so their
measured widths can be reused. The listening model owns the text and
links. The interface overlays Learning marks at the same positions,
keeping the two core contexts independent.

A short clause can share a visual line with another clause. Concatenating
their text into one Qt layout would require translating every lookup,
selection, link and underline back to a clause. Keep a `QTextLayout` for
each clause side so a row's text and character offsets stay stable across
line breaks. Draw continuation marks separately so a lookup never includes
one.

[One composer](../../src/polyglotic_desktop/ui_next/views/flow.py)
fits measured units in order and reserves room for continuation marks.
Measurement and drawing stay separate without a second rendering path
(the original pour measured words first because Qt could split a word to
fill a narrow space left on a line).
First-fit wrapping keeps earlier words still as more arrive. A best-fit
algorithm could rearrange a whole paragraph for one new clause. Paired
lines prefer cuts between links and can still split when word order
differs. The Lab's separate fill, alignment and spacing controls retired
with [the Lab](0306-settings-are-nine-rows-retired-values-stay-on-disk.md).
[0315](0315-caption-continuity.md) defines which breaks survive a revision.

Directly painting each clause side avoids rebuilding a rich text document
on each update, a cost measured during the [Qt rebuild](0031-interface-rebuilt-in-qt-widgets-beside-today.md).
The [caption model guide](../caption-model.md) describes the supported
layouts, selection and correction rules.

## When to revisit

Reconsider the composer if it cannot meet resize and live-update budgets
or a required layout cannot keep positions stable. Separate layout paths
would each need [wrapping tests](../../tests/ui_next/test_flow.py) and
[Qt checks](../../tests/ui_next/test_caption_flow.py) for link placement,
selection and hit testing.
