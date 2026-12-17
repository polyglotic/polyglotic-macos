# 0307 Why older captions scrolled flat

- **Date:** 2026-11-29
- **Status:** Replaced the drum in [0260](0260-steadys-captions-are-dealt-onto-cards-that-never-change-shape.md) and its near-flat exception
  in [0282](0282-short-captions-share-a-line-video-recedes-in-depth-and-a-resize-keeps-the-cards.md). The [glide](../../src/polyglotic_desktop/ui_next/views/cards.py)
  survives the retirement of Steady.

## Decision

The drum fitted more cards by compressing and fading older ones. Flat
scrolling showed fewer lines, each readable at its original height. It
also let live and scrolled-back text share the same motion.

The 0.1.x stack clipped a partially covered card and reduced its ink
in proportion to the visible share. Fading it out whole left a gap as
tall as a card under the toolbar. This explains the historical Steady
screenshots. Desktop no longer deals cards or runs Video's separate
depth renderer. [Motion tests](../../tests/ui_next/test_arrivals.py)
exercise the continuous glide on the current captions.
