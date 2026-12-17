# 0262 Only pointing at words or selecting text holds the view

- **Date:** 2026-11-20
- **Status:** The hit test still applies. [0282](0282-short-captions-share-a-line-video-recedes-in-depth-and-a-resize-keeps-the-cards.md) replaced the wait
  for incoming captions with a scroll anchor.

## Decision

A learner aiming at a word needs it to stay still until the click.
Holding everything whenever the pointer crossed the window also stopped
captions on the way to a game's controls. In one trace the 95th percentile
hold was 19 seconds while the server answered in 236 ms at the same percentile.

[Hold on words](../../src/polyglotic_desktop/ui_next/caption/scrolling.py)
in an unlocked window, including while selecting text. Crossing the
surrounding panel, band, edges or divider leaves the view live. A joined
window holds only the [column under the pointer](../../tests/ui_next/test_joined_window.py).
Revisit the hit test if lookups open on a word next to the one aimed at.
