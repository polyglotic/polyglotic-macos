# 0282 Hold the scroll position while captions continue to arrive

- **Status:** accepted. Replaces the earlier update delay with a scroll anchor
  while keeping the pointer hit-test rules. Card placement and Video depth
  retired with [the old modes](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md),
  and flat scrolling replaced the drum
  ([0260](0260-steadys-captions-are-dealt-onto-cards-that-never-change-shape.md)).
- **Date:** 2026-11-21

## Decision

A learner aiming at a word needs it to stay still until the click. Holding
everything whenever the pointer crossed the window also stopped captions on the
way to a game's controls. In one trace the 95th percentile hold was 19 seconds
while the server answered in 236 ms at the same percentile.

Hold only while pointing at words or selecting text in an unlocked window.
Crossing the surrounding panel, band, edges or divider leaves the view live. A
joined window holds only the
[column under the pointer](../../tests/ui_next/test_joined_window.py).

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
pause from the caption window's scroll anchor. Revisit the hit test if lookups
open on a word next to the one aimed at.
