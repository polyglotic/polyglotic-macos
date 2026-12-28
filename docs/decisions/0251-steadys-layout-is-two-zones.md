# 0251 Live and settled lines in the shared playout cases

- **Date:** 2026-11-20
- **Status:** Historical [playout.json](../rule-cases/playout.json) contract.
  [0260](0260-steadys-captions-are-dealt-onto-cards-that-never-change-shape.md) replaced the default layout. [0246](0246-steady-is-word-by-word-and-the-default-quick-preview-retires.md) covers retirement.

## Decision

The [paced window](0245-captions-words-are-played-out-at-the-pace-they-were-said.md)
put growing lines at the bottom and settled captions above. Both canvases
used the same caption keys so lookups and selections could follow a line
across the handoff. A finished caption moved only once its last line had
left the live area. A pause emptied the area, giving the transcript the
whole window. [The snapshot guide](../rule-cases/README.md#historical-playoutjson)
defines the original handoff cases.

Two independent readability choices survived the canvases. [Language labels](../../src/polyglotic_desktop/ui_next/views/captions.py)
can mark a change or a return after silence without repeating over each
line. [Upright scripts](../../src/polyglotic_desktop/ui_next/views/display_language_data.py)
include Chinese, Japanese and Korean because synthetic slant makes those
characters harder to read.
