# 0210 The word links button turns on the whole learning view

- **Status:** [0220](0220-every-feature-on-for-a-new-learner.md) replaced the original off default.
  The [button behaviour](../../src/polyglotic_desktop/ui_next/views/panels.py) still applies.
- **Date:** 2026-11-17

## Situation

A caption window's Word links button turned word links on as
Colours, underlines alone, unless another way had been chosen in Look.
A learner could also colour linked words in what was
said and in the translation, and draw pinyin in its word link's colour,
each a separate setting that was off. Recreating the preview layout took
five settings in two places.

Turning links on should show arrows and matching colours on linked words,
their readings and the translation.

## Decision

- **One click on** (`views.panels.learning_view`): word links as the way
  last chosen in Look this run, else Arrows (with their lines); linked
  words in their link's colour on both sides; pinyin in its word link's
  colour, unless the learner picked a colour of their own; and the
  reading line of the clicked window's languages (`CaptionWindow.readings`:
  "zh" for a window whose spoken language, translation or second language
  is Chinese, or which has heard Chinese).
- **A saved Underline isn't a way chosen:** the button itself once
  saved Colours (Underline). At start, a saved Underline doesn't become
  the button's way, so a tester's next click after the update shows the
  lines; a saved On hover or Arrows, and any way chosen in Look while the
  app runs, still do (`LookView._remember`).
- **Turning links off** restores the other four settings the button
  saved when it turned links on. Without that snapshot, for example
  after a restart or on a new install, [only links turn off](../../tests/ui_next/test_one_click_learning_view.py).
- **Colours** still match on both sides and on linked pinyin by default.
  Desktop keeps the 0.1.7 preview's single colour switch for
  [rollback](../../tests/ui_next/test_reading_colour.py).

## Consequences

- The Settings rows and the popover's switches are the same values: a
  change there while the view is on shows at once; the click off still
  puts back what was there before the click on.
- A learner who turned a part off before gets it on again with the next
  click on: the click is the whole view. Their choice comes back with the
  click off.
- To make the button word links alone again, `learning_view` is the one
  place to change.
