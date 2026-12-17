# 0282 Short captions share a line, Video's subtitles recede in depth, and a resize keeps the cards

- **Status:** The reading and pointer rules below survive.
  [0260](0260-steadys-captions-are-dealt-onto-cards-that-never-change-shape.md) describes the
  original stack. [0307](0307-steadys-older-cards-scroll-flat.md) retired its drum.
- **Date:** 2026-11-21
- **Decided by:** Claude, reversibly, on the user's preview-2 feedback the
  same morning (polyglotic-hq 583): "there's also this bug where
  consecutive lines get made for single words in a sentence"; "subtitles
  mode, instead of rolling up, I want it to go deeper into the screen, so
  they're still readable"; "resizing screens creates bugs now, resetting
  the entire window, or going back to start of transcript". The reading
  times are polyglotic-hq 585's provisional rules (not yet agreed by the
  user).

## What changed

Slow Mandarin speech in the preview produced 32 captions with a median of
six characters. A break after only 2.5 seconds put them on 29 cards, often
a single word per line. Steady let short fragments share a card across
pauses of up to five seconds. Laying out the same cards again on resize kept
the reader's place. Video used its own subtitle layout and began
with new captions so changing modes would not replay older text.

[Video and its controls are retired](../../tests/sandbox/test_no_video_journey.py).
The [reading constraints](../../src/polyglotic_desktop/ui_next/views/reading_rules.py)
still validate the old depth and dwell parameters. They do not enable a
card stack.

## What remains

- The [reading queue](../../src/polyglotic_desktop/ui_next/views/reading_queue.py)
  gives a late or revised translation time to be read. It accounts for
  someone reading only translations and someone reading both lines.
  The hold is bounded so the window can catch up with speech.
- The pointer holds the view while updates continue arriving. Waiting to
  deliver the captions, as in [0262](0262-captions-wait-only-under-the-mouse-on-their-words.md),
  caused apparent freezes. [The window](../../src/polyglotic_desktop/ui_next/caption_window.py)
  anchors the visible text and returns to live after the pointer leaves
  the words and the grace period expires. Scrolling back deliberately
  keeps the reader's place.

[Reading tests](../../tests/ui_next/test_reading_queue.py) exercise both
reading speeds and the time limit. [Pointer tests](../../tests/ui_next/test_caption_window.py)
check delivery during hover and deliberate scrollback.
