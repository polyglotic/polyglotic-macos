# 0177 A drag in a caption window selects character by character

- **Status:** accepted; amends [0150](0150-a-caption-window-selects-by-places-and-never-takes-the-keyboard.md) (its gesture's snap to whole words)
- **Date:** 2026-11-16

## Situation

0150's drag snapped both ends to whole words of the word split: within a
clause a phrase grew a word at a time, and a selection across captions
started at the start of the pressed word and ended at the end of the word
the mouse was in. In Chinese, where the split joins characters into words
(刚刚, 游戏), a learner couldn't select one character of a word, and the
end jumped a word at a time instead of following the mouse.

## Decision

- **A drag selects exactly the characters the mouse passes**, in every
  script: within the clause, from the character pressed on to the one under
  the mouse (刚, then 刚刚, then 刚刚呢); across clauses, rows and captions,
  from the character pressed on to the place the mouse is (between two
  characters). No snap to words.
- **A drag starts once the mouse has gone the platform's drag distance**
  (`QApplication.startDragDistance`) from the press; till then it's a
  click, and a click looks up the word under it as before.
- **The copy is what's highlighted**, punctuation and all; the lookup of a
  phrase is still trimmed of spaces and punctuation at its ends.
- **A double-click on a word selects the word whole** and holds it to
  copy, as in any text, so the whole word is still one gesture away; its
  first click has already looked it up.
- Keep the [text endpoints](0150-a-caption-window-selects-by-places-and-never-takes-the-keyboard.md)
  across line breaks. A selection spanning both sides of a clause clips
  each endpoint row at the selected character. A click can focus the
  window. The [caption guide](../caption-model.md#selection) describes
  copying with and without focus.

## Why

The selection follows the pointer even in scripts without spaces.
Double-click keeps whole-word copying available without a modifier that
a game might also consume.

Revisit the gesture if selecting a whole word becomes difficult. Check
both [drag thresholds](../../tests/ui_next/test_caption_gestures.py)
and [character ranges](../../tests/test_caption_selection.py) when
changing it.
