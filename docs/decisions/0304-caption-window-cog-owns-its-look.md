# 0304 The caption-window cog owns that window's look

- **Status:** accepted
- **Date:** 2026-11-24

**Decision.** A caption window (a source, or a source column while windows are
joined) owns the settings edited in its cog: the text size for each language
and **Panel: how solid**. It also owns its position and size, which are edited
directly by dragging and resizing rather than by a cog row. The joined shell's
opacity control deliberately changes every visible column; after separation,
each source still keeps the value written to it. The shared
[contrast slider](0066-a-change-settles-before-it-leaves-the-interface.md)
saves separately. [Text contrast](0222-caption-texts-contrast-vibrance-and-thickness.md)
can require an outline when the panel becomes transparent.

[Window choices](../../src/polyglotic_desktop/ui_next/views/caption_window.py)
live under `caption_windows.windows[<source key>]`. Keep individual
placements separate from the joined shell's geometry so separating the
columns restores each source's own placement. Lock remains shared so
an invisible interactive window cannot be left behind.

The former timing and preset controls have retired. [Migration](../../src/polyglotic_desktop/ui_next/views/migration.py)
seeds windows from shared settings where needed. [Migration tests](../../tests/ui_next/test_migration.py)
check that the first upgraded frame keeps the effective opacity and a
later load preserves each window's own choices.
