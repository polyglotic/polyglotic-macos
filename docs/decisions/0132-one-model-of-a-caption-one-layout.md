# 0132 One model of a caption, laid out by one layout: every way of filling the window is an option of it

- **Status:** The shared layout retains [0100](0100-a-poured-caption-keeps-a-layout-per-row.md)'s
  row coordinates. The [migration plan](../caption-model.md) describes
  the former alternatives.
- **Date:** 2026-11-15
- **Decided by:** the user, 2026-11-15 ~07:52 ("yes go ahead";
  polyglotic-hq DECISIONS.md #161, option A), on polyglotic-hq project
  340's design - asked for after using 0.1.5: "Word links seem to break
  on many features, new lab modes, captions filling width, between
  clauses doesn't seem to work well ... We might need to first principles
  design this, I ideally want it to be dynamic ... processed data and
  word linkages should be catered to the caption window and caption
  window is dynamic".

## Situation

A caption reaches the app as clauses, each with what was said, its
translations and word links as character spans (`core.listening.captions`).
In 0.1.5 each layout defined its own words, rows and links. Two clauses
on one line could reuse a link colour because numbering restarted at
each clause. The pour disabled arrows, and the learning load disabled
word links. Reserving room for a separator only when the next clause
arrived moved a visible word down a line in 1.5–3% of measured updates.
A separate failure occurred when settled text differed from the server's
text and the whole row lost its links.

## Decision

1. **One model of a caption** (`core.listening.caption_model`, no Qt),
   built once per caption version from the caption history's `Caption`:
   - **places** (`Words`): characters of one clause's text on one side.
     Everything that points at caption text - a link's end, a mark, the
     word under the mouse, a run of a line, an end of a selection - is a
     place. No layout has rows of its own to index;
   - **units**: what a line never breaks inside, cut once per clause;
   - **links**, numbered across the whole caption in reading order; a
     later clause renumbers none before it; every link the server sent,
     key or minor - which are drawn is asked of the model
     (`shown_links`), not baked into it;
   - **where both sides can be cut**, and which clauses are settled;
   - a clause that did not change keeps its very `ClauseModel` through
     the caption's updates, so what a layout measured for it is kept.
   - **Not in it:** a word's learning state. Known and saved are
     the learning context's (contexts do not import each other); the
     interface lays them over the same places (`caption_marks`).
2. **One layout** (`ui_next.views.flow`, no Qt): the models, a width and
   the fonts' measuring in; lines of runs out. First-fit, in order, and
   nothing looks ahead - so **text already shown never moves when more
   comes**. Each clause's unit widths are measured once per text size; a
   resize step is arithmetic.
   The [layout engine](../../src/polyglotic_desktop/ui_next/caption_layout.py)
   positions the runs in each row's own `QTextLayout`. A line pair can
   break where the fewest links cross. The old Lab's one-click layouts,
   run-on captions, alignment and nearest or even spacing controls are
   gone. [Flow tests](../../tests/ui_next/test_flow.py) check that every
   character appears once within the available width.
3. **Word links** use the model's numbers and places in every layout.
4. **A selection is a range of places** (`Selection`): the same words
   after a resize, in another option, and after its captions grow.
5. **Links go through settled text**: a row of settled words keeps the
   update's links for the words both have (`settling._shown_with_links`).

## Why

- The breakage is where features meet (fill x links, load x links, fill
  x arrows). With n layouts and m things drawn on text, each pair needs
  code; with one layout and places, none does. The prototype's proof: the
  interface's whole test suite ran with the switch on and three tests
  differed - two that assert today's limits (no arrows when poured, the
  style's new field) and one timing, since fixed.
- **Not** a rich text document (`QTextDocument`) per window: 108's audit
  and decision 0031 found direct painting of per-row layouts is what
  keeps a new caption under 4 ms; a document relays more than it must.
- **Not** best-fit line breaking (Knuth-Plass): better-looking lines, but
  a new clause can change every line above it. Captions are read as they
  arrive; text that moves is worse than a ragged edge.
- **Not** learning state inside the listening model: it would make
  `core.listening` import `core.learning`, or copy its data on every
  Learning change.

## What would make us reverse it

- The one layout cannot hold a budget the separate paths held (measured
  in 340: a resize step 1.0-1.3 ms against today's 1.0-1.6 ms; a live
  update 1.2-1.5 ms against 1.0-1.4 ms; budgets 8 and 4 ms).
- A way of filling the window the user wants that first-fit cannot do -
  balanced lines, say - and that matters more than text holding still.
