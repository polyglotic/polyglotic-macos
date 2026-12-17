# 0307 Steady's older cards scroll flat

- **Status:** Historical change to Steady. Instant retains the flat glide.
- **Date:** 2026-11-29
- **Decided by:** the founder, 2026-11-29 (~03:00, polyglotic-hq project
  1070): "Can you also remove this weird 3d flip thing on older captions
  in calm and steady, feel free to strip this out in the refactor too".
  Built by project 1070's part 2; Claude reviews before merge.
- **Revises** the drum in [0260](0260-steadys-captions-are-dealt-onto-cards-that-never-change-shape.md)
  and [0282](0282-short-captions-share-a-line-video-recedes-in-depth-and-a-resize-keeps-the-cards.md).

## Decision

The drum squeezed and dimmed older cards in Steady and Calm. Showing
fewer lines at full height kept them readable and let live and scrolled
text share the same flat layout. Clipping the oldest line at the edge
avoided the gap left by fading the entire line at once. Video had its
own renderer at the time.

In 0.2.0 the card stack and Video are gone. The
[display rulebook](../display/RULEBOOK.md#5-the-approved-glide)
describes the glide used by Instant.
