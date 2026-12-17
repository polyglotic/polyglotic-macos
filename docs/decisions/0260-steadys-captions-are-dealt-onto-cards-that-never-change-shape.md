# 0260 Steady's captions are dealt onto cards that never change shape

- **Status:** 0.1.x successor to [0251](0251-steadys-layout-is-two-zones.md).
  [0282](0282-short-captions-share-a-line-video-recedes-in-depth-and-a-resize-keeps-the-cards.md)
  revised the reading and resize rules. [0307](0307-steadys-older-cards-scroll-flat.md)
  removed the drum. Instant retains the glide and translation space.
- **Date:** 2026-11-20
- **Decided by:** the user, on preview 0.1.10-preview.1 (2026-11-20:
  "I just want a smooth mode in steady that feels responsive, there is no
  text jumping around up and back, lines being formed to and fro,
  translations popping in mid way pushing everything around, lines getting
  pushed too much whilst I'm reading it. It might need to function more
  like a 3d wheel stack, like flicking through sticky notes or book pages
  ... One mode that feels smooth. One mode that is reliable."), then "go
  ahead and execute a preview for this" (polyglotic-hq DECISIONS #244,
  project 552). How it is built is Claude's, reversibly. Takes the place
  of [0251](0251-steadys-layout-is-two-zones.md) as Steady's default.

## Situation

Steady's two zones (0251) laid the same text out twice - line by line in
the live zone, then again as a caption in the transcript - and both
layouts were composed again whenever a caption's text or translation
came. On real recorded speech, a minute of preview 1 held (polyglotic-hq
552's replay, every character's place in every frame):

- 16-30 jumps (a character moving over 360 px/s, the fastest 248-263 px
  in one 60 Hz frame);
- 10-17 times a shown word changed place or line;
- 10 of 12 and 14 of 20 translations moved what was said when they
  arrived, by up to 146 px.

## Decision

Steady put each word on a card and reserved room for the translation
to keep it from pushing text already on screen. Opening space before
the next card arrived left an empty band during pauses. Later versions
waited for the next card, shared a card across short clauses and let
the reader scroll by whole cards. A translation split at word boundaries
and could take another line to avoid cutting a word.

## What remains in Instant

- [Glide](../../src/polyglotic_desktop/ui_next/views/cards.py) uses a
  critically damped spring. Each push adds distance while preserving
  velocity. Restarting an animation per push stuttered during bursts.
  [Arrival tests](../../tests/ui_next/test_arrivals.py) check the ordinary
  glide's speed limit and continuity.
- [The canvas](../../src/polyglotic_desktop/ui_next/caption/canvas.py)
  reserves space for missing translations. A live line can keep its slot
  until it finishes. A finished line gives the translation a bounded
  wait so a gap cannot linger indefinitely.

The old `steady_cards` switch survives only in the settings file for rollback.
