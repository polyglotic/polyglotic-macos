# 0282 Hold the scroll position while captions continue to arrive

- **Date:** 2026-11-21
- **Status:** Replaces the update delay in [0262](0262-captions-wait-only-under-the-mouse-on-their-words.md) and keeps its
  pointer rules. [0307](0307-steadys-older-cards-scroll-flat.md) removed the drum exception. Card placement
  and Video depth retired with [the old modes](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md).

## Decision

The old two-second ceiling on held captions still let them arrive in
bursts. Instead, [anchor the view](../../src/polyglotic_desktop/ui_next/caption/scrolling.py)
at the first visible line and stop the [glide](0260-steadys-captions-are-dealt-onto-cards-that-never-change-shape.md).
Every update enters the window immediately. The reader keeps their place
while the history and translations advance.

Leaving the words starts a short grace period, half a second by default.
Returning cancels the timer. Otherwise the window returns to live unless
the learner scrolled back. Back to live releases the hold directly.
[Window tests](../../tests/ui_next/test_caption_window.py) check that new
captions reach the view's model throughout the hold.
[0315](0315-caption-continuity.md) distinguishes the transcript's hover
pause from the caption window's scroll anchor.
