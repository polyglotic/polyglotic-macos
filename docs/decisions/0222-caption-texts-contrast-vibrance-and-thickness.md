# 0222 Adjust caption contrast while keeping word links distinct

- **Status:** Shared contrast and the word-link palette remain active.
  [0304](0304-caption-window-cog-owns-its-look.md) moved panel opacity
  to each window. [0306](0306-settings-are-nine-rows-retired-values-stay-on-disk.md)
  covers the retired appearance controls.
- **Date:** 2026-11-18

## Decision

The [Caption contrast slider](../../src/polyglotic_desktop/ui_next/settings_page.py)
runs from −100 (soft) to 100 (crisp). Zero keeps the original contrast.
[Preview each change](0066-a-change-settles-before-it-leaves-the-interface.md)
immediately and save the settled value as `caption_contrast`. The
[transcript](../../src/polyglotic_desktop/ui_next/transcript_canvas.py)
follows the same contrast.

[Drawing the text](../../src/polyglotic_desktop/ui_next/render/caption_layout.py)
adjusts the ink without rewriting the colours. At the softest setting
the [calculation](../../src/polyglotic_desktop/ui_next/views/tone.py)
starts at 60% of the original ink. It limits fading to target 3.7:1 on
a solid panel and 3:1 over light and dark video. If the original ink
already falls short, softening stops there. At the crispest setting the
text uses full ink.

[Saved settings](../../src/polyglotic_desktop/ui/settings.py) preserve
`caption_vibrance`, `caption_weight` and `caption_edge` for rollback.
[Loading the look](../../src/polyglotic_desktop/main/settings_projection.py)
uses neutral vibrance, Medium (500) text, readings one weight higher
and no selected edge. The [renderer](../../src/polyglotic_desktop/ui_next/caption/appearance.py)
still adds an outline when the panel behind the text is too transparent.
[Opacity tests](../../tests/ui_next/test_presets_in_the_windows.py)
check that this leaves the saved choice alone.

## Why

- A separate brightness slider would duplicate contrast on a dark panel
  and make text fainter as it brightened on a light panel.
- The faintest Quick preview lines measured 3.7:1 to 4.5:1. Thin italic
  strokes measured 4.3:1 for a calculated 4.5:1. The solid-panel target
  leaves room for that loss above the [UI lab's 3:1 check](../../tools/ui_lab/lookup.py)
  for soft captions.
- The original vibrance control adjusted chroma in OKLCH to preserve
  perceived lightness. The ten [word-link colours](../../src/polyglotic_desktop/ui_next/render/caption_marks.py)
  needed at least 13 CIEDE2000 units of separation. Muting reduced
  red and pink to 9.6 on Classic and green and mint to 7.9 on Paper.
  Increasing vibrance reduced green and olive to 12.2 on Paper.
  Keep links independent of that adjustment.

## When to revisit

If a new palette or panel makes text or links hard to distinguish,
repeat the [colour and contrast tests](../../tests/ui_next/test_tone_on_captions.py)
on both light and dark panels. The tests also exercise rendering options
that are no longer exposed in Settings.
