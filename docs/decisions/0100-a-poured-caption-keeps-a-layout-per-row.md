# 0100 Keep a text layout for each clause side

- **Date:** 2026-11-14
- **Status:** [0132](0132-one-model-of-a-caption-one-layout.md) replaced the pour and its line-breaking rules.
  The row-local character positions remain.

## Decision

A short clause can share a visual line with another clause. Concatenating
their text into one Qt layout would require translating every lookup,
selection, link and underline back to a clause. Let the composer decide
where pieces fit and keep a `QTextLayout` for each clause side. A row's
text and character offsets then stay stable across line breaks. Draw
continuation marks separately so a lookup never includes one.

The original pour measured words before placing them because Qt could
split a word to fill a narrow space left on a line. The [current layout](../caption-model.md)
keeps measurement and drawing separate without a second rendering path.
