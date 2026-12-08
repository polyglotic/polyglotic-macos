# 0306 Settings is nine rows; retired values stay on disk

- **Status:** accepted
- **Date:** 2026-12-04
- **Decided by:** the founder, DECISIONS #301 (2026-12-03: "Particularly
  the settings can be just about completely flattened"); crosswalk row 42
  as signed in 1787 (2026-12-04); unit 1870's brief

## Situation

Settings had ten sections side by side (Presets, Look, Word links,
Readings, Timing, Speech, Dictation, Hotkeys, App, Lab), a preset band
and, by count, about 120 controls. A learner couldn't read it at a glance.

## Decision

The page opens on one column of rows, in this order (`settings_page.
ROW_ORDER`): App language, Light/dark/system, App text size, Caption
contrast, Keyboard shortcuts, Keep sessions, Recording mode, Own-speech
appearance, Readings and links. No search field, no preset band, no More
list. Start at sign-in and the third-party notices are a line each inside
App language. Caption contrast is one slider on `LookView.set_contrast`.

Recording mode has no setting on this build: its row is named in
`ROW_ORDER` and skipped until a provider is registered
(`ROW_PROVIDERS`). No setting is invented for it.

Migration: every settings field stays on disk; code only stops reading
the retired ones; no value check narrows; the preset store is untouched.
Nothing changes in what is collected or kept.

Until the later rounds move their last ways in (the Hub's openers, the
tray, a caption window's "All caption settings...") and delete them, the
former sections stay whole and reachable (unit 1870, brief r2): "All
settings" at the foot of the rows lists each of them, one click each;
`show_section` still opens one; and "Back to Settings" at the top of a
section returns to the rows. Hotkeys, held whole by the Keyboard shortcuts
row, is the rows. Enforced by `tests/ui_next/test_settings_nine_rows.py`.

## Why

A learner comes to Settings for a handful of things; the rest are set
where they're used (a caption window's cog, the bar, the tray). The
alternatives - a search field over the ten sections, or a More list under
a short first screen - keep the depth the founder asked to remove.

## What would make us reverse it

Learners who can't find a kept choice: support asks, or a walk-through
where a kept choice takes more than one step from its row or its window.

## How we'd reverse it

The sections' builders are still in `settings_page.py` until the later
changes delete them; after that, bringing one back is a page of its own
built on the same views. Nothing on disk needs moving either way.
