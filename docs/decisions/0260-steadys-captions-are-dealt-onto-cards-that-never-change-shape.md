# 0260 One continuous motion for arriving captions

- **Status:** accepted. The glide, label rules and depth validation survive.
  Flat scrolling replaced the drum, and Desktop retired the card stack with
  [paced modes](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md).
- **Date:** 2026-11-20

## Decision

The [two-zone layout](0251-steadys-layout-is-two-zones.md) laid text out
twice. A handoff or a translation could move words the learner was still
reading. Steady once dealt words onto fixed cards with room for the
translation. Repeated source labels took space on every short line, so
[labels](../../src/polyglotic_desktop/ui_next/views/captions.py) can name
a source only when it changes or returns after a pause.

The earlier drum fitted more cards by compressing and fading older ones. Flat
scrolling shows fewer lines, each readable at its original height, and lets live
and scrolled-back text share the same motion. The 0.1.x stack clipped a
partially covered card and reduced its ink in proportion to the visible share;
fading it out whole left a gap as tall as a card under the toolbar. Desktop no
longer deals cards or runs Video's separate depth renderer.

[Glide](../../src/polyglotic_desktop/ui_next/views/cards.py) expresses
motion as an offset from the layout position. A new push adds distance
while preserving velocity. Restarting an animation on every push would
stutter in bursts. A critically damped spring approaches rest without
overshooting. The ordinary limit is 300 pixels per second. Overdue rows
can accelerate to meet a paint deadline.

[Arrival tests](../../tests/ui_next/test_arrivals.py) cover growth during
a glide and a change of height in either direction. The old rules for
dealing cards, delaying translations and scrolling a card at a time are
retired. [Pointer holds](0282-short-captions-share-a-line-video-recedes-in-depth-and-a-resize-keeps-the-cards.md)
still apply to the view.

The [reading rules](../../src/polyglotic_desktop/ui_next/views/reading_rules.py)
still validate the old depth settings even though captions scroll flat.
Each size step in `cards.depth_scales` had a matching colour strength in
`cards.depth_ink`. Rule R3 requires equal lengths, with both sequences
starting at 1.0 and decreasing strictly. A mismatch rejects the entire
[tuning layer](0289-tunables-beside-their-readers.md), including any
unrelated changes in it. [Tests](../../tests/test_tunables.py) check that
other layers still apply.
