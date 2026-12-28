# 0150 Keep caption selections anchored to text

- **Date:** 2026-11-15
- **Status:** [0177](0177-a-caption-drag-selects-character-by-character.md) changed drag selection to individual characters.
  The endpoints and clipboard rules remain. Explicit clicks can now focus
  a caption window.

## Decision

Store [selection endpoints](../../src/polyglotic_desktop/core/listening/selection.py)
as caption key, clause, side and character position. A resize changes
line breaks and pixels but leaves these positions meaningful. A shorter
revision clips the range. A withdrawn caption drops out.

[Highlighting and copying](../../src/polyglotic_desktop/ui_next/render/caption_selection.py)
use the same displayed rows, excluding hidden translations and the live
ellipsis. Right-click the selection to copy. [An explicit click](../../src/polyglotic_desktop/ui_next/caption_copy.py)
can focus the window. Where a key-state reader is available, a held
selection can also accept the copy shortcut without taking focus from a
game. Copy goes only to the clipboard.

[Selection tests](../../tests/test_caption_selection.py) cover revisions
and ranges across clauses. Revisit the endpoint representation if the
[caption model](0132-one-model-of-a-caption-one-layout.md) changes how it
identifies text.
