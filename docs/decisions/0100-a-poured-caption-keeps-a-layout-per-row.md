# 0100 A poured caption keeps a layout per row: the pour only says where each row's lines go

- **Status:** The per-row layout survives in [0132](0132-one-model-of-a-caption-one-layout.md).
  The separate pour and its Lab controls have gone.
- **Date:** 2026-11-14

## Decision

A clause and its translation each keep a `QTextLayout` with their own
text. A visual line can include parts of several rows. Joining the text
would force selection, word links and lookups to translate every
character index back into a clause. Drawing the separator separately
keeps it out of a lookup.

The original pour measured words before placing each piece to avoid
breaking a word in the small space left after another clause. A pair
could split only where no link crossed the cut. When word order differed
between languages there was often no such place. The shared layout
now chooses cuts across the pair and keeps the row coordinates.
