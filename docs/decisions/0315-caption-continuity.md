# 0315 Keep live captions moving while translations catch up

- **Status:** Implemented
- **Date:** 2026-12-19
- **Affected repository:** polyglotic-desktop

## Situation

Holding a caption until a late translation had enough reading time
could leave newer speech off screen. Reflowing every word after a
correction also made readers lose their place.

## Decision

The [canvas](../../src/polyglotic_desktop/ui_next/caption/canvas.py)
measures and paints. The [viewport](../../src/polyglotic_desktop/ui_next/views/caption_viewport.py)
places captions and reserves room for missing translations. A live
slot can stay open while speech continues. Once the caption finishes,
unused room expires. A late answer may change the layout without
blocking newer captions. [Viewport tests](../../tests/ui_next/test_caption_viewport.py)
exercise the expiry and the return of unused space.

The [composer](0132-one-model-of-a-caption-one-layout.md) can reuse
breaks for closed pairs of source and translated rows. Leave the final
pair open so more words fit. A join names the lines it replaces in
`Line.replaces`. Keep the visual continuity of that change but
[drop the old breaks](../../src/polyglotic_desktop/ui_next/render/caption_layout.py)
because the new text spans different units. [Layout tests](../../tests/ui_next/test_caption_flow.py)
cover joins and corrections.

[Pointing at caption text](0282-short-captions-share-a-line-video-recedes-in-depth-and-a-resize-keeps-the-cards.md)
anchors the view while the model advances. A live transcript can
pause under the pointer and catch up on release. Respect a manual
scroll. The Save Strip suppresses hover behind it so moving over the
strip cannot trigger a lookup underneath.

## Alternatives and cost of revisiting

A reading queue would make the newest speech wait on older answers.
Freezing every break would retain stale rows across joins. Revisit
these choices if corrections still displace visible words. Recheck
[caption and transcript parity](../../tests/ui_next/test_live_caption_transcript_parity.py)
and [hover behaviour](../../tests/ui_next/test_hover_pause_and_save_strip_hover.py)
across the pop-out and docked views when changing either policy.
