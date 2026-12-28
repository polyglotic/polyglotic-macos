# How captions reach the screen

Caption windows and transcripts share a [layout engine](../src/polyglotic_desktop/ui_next/render/caption_layout.py).
[Decision 0132](decisions/0132-one-model-of-a-caption-one-layout.md)
explains why links, marks and selection need stable positions in the text
even when the window changes size.

## Text and word links

The [caption model](../src/polyglotic_desktop/core/listening/caption_model.py)
describes each clause of a caption in the history. A `Words` span names a
clause, a side (original or translation) and character offsets `[start, end)`.
The last clause of a live caption can still change, so it has no links or
paired cuts yet. Unchanged clauses keep their `ClauseModel` objects across
updates so the composer can reuse their measured widths.

Links connect spans within one clause. The model numbers links across the
caption so links in different clauses stay distinct. The [display rows](../src/polyglotic_desktop/core/listening/display.py)
number their visible links after applying the key-word filter and per-clause
cap. When the displayed text differs from an update,
[settling](../src/polyglotic_desktop/core/listening/settling.py) remaps links
on matching text so a correction doesn't erase every link in the row.
Arrows join counterparts on adjacent lines only. Longer curves would cross
the intervening text, so those links keep just their colour.

## Wrapping

The [composer](../src/polyglotic_desktop/ui_next/views/flow.py) fits text
in order, reserving space for continuation marks as a line grows. It returns
runs with character spans and positions. Qt shapes each clause side at
those positions, including room for [readings](reading-lines.md).
Text-only rows also use the composer through `_row_model`.

[Caption windows](../src/polyglotic_desktop/ui_next/caption/appearance.py)
choose how long lines wrap. Each caption starts a fresh line.

- `LongLines.GROUPED` wraps the original of each clause, then its translation.
- `LongLines.DISPLAY_NEW_LINES` lets clauses share original and translation line
  pairs. A break prefers to keep linked words together, even when links
  are hidden. If word order prevents this, the composer splits at unit
  boundaries in proportion to character counts. One language can leave
  space on its line because the other runs out of room first.

The [flow tests](../tests/ui_next/test_flow.py) cover line breaks, growth
and reuse of measurements on resize. The [layout tests](../tests/ui_next/test_caption_flow.py)
check the results with Qt, including link placement.

## Selection

A click looks up a word, a double-click selects it and a drag selects
individual characters ([decision 0177](decisions/0177-a-caption-drag-selects-character-by-character.md)).
Each [endpoint](../src/polyglotic_desktop/core/listening/selection.py)
stores a caption key, clause, side and character offset. Rewrapping
preserves the range. A shorter revision clips it and withdrawn captions
drop out.

The range includes the displayed rows between the endpoints in clause
order, original before translation. Even a drag from one original to
another can include a translation. Only the endpoint rows are clipped
([examples](../tests/test_caption_selection.py)).

An [explicit click](../src/polyglotic_desktop/ui_next/caption_copy.py)
focuses the caption window. Right-click a selection to copy it directly
or use the copy shortcut. With a key-state reader, a held selection can
also be copied while another app has focus
([original decision 0150](decisions/0150-a-caption-window-selects-by-places-and-never-takes-the-keyboard.md)).
The [window](../src/polyglotic_desktop/ui_next/render/caption_selection.py) omits
the live ellipsis. Copy joins the selected pieces of each side into one
line per caption, in order of first occurrence
([decision 0126](decisions/0126-captions-are-copied-as-the-transcript-copies-them.md)).
